import contextlib
from concurrent.futures import ThreadPoolExecutor
import gc
import json
from pathlib import Path
import tempfile
import threading
import unittest
import weakref
from unittest import mock

import content_cache
import dashboard
from test_dashboard import GridWindow, TerminalHarness


class ByteCacheTests(unittest.TestCase):
    def test_hits_include_none_and_keep_the_cached_object(self):
        calls = []

        @content_cache.byte_lru_cache(maxsize=2, max_bytes=2000)
        def result(value):
            calls.append(value)
            return None if value == 'none' else tuple([value])

        self.assertIsNone(result('none'))
        self.assertIsNone(result('none'))
        first = result('one')
        self.assertIs(first, result('one'))
        self.assertEqual(calls, ['none', 'one'])
        self.assertEqual(result.cache_info(), (2, 2, 2, 2))

    def test_count_eviction_is_lru_not_fifo(self):
        calls = []

        @content_cache.byte_lru_cache(maxsize=2, max_bytes=2000)
        def result(value):
            calls.append(value)
            return value + '!'

        for key in ('one', 'two', 'one', 'three', 'one', 'two'):
            result(key)
        self.assertEqual(calls, ['one', 'two', 'three', 'two'])
        self.assertEqual(result.cache_stats()['evictions'], 2)

    def test_byte_eviction_applies_before_entry_limit(self):
        cost = content_cache.retained_size(((('a',), ()), 'a' * 100))

        @content_cache.byte_lru_cache(maxsize=100, max_bytes=cost * 2)
        def result(value):
            return value * 100

        for index in range(30):
            result(chr(65+index))
            stats = result.cache_stats()
            self.assertLessEqual(stats['entries'], 2)
            self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
        self.assertGreater(result.cache_stats()['evictions'], 20)

    def test_oversized_keys_and_values_return_intact_without_evicting_hot_entries(self):
        @content_cache.byte_lru_cache(maxsize=10, max_bytes=1000)
        def result(value):
            return value + ' RESULT_END'

        small = result('small')
        large = 'large ' * 1000
        self.assertEqual(result(large), large + ' RESULT_END')
        self.assertIs(result('small'), small)
        self.assertEqual(result.cache_info().currsize, 1)
        self.assertEqual(result.cache_stats()['oversized_or_disabled'], 1)

        @content_cache.byte_lru_cache(maxsize=10, max_bytes=1000)
        def large_value(_):
            return 'COMPLETE_' + 'value' * 1000 + '_END'

        self.assertTrue(large_value('tiny').endswith('_END'))
        self.assertEqual(large_value.cache_stats()['estimated_bytes'], 0)

    def test_clear_resets_counters_and_disabling_retains_nothing(self):
        for bound in ({'maxsize': 0, 'max_bytes': 1000}, {'maxsize': 2, 'max_bytes': 0}):
            result = content_cache.byte_lru_cache(**bound)(lambda value: value)
            self.assertEqual(result('value'), 'value')
            self.assertEqual(result.cache_stats()['estimated_bytes'], 0)
            result.cache_clear()
            self.assertEqual(result.cache_info().hits, 0)
            self.assertEqual(result.cache_info().misses, 0)
            self.assertEqual(result.cache_stats()['oversized_or_disabled'], 0)
        for bound in ({'maxsize': -1, 'max_bytes': 100}, {'maxsize': 1, 'max_bytes': -1}):
            with self.assertRaises(ValueError):
                content_cache.byte_lru_cache(**bound)

    def test_errors_do_not_cache_or_remove_other_entries(self):
        @content_cache.byte_lru_cache(maxsize=2, max_bytes=1000)
        def result(value):
            if value == 'error':
                raise ValueError('controlled failure')
            return tuple([value])

        good = result('good')
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, 'controlled failure'):
                result('error')
        self.assertIs(result('good'), good)
        self.assertEqual(result.cache_info().currsize, 1)
        self.assertEqual(result.cache_info().misses, 3)

    def test_recursive_container_size_is_bounded_and_handles_shared_objects(self):
        value = ['content']
        value.append(value)
        self.assertEqual(content_cache.retained_size(value),
                         content_cache.sys.getsizeof(value) + content_cache.sys.getsizeof('content'))
        child = 'shared ' * 100
        self.assertLess(content_cache.retained_size((child, child)), len(child) * 2)
        self.assertGreater(content_cache.retained_size('large ' * 1000, limit=100), 100)
        nested = ()
        for _ in range(2000):
            nested = (nested,)
        self.assertGreater(content_cache.retained_size(nested), 2000)

    def test_concurrent_misses_account_once_and_stay_inside_both_limits(self):
        @content_cache.byte_lru_cache(maxsize=4, max_bytes=1400)
        def result(index):
            return (str(index) + ' content') * 20

        with ThreadPoolExecutor(max_workers=8) as executor:
            values = list(executor.map(result, [index % 10 for index in range(400)]))
        self.assertTrue(all(value.endswith(' content') for value in values))
        stats = result.cache_stats()
        self.assertGreaterEqual(stats['estimated_bytes'], 0)
        self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
        self.assertLessEqual(stats['entries'], stats['max_entries'])

    def test_clear_during_inflight_call_prevents_late_repopulation(self):
        started, release = threading.Event(), threading.Event()

        @content_cache.byte_lru_cache(maxsize=2, max_bytes=1000)
        def result(value):
            started.set()
            if not release.wait(2):
                raise RuntimeError('test did not release worker')
            return value

        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(result, 'value')
            try:
                self.assertTrue(started.wait(2))
                result.cache_clear()
            finally:
                release.set()
            self.assertEqual(pending.result(timeout=2), 'value')
        self.assertEqual(result.cache_info(), (0, 0, 2, 0))
        self.assertEqual(result.cache_stats()['estimated_bytes'], 0)

    def test_eviction_and_clear_release_results(self):
        class Payload:
            pass

        references = []

        @content_cache.byte_lru_cache(maxsize=1, max_bytes=1000)
        def result(_):
            value = Payload()
            references.append(weakref.ref(value))
            return value

        result('first')
        result('second')
        gc.collect()
        self.assertIsNone(references[0]())
        self.assertIsNotNone(references[1]())
        result.cache_clear()
        gc.collect()
        self.assertIsNone(references[1]())


