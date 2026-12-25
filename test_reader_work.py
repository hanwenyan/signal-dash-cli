"""Bounded off-thread complete readers, cancellation and content isolation."""
import contextlib
import gc
import random
import tempfile
from pathlib import Path
import textwrap
import threading
import time
import unittest
import weakref
from unittest import mock

import dashboard
import reader_work
from item_store import BodyStore


LARGE_BODY = '<p>OWN_FIRST</p>' + '<p>Complete article paragraph.</p>' * 1800 + '<p>OWN_END</p>'


class ReaderWorkTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='signal-dash-reader-work-')
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)/'cache.sqlite3'
        self.connection = dashboard.open_cache(self.path)
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)

    def item(self, body=LARGE_BODY):
        dashboard.cache_items(self.connection, 'fixture', [{'title': 'Owned article', 'body': body}])
        return dashboard.cached_items(self.connection, 'fixture', body_store=self.bodies)[0]

    def layout(self):
        layout = dashboard.ReaderLayout(worker_factory=dashboard.BackgroundWorker)
        self.addCleanup(layout.close)
        return layout

    def finish(self, layout, item, width=50, **options):
        result = layout.render(item, [], 'post', width, **options)
        deadline = time.monotonic()+3
        while layout.pending and time.monotonic() < deadline:
            layout.poll()
            result = layout.render(item, [], 'post', width, **options)
            time.sleep(.001)
        self.assertFalse(layout.pending)
        return result

    def test_cancellable_default_wrap_matches_standard_library(self):
        randomizer = random.Random(9841)
        cases = ['', ' ', '\tword', '  word  ', '日本語 Straße & words', 'word---hyphen--test',
                 'A'*1000, 'a-b-'*200, ' ' * 150, '\t'*150]
        tokens = ('word', 'long-word', '--', ' ', '  ', '\t', '日本語', 'A'*80, '\u2003')
        cases.extend(''.join(randomizer.choice(tokens) for _ in range(30)) for _ in range(100))
        for width in (1, 7, 40, 106):
            for value in cases:
                with self.subTest(width=width, value=value[:40]):
                    self.assertEqual(reader_work._Wrapper(width, lambda: None).wrap(value), textwrap.wrap(value, width))

    def test_parsing_across_chunk_boundaries_preserves_text_tables_entities_links_and_images(self):
        markup = '<p>漢字 &amp; text</p><table><tr><td>A</td><td>B<br>C</td></tr></table><a href="https://fixture.invalid/a?x=1&amp;y=2">link</a><img src="https://fixture.invalid/p.png">'
        for padding in (0, 16380, 16383, 16384, 32765):
            value = '<!--' + 'x'*padding + '-->' + markup*6
            self.assertEqual(dashboard.extract_html_details(value, check=lambda: None), dashboard.extract_html_details(value))

    def test_small_records_do_not_launch_workers_or_decode_bodies_to_classify_size(self):
        item = self.item('SMALL_OWN_BODY')
        with mock.patch.object(BodyStore, '_load', side_effect=AssertionError('body classification decoded JSON')):
            self.assertLess(self.bodies.record_bytes('fixture', item['_item_id']), reader_work.ASYNC_RECORD_BYTES)
            self.assertIsNone(reader_work.request(item, 50))
        layout = self.layout()
        self.assertIn('SMALL_OWN_BODY', repr(layout.render(item, [], 'post', 50)))
        self.assertIsNone(layout._preparation.worker)

    def test_disk_body_is_loaded_only_on_a_worker_and_matches_complete_sync_layout(self):
        item = self.item()
        expected = dashboard.preview_lines(item, 50)
        self.bodies._read.cache_clear()
        threads, original = [], BodyStore._load
        def load(store, *args):
            threads.append(threading.get_ident())
            return original(store, *args)
        layout = self.layout()
        with mock.patch.object(BodyStore, '_load', load):
            actual = self.finish(layout, item)
        self.assertEqual(actual, expected)
        self.assertIn('OWN_END', repr(actual))
        self.assertTrue(threads and all(identity != threading.get_ident() for identity in threads))
        self.assertTrue(layout.readable)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_raw_and_private_memory_bodies_are_also_complete(self):
        raw = {'title': 'Raw article', 'body': LARGE_BODY}
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection, contextlib.closing(BodyStore(connection)) as bodies:
            dashboard.cache_items(connection, 'memory', [raw])
            cached = dashboard.cached_items(connection, 'memory', body_store=bodies)[0]
            for item in (raw, cached):
                layout = self.layout()
                self.assertEqual(self.finish(layout, item), dashboard.preview_lines(item, 50))

    def test_loading_is_not_readable_and_obsolete_result_cannot_replace_selected_body(self):
        item, entered, release = self.item(), threading.Event(), threading.Event()
        layout = self.layout()
        original = layout._preparation.extract_text
        def held(value, check):
            entered.set()
            release.wait(2)
            check()
            return original(value, check)
        layout._preparation.extract_text = held
        try:
            loading = layout.render(item, [], 'post', 50)
            self.assertTrue(entered.wait(1))
            self.assertTrue(layout.pending)
            self.assertFalse(layout.readable)
            self.assertIn('Preparing full article', repr(loading))
            new = {'title': 'Next article', 'body': 'SECOND_OWN_BODY'}
            self.assertIn('SECOND_OWN_BODY', repr(layout.render(new, [], 'post', 50)))
            self.assertFalse(layout.pending)
            self.assertTrue(layout.readable)
            release.set()
            for thread in layout._preparation.worker.threads:
                layout.close()
                thread.join(2)
            self.assertFalse(layout.poll())
            self.assertNotIn('OWN_FIRST', repr(layout.lines))
        finally:
            release.set()

    def test_pending_header_changes_keep_the_same_job_and_adopt_current_headers(self):
        item, entered, release = self.item(), threading.Event(), threading.Event()
        layout = self.layout()
        original = layout._preparation.extract_text
        def held(value, check):
            entered.set(); release.wait(2); check()
            return original(value, check)
        layout._preparation.extract_text = held
        try:
            layout.render(item, [], 'post', 50)
            self.assertTrue(entered.wait(1))
            job = layout._preparation.job
            changed = {**item, 'title': 'Changed while preparing', 'sender': 'Current sender'}
            layout.render(changed, [], 'post', 50, media_rows=4)
            self.assertIs(layout._preparation.job, job)
            release.set()
            self.assertEqual(self.finish(layout, changed, media_rows=4), dashboard.preview_lines(changed, 50, media_rows=4))
        finally:
            release.set()

    def test_worker_read_does_not_accept_a_body_changed_after_its_ticket(self):
        item = self.item()
        job = reader_work.request(item, 50)
        self.item('NEW_VERSION_BODY')
        outcome = reader_work.prepare(job, dashboard.reader_body_text)
        self.assertFalse(outcome.readable)
        self.assertFalse(outcome.reusable)
        self.assertNotIn('OWN_FIRST', repr(outcome))
        self.assertNotIn('NEW_VERSION_BODY', repr(outcome))

    def test_cancelled_job_does_not_load_or_parse_and_wrap_cancels_between_lines(self):
        job = reader_work.BodyJob(50, body=LARGE_BODY)
        job.cancelled.set()
        with mock.patch.object(dashboard, 'reader_body_text', side_effect=AssertionError('parsed cancelled body')):
            self.assertIsNone(reader_work.prepare(job, dashboard.reader_body_text))
        calls = []
        def check():
            calls.append(1)
            if len(calls) == 3:
                raise reader_work.ReaderCancelled('stop')
        with self.assertRaises(reader_work.ReaderCancelled):
            reader_work.wrap_body('A'*100000, 40, check)
        self.assertEqual(len(calls), 3)

    def test_worker_uses_no_global_derived_cache_and_closes_its_sql_handle_before_parsing(self):
        item = self.item()
        job = reader_work.request(item, 50)
        connections, original = [], reader_work.sqlite3.connect
        def connect(*args, **kwargs):
            connection = original(*args, **kwargs)
            connections.append(connection)
            return connection
        def extract(value, check):
            self.assertEqual(len(connections), 1)
            with self.assertRaisesRegex(dashboard.sqlite3.ProgrammingError, 'closed'):
                connections[0].execute('SELECT 1')
            with self.connection:
                self.connection.execute('BEGIN EXCLUSIVE')
            return dashboard.reader_body_text(value, check)
        before = dashboard.content_cache_stats()
        with mock.patch.object(reader_work.sqlite3, 'connect', connect):
            self.assertTrue(reader_work.prepare(job, extract).readable)
        self.assertEqual(dashboard.content_cache_stats(), before)

    def test_close_cancels_preparation_and_releases_owner_state(self):
        layout = self.layout()
        layout.render(self.item(), [], 'post', 50)
        worker = layout._preparation.worker
        layout.close()
        for thread in worker.threads:
            thread.join(2)
        self.assertTrue(worker.closed)
        self.assertFalse(worker.pending)
        self.assertTrue(all(not thread.is_alive() for thread in worker.threads))
        self.assertIsNone(layout.key)
        self.assertEqual(layout.lines, ())
        self.assertFalse(layout.pending)

    def test_many_selections_keep_only_active_and_latest_jobs_and_release_obsolete_payloads(self):
        layout, entered, release = self.layout(), threading.Event(), threading.Event()
        original = layout._preparation.extract_text
        def held(value, check):
            entered.set()
            release.wait(2)
            check()
            return original(value, check)
        layout._preparation.extract_text = held
        first = {'title': 'First', 'body': LARGE_BODY+'FIRST_OBSOLETE'}
        layout.render(first, [], 'post', 50)
        self.assertTrue(entered.wait(1))
        references = [weakref.ref(layout._preparation.job)]
        try:
            for index in range(25):
                current = {'title': f'Article {index}', 'body': LARGE_BODY+f'LATEST_{index:02}'}
                layout.render(current, [], 'post', 50)
                references.append(weakref.ref(layout._preparation.job))
                self.assertLessEqual(len(layout._preparation.worker.pending), 2)
                self.assertLessEqual(layout._preparation.worker.requests.qsize(), 1)
            gc.collect()
            self.assertEqual(sum(reference() is not None for reference in references), 2)
            release.set()
            actual = self.finish(layout, current)
            self.assertIn('LATEST_24', repr(actual))
            self.assertNotIn('FIRST_OBSOLETE', repr(actual))
        finally:
            release.set()

    def test_failure_does_not_expose_details_or_count_as_read_and_new_selection_can_retry(self):
        layout, item = self.layout(), self.item()
        original = layout._preparation.extract_text
        def fail(*args):
            raise RuntimeError('PRIVATE_CACHE_PATH_AND_SECRET_URL')
        layout._preparation.extract_text = fail
        lines = self.finish(layout, item)
        self.assertFalse(layout.readable)
        self.assertNotIn('PRIVATE_CACHE', repr(lines))
        self.assertTrue(all(len(line) <= 50 for line, _ in lines))
        self.assertIn('refresh', repr(lines))
        layout.render({'title': 'Next', 'body': 'SECOND_OWN_BODY'}, [], 'post', 50)
        layout._preparation.extract_text = original
        self.assertIn('OWN_END', repr(self.finish(layout, item)))
        self.assertTrue(layout.readable)

    def test_resize_and_comments_cancel_old_work_instead_of_adopting_the_wrong_layout(self):
        layout, item = self.layout(), self.item()
        layout.render(item, [], 'post', 50)
        previous = layout._preparation.job
        actual = self.finish(layout, item, width=40)
        self.assertTrue(previous.cancelled.is_set())
        self.assertEqual(actual, dashboard.preview_lines(item, 40))
        layout.render({**item, 'title': 'Changed'}, [], 'post', 50)
        previous = layout._preparation.job
        comments = [{'author': 'Fixture', 'body': 'COMMENT_OWN_BODY'}]
        actual = layout.render(item, comments, 'comments', 40)
        self.assertTrue(previous.cancelled.is_set())
        self.assertFalse(layout.pending)
        self.assertEqual(actual, dashboard.comment_lines(comments, 40))

    def test_invalid_width_starts_no_worker_and_discards_the_previous_layout(self):
        layout = self.layout()
        layout.render({'title': 'Small', 'body': 'OWN_SMALL_BODY'}, [], 'post', 50)
        with self.assertRaises(ValueError):
            layout.render({'title': 'Large', 'body': LARGE_BODY}, [], 'post', 0)
        self.assertIsNone(layout._preparation.worker)
        self.assertIsNone(layout.key)
        self.assertEqual(layout.lines, ())

    def test_worker_start_failure_is_visible_retryable_and_not_readable(self):
        def fail(**kwargs):
            raise OSError('PRIVATE_SPAWN_FAILURE')
        layout = dashboard.ReaderLayout(worker_factory=fail)
        self.addCleanup(layout.close)
        actual = layout.render({'title': 'Large', 'body': LARGE_BODY}, [], 'post', 40)
        self.assertFalse(layout.pending)
        self.assertFalse(layout.readable)
        self.assertIn('preparation unavailable', repr(actual))
        self.assertNotIn('PRIVATE_SPAWN', repr(actual))
        self.assertTrue(all(len(line) <= 40 for line, _ in actual))

    def test_record_sizing_returns_encoded_bytes_without_decoding_the_body(self):
        item = self.item('日本語\x00' * 20000)
        data = self.connection.execute('SELECT data FROM items').fetchone()[0]
        statements = []
        self.connection.set_trace_callback(statements.append)
        try:
            with mock.patch.object(BodyStore, '_load', side_effect=AssertionError('decoded body')):
                self.assertEqual(self.bodies.record_bytes('fixture', item['_item_id']), len(data.encode('utf-8')))
        finally:
            self.connection.set_trace_callback(None)
        self.assertEqual(len(statements), 1)
        self.assertIn('octet_length(data)', statements[0])
        self.assertEqual(self.bodies.record_bytes('missing', 'missing'), 0)

    def test_record_sizing_falls_back_once_on_older_sqlite_but_not_other_errors(self):
        item = self.item('Small body')
        original, statements = self.connection, []
        class Legacy:
            def execute(self, sql, parameters=()):
                statements.append(sql)
                if 'octet_length' in sql:
                    raise dashboard.sqlite3.OperationalError('no such function: octet_length')
                return original.execute(sql, parameters)
        with contextlib.closing(BodyStore(Legacy())) as store:
            statements.clear()
            first = store.record_bytes('fixture', item['_item_id'])
            self.assertEqual(store.record_bytes('fixture', item['_item_id']), first)
            self.assertEqual(sum('octet_length' in statement for statement in statements), 1)
            self.assertEqual(sum('length(CAST' in statement for statement in statements), 2)
        class Broken(Legacy):
            def execute(self, sql, parameters=()):
                if 'octet_length' in sql:
                    raise dashboard.sqlite3.OperationalError('database unavailable')
                return super().execute(sql, parameters)
        with contextlib.closing(BodyStore(Broken())) as store:
            with self.assertRaisesRegex(dashboard.sqlite3.OperationalError, 'unavailable'):
                store.record_bytes('fixture', item['_item_id'])

    def test_empty_or_cleared_reader_is_not_a_read_receipt(self):
        layout = self.layout()
        self.assertFalse(layout.readable)
        layout.render({'title': 'Small', 'body': 'OWN_SMALL_BODY'}, [], 'post', 40)
        self.assertTrue(layout.readable)
        layout.clear()
        self.assertFalse(layout.readable)
        layout.render({'title': 'Small', 'body': 'OWN_SMALL_BODY'}, [], 'post', 40)
        self.assertTrue(layout.readable)


if __name__ == '__main__':
    unittest.main()
