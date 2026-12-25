"""Header-only redraws must not rewrap or replace the selected article body."""
import contextlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import item_content
import dashboard
from item_store import BodyReference, BodyStore
from test_dashboard import TerminalHarness


NOW = 1791936000


class ReaderHeaderTests(unittest.TestCase):
    def setUp(self):
        dashboard.clear_content_caches()
        self.addCleanup(dashboard.clear_content_caches)
        self.item = {'source': 'Fixture', 'title': 'Complete article', 'published': '2026-10-14T00:00:00Z',
                     'body': '<p>OWN_FIRST</p><p>' + 'Complete article words. ' * 1000 + ' OWN_END</p>',
                     'url': 'https://fixture.invalid/article', 'image': 'https://fixture.invalid/image.png'}
        self.layout = dashboard.ReaderLayout()
        self.addCleanup(self.layout.clear)

    def expected(self, item, width=50, **options):
        return dashboard.formatted_preview_lines.__wrapped__(*dashboard.preview_arguments(item, width, **options))

    def cached(self, body=None, **values):
        connection = dashboard.open_cache(':memory:')
        self.addCleanup(connection.close)
        bodies = BodyStore(connection)
        self.addCleanup(bodies.close)
        dashboard.cache_items(connection, 'fixture', [{**self.item, **values,
            'body': self.item['body'] if body is None else body}])
        return connection, bodies, dashboard.cached_items(connection, 'fixture', body_store=bodies)[0]

    def test_header_metadata_updates_never_load_or_wrap_the_body_again(self):
        with mock.patch.object(dashboard.time, 'time', return_value=NOW) as clock:
            self.layout.render(self.item, [], 'post', 50)
            for change in ({'source': 'Other'}, {'sender': 'Sender'}, {'author': 'Author'},
                           {'title': 'A longer headline that takes a different number of rows'},
                           {'_filter_reason': 'A long title rule matching this post'},
                           {'_finance_match': 'funding'}, {'image': ''}):
                with self.subTest(change=change):
                    clock.return_value += 3600
                    item = {**self.item, **change}
                    expected = self.expected(item)
                    with mock.patch.object(dashboard, 'item_body', side_effect=AssertionError('body reloaded')), \
                         mock.patch.object(item_content, 'item_body', side_effect=AssertionError('body reloaded')), \
                         mock.patch.object(dashboard, 'formatted_preview_lines', side_effect=AssertionError('body rewrapped')):
                        self.assertEqual(self.layout.render(item, [], 'post', 50), expected)

    def test_media_errors_slot_sizes_and_wrapped_headers_keep_the_exact_body_boundary(self):
        self.layout.render(self.item, [], 'post', 50)
        for rows, error in ((0, ''), (4, ''), (16, 'Preview unavailable. Open original; r refreshes.'), (16, '')):
            with self.subTest(rows=rows, error=error):
                expected = self.expected(self.item, media_rows=rows, preview_error=error)
                with mock.patch.object(dashboard, 'formatted_preview_lines', side_effect=AssertionError('body rewrapped')):
                    actual = self.layout.render(self.item, [], 'post', 50, media_rows=rows, preview_error=error)
                self.assertEqual(actual, expected)
                self.assertEqual(sum('OWN_FIRST' in line for line, _ in actual), 1)
                self.assertEqual(sum('OWN_END' in line for line, _ in actual), 1)

    def test_changed_body_and_width_still_use_the_full_formatter(self):
        original = dashboard.formatted_preview_lines
        with mock.patch.object(dashboard, 'formatted_preview_lines', wraps=original) as formatter:
            self.layout.render(self.item, [], 'post', 50)
            changed = {**self.item, 'body': '<p>SECOND_OWN_BODY</p>'}
            second = self.layout.render(changed, [], 'post', 50)
            third = self.layout.render(changed, [], 'post', 40)
        self.assertEqual(formatter.call_count, 3)
        self.assertEqual(second, self.expected(changed))
        self.assertEqual(third, self.expected(changed, 40))
        self.assertNotIn('OWN_FIRST', repr(second))

    def test_comments_do_not_reuse_post_lines_or_leave_a_post_body_offset(self):
        self.layout.render(self.item, [], 'post', 50)
        comments = [{'author': 'Fixture', 'body': 'COMMENT_OWN_BODY'}]
        actual = self.layout.render(self.item, comments, 'comments', 50)
        self.assertEqual(actual, dashboard.comment_lines(comments, 50))
        self.assertNotIn('OWN_FIRST', repr(actual))
        self.assertEqual(self.layout._body_start, 0)
        self.assertFalse(self.layout._body_reusable)
        original = dashboard.formatted_preview_lines
        with mock.patch.object(dashboard, 'formatted_preview_lines', wraps=original) as formatter:
            restored = self.layout.render(self.item, [], 'post', 50)
        formatter.assert_called_once()
        self.assertEqual(restored, self.expected(self.item))

    def test_new_body_reference_with_the_same_digest_still_revalidates_its_body(self):
        connection, bodies, first = self.cached()
        second = dashboard.cached_items(connection, 'fixture', body_store=bodies)[0]
        self.assertIsNot(first['_body_ref'], second['_body_ref'])
        self.assertEqual(first['_body_ref'].digest, second['_body_ref'].digest)
        original = dashboard.formatted_preview_lines
        with mock.patch.object(dashboard, 'formatted_preview_lines', wraps=original) as formatter:
            self.layout.render(first, [], 'post', 50)
            self.layout.render({**second, 'title': 'Updated header'}, [], 'post', 50)
        self.assertEqual(formatter.call_count, 2)
        self.assertEqual(bodies.cache_stats()['misses'], 1)

    def test_same_body_reference_does_not_reload_even_after_the_body_lru_is_cleared(self):
        _, bodies, item = self.cached()
        self.layout.render(item, [], 'post', 50)
        bodies._read.cache_clear()
        with mock.patch.object(BodyReference, 'load', side_effect=AssertionError('body reloaded')), \
             mock.patch.object(dashboard, 'formatted_preview_lines', side_effect=AssertionError('body rewrapped')):
            actual = self.layout.render({**item, 'title': 'Updated title'}, [], 'post', 50)
        self.assertIn('OWN_END', repr(actual))
        self.assertEqual(bodies.cache_stats()['misses'], 0)

    def test_changed_cached_body_never_reuses_an_old_posts_text(self):
        connection, bodies, first = self.cached()
        self.layout.render(first, [], 'post', 50)
        dashboard.cache_items(connection, 'fixture', [{**self.item, 'body': 'SECOND_CACHED_OWN_BODY'}])
        second = dashboard.cached_items(connection, 'fixture', body_store=bodies)[0]
        actual = self.layout.render(second, [], 'post', 50)
        self.assertIn('SECOND_CACHED_OWN_BODY', repr(actual))
        self.assertNotIn('OWN_FIRST', repr(actual))

    def test_transient_body_load_failure_is_not_promoted_to_reusable_content(self):
        _, _, item = self.cached()
        body = self.item['body']
        with mock.patch.object(dashboard.time, 'time', return_value=NOW) as clock, \
             mock.patch.object(BodyReference, 'load', side_effect=[dashboard.sqlite3.OperationalError('busy'), body]) as load:
            unavailable = self.layout.render(item, [], 'post', 50)
            self.assertIn('Article cache could not be read', repr(unavailable))
            self.assertFalse(self.layout._body_reusable)
            clock.return_value += 3600
            actual = self.layout.render(item, [], 'post', 50)
            self.assertIn('OWN_END', repr(actual))
            self.assertNotIn('could not be read', repr(actual))
            self.assertTrue(self.layout._body_reusable)
            self.layout.render({**item, 'title': 'Recovered title'}, [], 'post', 50)
            self.assertEqual(load.call_count, 2)

    def test_headline_only_substitution_and_empty_raw_bodies_keep_their_existing_output(self):
        _, _, item = self.cached('', _kind='feed', image='')
        first = self.layout.render(item, [], 'post', 50)
        self.assertIn('Headline-only feed.', repr(first))
        self.assertFalse(self.layout._body_reusable)
        updated = self.layout.render({**item, 'title': 'Updated'}, [], 'post', 50)
        self.assertIn('Headline-only feed.', repr(updated))
        empty = {**self.item, 'body': ''}
        self.layout.render(empty, [], 'post', 50)
        self.assertEqual(self.layout.render({**empty, 'title': 'Empty title'}, [], 'post', 50),
                         self.expected({**empty, 'title': 'Empty title'}))

    def test_oversized_uncached_layout_is_reused_and_clear_releases_every_active_field(self):
        uncached = dashboard.byte_lru_cache(maxsize=1, max_bytes=1)(dashboard.formatted_preview_lines.__wrapped__)
        with mock.patch.object(dashboard, 'formatted_preview_lines', uncached):
            self.layout.render(self.item, [], 'post', 50)
            self.layout.render({**self.item, 'title': 'New header'}, [], 'post', 50)
        self.assertEqual(uncached.cache_info().misses, 1)
        self.assertEqual(uncached.cache_stats()['entries'], 0)
        self.layout.clear()
        self.assertIsNone(self.layout.key)
        self.assertEqual(self.layout.lines, ())
        self.assertEqual(self.layout._body_start, 0)
        self.assertFalse(self.layout._body_reusable)