class DashboardContentTests(unittest.TestCase):
    def setUp(self):
        dashboard.clear_content_caches()

    def tearDown(self):
        dashboard.clear_content_caches()

    def test_text_links_and_images_share_one_parse_with_identical_semantics(self):
        calls = []
        original = dashboard.TextExtractor.feed

        def feed(parser, value):
            calls.append(value)
            return original(parser, value)

        body = '<p>Only &amp; this text</p><style>hidden css</style><a href="https://example.com/a?x=1&amp;y=2">link</a><img src="https://example.com/one.png"><img width="1" height="1" src="tracker.png">'
        with mock.patch.object(dashboard.TextExtractor, 'feed', feed):
            self.assertEqual(dashboard.html_to_text(body), 'Only & this text\nlink')
            self.assertEqual(dashboard.html_images(body), ('https://example.com/one.png',))
            self.assertEqual(dashboard.html_links(body), ('https://example.com/a?x=1&y=2',))
            dashboard.html_to_text(body)
        self.assertEqual(calls, [body])

    def test_real_content_caches_obey_byte_limits_with_full_bodies(self):
        for index in range(55):
            body = '<p>FIRST_%03d ' % index + 'article words ' * 5000 + ' LAST_%03d</p>' % index
            item = {'title': 'Story %03d' % index, 'body': body}
            text = dashboard.html_to_text(body)
            self.assertTrue(text.endswith('LAST_%03d' % index))
            lines = dashboard.preview_lines(item, 50)
            self.assertTrue(any('LAST_%03d' % index in line for line, _ in lines))
            for stats in dashboard.content_cache_stats().values():
                self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
                self.assertLessEqual(stats['entries'], stats['max_entries'])
        self.assertGreater(dashboard.html_details.cache_stats()['evictions'], 0)
        self.assertGreater(dashboard.formatted_preview_lines.cache_stats()['evictions'], 0)

    def test_active_reader_keeps_oversized_layout_once_and_releases_it_on_change(self):
        raw = dashboard.formatted_preview_lines.__wrapped__
        calls = []
        uncached = content_cache.byte_lru_cache(maxsize=64, max_bytes=1)(raw)

        def format_lines(*args):
            calls.append(args[3])
            return uncached(*args)

        first = {'title': 'First', 'body': 'FIRST_BODY ' + 'word ' * 500 + ' FIRST_END'}
        second = {'title': 'Second', 'body': 'SECOND_BODY'}
        layout = dashboard.ReaderLayout()
        with mock.patch.object(dashboard, 'formatted_preview_lines', format_lines):
            initial = layout.render(first, [], 'post', 50)
            for _ in range(40):
                self.assertIs(layout.render(first, [], 'post', 50), initial)
            self.assertIn('FIRST_END', initial[-2][0])
            changed = layout.render(second, [], 'post', 50)
            self.assertNotEqual(initial, changed)
            self.assertNotIn('FIRST_BODY', '\n'.join(line for line, _ in changed))
            self.assertIn('SECOND_BODY', '\n'.join(line for line, _ in changed))
        self.assertEqual(calls, ['First', 'Second'])
        self.assertEqual(uncached.cache_info().currsize, 0)
        layout.clear()
        self.assertIsNone(layout.key)
        self.assertEqual(layout.lines, ())

    def test_reader_invalidates_for_body_title_sender_age_media_filter_width_and_comments(self):
        layout = dashboard.ReaderLayout()
        base = {'source': 'Source', 'title': 'First', 'body': 'FIRST_BODY', 'published': '2026-10-10T00:00:00Z'}
        published = dashboard.timestamp_seconds(base['published'])
        with mock.patch.object(dashboard.time, 'time', return_value=published+7200):
            previous = layout.render(base, [], 'post', 60)
            for change in ({'body': 'SECOND_BODY'}, {'title': 'Changed'}, {'sender': 'Sender'},
                           {'image': 'image.png'}, {'_filter_reason': 'Controlled match'}, {'source': 'Other'}):
                rendered = layout.render({**base, **change}, [], 'post', 60)
                self.assertNotEqual(previous, rendered)
                previous = layout.render(base, [], 'post', 60)
            self.assertIsNot(layout.render(base, [], 'post', 30), previous)
            aged = layout.render(base, [], 'post', 60)
        with mock.patch.object(dashboard.time, 'time', return_value=published+14400):
            self.assertNotEqual(layout.render(base, [], 'post', 60), aged)
        first = layout.render(base, [{'body': 'FIRST_COMMENT'}], 'comments', 60)
        second = layout.render(base, [{'body': 'SECOND_COMMENT'}], 'comments', 60)
        self.assertNotEqual(first, second)
        self.assertNotIn('FIRST_COMMENT', str(second))

    def test_new_reader_cache_does_not_change_draw_cells_or_styles(self):
        item = {'source': 'Fixture', 'title': 'Headline', 'body': '<p>FIRST_BODY</p><p>Second paragraph.</p>', 'url': 'https://example.com', '_kind': 'feed'}
        source = {'id': 'fixture', 'title': 'Fixture', 'type': 'json', '_items': [item]}
        for width in (96, 180):
            old, new = GridWindow(width), GridWindow(width)
            for mode, comments in (('post', []), ('comments', [{'author': 'Fixture', 'body': 'Own comment', 'depth': 0}])):
                for scroll in (0, 2):
                    options = (old, [source], 0, [item], 0, scroll, 'Fixture', 'preview', mode, comments, 1)
                    with mock.patch.multiple(dashboard.curses, ACS_HLINE=0, ACS_VLINE=0, create=True), \
                         mock.patch.object(dashboard.time, 'time', return_value=1791676800):
                        baseline = dashboard.draw(*options)
                        actual = dashboard.draw(new, *options[1:], reader_layout=dashboard.ReaderLayout())
                    self.assertEqual(actual, baseline)
                    self.assertEqual(new.cells, old.cells)

    def test_minimized_reader_and_format_failure_do_not_retain_stale_layout(self):
        layout = dashboard.ReaderLayout()
        item = {'title': 'First', 'body': 'FIRST_BODY'}
        layout.render(item, [], 'post', 60)
        dashboard.draw(GridWindow(dashboard.MIN_COLUMNS - 1), [], 0, [], 0, 0, '', 'preview', 'post', [], reader_layout=layout)
        self.assertIsNone(layout.key)
        self.assertEqual(layout.lines, ())
        layout.render(item, [], 'post', 60)
        with self.assertRaises(ValueError):
            layout.render({'title': 'Second', 'body': 'SECOND_BODY'}, [], 'post', 0)
        self.assertEqual(layout.lines, ())

    def test_streaming_sql_rows_preserves_order_bodies_and_saved_flags_and_closes_cursor(self):
        class Cursor:
            def __init__(self, cursor):
                self.cursor = cursor
                self.closed = False

            def __iter__(self):
                return iter(self.cursor)

            def fetchall(self):
                raise AssertionError('serialized bodies should not be retained with fetchall')

            def close(self):
                self.closed = True
                self.cursor.close()

        class Connection:
            def __init__(self, real):
                self.real = real
                self.cursor = None

            def execute(self, *args):
                self.cursor = Cursor(self.real.execute(*args))
                return self.cursor

        with contextlib.closing(dashboard.open_cache(':memory:')) as real:
            bodies = ['FULL_' + str(index) + '漢字 ' * 2000 + '_END' for index in range(3)]
            items = [{'title': str(index), 'body': body} for index, body in enumerate(bodies)]
            dashboard.cache_items(real, 'test', items, retain_days=30)
            first = dashboard.cached_items(real, 'test')[0]
            dashboard.set_item_flag(real, 'test', first, 'saved', True)
            wrapped = Connection(real)
            loaded = dashboard.cached_items(wrapped, 'test')
            self.assertTrue(wrapped.cursor.closed)
            self.assertEqual([item['body'] for item in loaded], bodies)
            self.assertEqual([item['title'] for item in loaded], ['0', '1', '2'])
            self.assertEqual([item['_saved'] for item in loaded], ['1', '0', '0'])
            real.execute("UPDATE items SET data = 'invalid JSON' WHERE source_id = 'test' AND position = 1")
            with self.assertRaises(json.JSONDecodeError):
                dashboard.cached_items(wrapped, 'test')
            self.assertTrue(wrapped.cursor.closed)

    def test_oversized_gmail_body_is_not_truncated_by_cache_limits(self):
        body = 'MAIL_START ' + ('newsletter ' * 30000) + ' MAIL_END'
        item = dashboard.gmail_items({'messages': [{'id': 'fixture', 'subject': 'Newsletter', 'body': body}]}, 'Gmail')[0]
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, 'gmail', [item])
            row = dashboard.cached_items(connection, 'gmail')[0]
            self.assertEqual(row['body'], body)
            self.assertTrue(dashboard.html_to_text(row['body']).endswith('MAIL_END'))

    def test_real_pty_scrolls_oversized_reader_once_and_changes_to_own_body(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'items.json'
            fixture.write_text(json.dumps([
                {'title': 'OVERSIZED_POST', 'body': 'FIRST_BODY ' + 'word ' * 5000 + ' FIRST_END'},
                {'title': 'Second', 'body': 'SECOND_BODY'},
            ]))
            bootstrap = (
                'import dashboard, content_cache, json\n'
                'raw = dashboard.formatted_preview_lines.__wrapped__\n'
                'counts = {}\n'
                'def formatted(*args, **kwargs):\n'
                '    counts[args[3]] = counts.get(args[3], 0) + 1\n'
                '    return raw(*args, **kwargs)\n'
                'dashboard.formatted_preview_lines = content_cache.byte_lru_cache(maxsize=64, max_bytes=1)(formatted)\n'
                'dashboard.main()\n'
                'print("FORMAT_COUNTS=" + json.dumps(counts))\n'
            )
            with TerminalHarness('--json', str(fixture), '--cache', ':memory:', bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OVERSIZED_POST')
                terminal.select_source('json')
                terminal.write(b'\t\t' + b'\x1b[B' * 20 + b'\x1b[A' * 20 + b'\x1b[D\x1b[B')
                terminal.read_until(b'SECOND_BODY')
                terminal.write(b'\x1b[A')
                terminal.write(b'q')
                terminal.read_until(b'FORMAT_COUNTS=')
                self.assertEqual(terminal.wait(), 0)
                counts = json.loads(terminal.output.split(b'FORMAT_COUNTS=', 1)[1].splitlines()[0])
                self.assertEqual(counts['OVERSIZED_POST'], 2)
                self.assertEqual(counts['Second'], 1)


if __name__ == '__main__':
    unittest.main()