def owned_header_probe(width=180):
    """Raw wheel + moving publication age through actual owned curses cells."""
    with tempfile.TemporaryDirectory(prefix='signal-dash-reader-header-') as directory:
        root = Path(directory)
        fixture, cache = root/'posts.json', root/'cache.sqlite3'
        body = ''.join(f'<p>OWN_ROW_{index:04} complete supplied article sentence.</p>' for index in range(8000))
        fixture.write_text(json.dumps([{'title': 'Complete long article', 'body': body,
                                       'published': '2026-10-14T00:00:00Z'}]))
        bootstrap = f'''
import curses, fcntl, functools, json, struct, time
import dashboard
fcntl.ioctl(1, dashboard.termios.TIOCSWINSZ, struct.pack('HHHH',40,{width},0,0))
clock, workers = [{NOW} + 3600], []
dashboard.time.time = lambda: clock[0]
stats = {{'formats':0, 'events':0, 'frames':[]}}
original_format, original_read, original_draw = dashboard.formatted_preview_lines, dashboard.InputReader.read, dashboard.draw
original_init = dashboard.BackgroundWorker.__init__
def init(self,*args,**kwargs):
    original_init(self,*args,**kwargs)
    workers.append(self)
@functools.wraps(original_format)
def format_lines(*args,**kwargs):
    stats['formats'] += 1
    return original_format(*args,**kwargs)
def read(self,*args,**kwargs):
    result = original_read(self,*args,**kwargs)
    if isinstance(result,dashboard.MouseEvent) and result.wheel:
        clock[0] += 3600
        stats['events'] += 1
        stats['formats_before'] = stats['formats']
        stats['started'] = time.perf_counter()
    return result
def draw(*args,**kwargs):
    result = original_draw(*args,**kwargs)
    if stats['events'] > len(stats['frames']):
        text = '\\n'.join(args[0].instr(row,0,{width}-1).decode('utf-8','replace') for row in range(40))
        stats['frames'].append({{'event':stats['events'], 'scroll':args[5],
            'full_formatter_calls':stats['formats']-stats['formats_before'], 'own_body_visible':'OWN_ROW_' in text,
            'input_to_owned_draw_ms':(time.perf_counter()-stats['started'])*1000}})
        print('HEADER_WHEEL_READY_'+str(stats['events']),flush=True)
    return result
dashboard.BackgroundWorker.__init__, dashboard.formatted_preview_lines = init, format_lines
dashboard.InputReader.read, dashboard.draw = read, draw
dashboard.fetch_url = lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network forbidden'))
dashboard.main()
for worker in workers:
    for thread in worker.threads:
        thread.join(2)
stats['workers_closed'] = all(worker.closed and not worker.pending and not any(thread.is_alive() for thread in worker.threads) for worker in workers)
print('HEADER_WHEEL_METRICS='+json.dumps(stats),flush=True)
'''
        compile(bootstrap, '<reader-header-probe>', 'exec')
        with TerminalHarness('--json', str(fixture), '--cache', str(cache), bootstrap=bootstrap) as terminal:
            terminal.read_until(b'OWN_ROW_0000')
            for number, button in enumerate((65, 64), 1):
                terminal.write(f'\x1b[<{button};{width-8};12M'.encode())
                terminal.read_until(f'HEADER_WHEEL_READY_{number}'.encode())
            terminal.write(b'q')
            try:
                terminal.read_until(b'HEADER_WHEEL_METRICS=')
            except AssertionError as error:
                raise AssertionError(f'{error}; owned exit={terminal.process.poll()}; '
                                     f'fixture tail={bytes(terminal.output[-2400:])!r}') from error
            assert terminal.wait() == 0, 'owned reader did not exit cleanly'
            assert b'ResourceWarning' not in terminal.output
            stats = json.loads(terminal.output.split(b'HEADER_WHEEL_METRICS=',1)[1].splitlines()[0])
        with contextlib.closing(dashboard.open_cache(cache)) as connection:
            original = connection.execute('SELECT data,read FROM items').fetchall()
            assert len(original) == 1 and original[0][1] == 0
            assert json.loads(original[0][0])['body'] == body
        return {'width': width, 'body_chars': len(body), 'frames': stats['frames'],
                'workers_closed': stats['workers_closed'], 'archive_and_read_flag_unchanged': True,
                'scope': 'Generated complete body, raw SGR wheel and real curses cells; not native Ghostty paint.'}


@unittest.skipUnless(os.name == 'posix', 'requires an owned curses PTY')
class ReaderHeaderTerminalTests(unittest.TestCase):
    def test_age_updates_during_wheel_scrolling_do_not_reformat_the_complete_body(self):
        for width in (96, 180):
            with self.subTest(width=width):
                result = owned_header_probe(width)
                self.assertEqual([frame['scroll'] for frame in result['frames']], [3, 0])
                self.assertTrue(all(frame['full_formatter_calls'] == 0 for frame in result['frames']))
                self.assertTrue(all(frame['own_body_visible'] for frame in result['frames']))
                self.assertTrue(result['workers_closed'])
                self.assertTrue(result['archive_and_read_flag_unchanged'])


if __name__ == '__main__':
    unittest.main()
