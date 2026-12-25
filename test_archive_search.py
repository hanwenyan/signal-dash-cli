import contextlib
import gc
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
import weakref
from unittest import mock

import archive_search
import dashboard
from item_store import BodyStore
from test_dashboard import GridWindow, TerminalHarness


def finish_search(controller, rows, query, scope='fixture', timeout=5):
    deadline = time.monotonic() + timeout
    controller.update(rows, query, scope=scope)
    while controller.pending and time.monotonic() < deadline:
        controller.update(rows, query, scope=scope)
        time.sleep(0.002)
    if controller.pending:
        raise AssertionError('Search did not finish within the finite deadline')
    return controller.items


class ArchiveSearchTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.store = BodyStore(self.connection)
        self.search = dashboard.ArchiveSearch()
        self.addCleanup(self.connection.close)
        self.addCleanup(self.store.close)
        self.addCleanup(self.search.close)
        self.addCleanup(dashboard.clear_content_caches)

    def seed(self, items=None):
        dashboard.cache_items(self.connection, 'fixture', items or [
            {'title': 'First', 'url': 'https://example.invalid/first', 'body': '<p>COMPLETE_TAIL_漢字</p>'},
            {'title': 'Second', 'url': 'https://example.invalid/second', 'body': '<p>DIFFERENT_BODY</p>'},
        ])
        return dashboard.cached_items(self.connection, 'fixture', body_store=self.store)

    def test_memory_cache_full_body_unicode_and_and_terms_match_existing_semantics(self):
        rows = self.seed()
        self.assertEqual(finish_search(self.search, rows, 'first 漢字'), [rows[0]])
        self.assertEqual(finish_search(self.search, rows, 'different'), [rows[1]])
        self.assertEqual(finish_search(self.search, rows, 'missing'), [])
        self.assertEqual(self.store.cache_stats()['misses'], 0)

    def test_full_tail_in_oversized_body_is_not_truncated_or_admitted_to_reader_cache(self):
        rows = self.seed([{'title': 'Newsletter', 'body': '<p>' + 'body context ' * 100000 + ' OVERSIZED_FULL_END</p>'}])
        self.assertEqual(finish_search(self.search, rows, 'oversized_full_end'), rows)
        self.assertEqual(self.store.cache_stats()['estimated_bytes'], 0)

    def test_title_matches_need_no_body_read_and_do_not_pollute_reader_html_cache(self):
        rows = self.seed()
        before = dashboard.content_cache_stats()
        with mock.patch.object(archive_search, 'body_packet', wraps=archive_search.body_packet) as packets:
            self.assertEqual(finish_search(self.search, rows, 'first'), [rows[0]])
            self.assertTrue(any(packet.args[1] is rows[0] for packet in packets.call_args_list))
        self.assertEqual(dashboard.content_cache_stats(), before)

    def test_navigation_and_read_flags_reuse_matches_without_reparsing(self):
        rows = self.seed()
        with mock.patch.object(archive_search, 'scan_batches', wraps=archive_search.scan_batches) as scans:
            self.assertEqual(finish_search(self.search, rows, 'body'), [rows[1]])
            for _ in range(30):
                rows[1]['_read'] = '1'
                self.assertEqual(self.search.update(rows, 'body', scope='fixture'), [rows[1]])
                self.assertFalse(self.search.pending)
            self.assertEqual(scans.call_count, 1)

    def test_unread_subset_and_saved_filter_changes_reuse_existing_body_matches(self):
        rows = self.seed()
        with mock.patch.object(archive_search, 'scan_batches', wraps=archive_search.scan_batches) as scans:
            finish_search(self.search, rows, 'body')
            self.assertEqual(self.search.update([rows[1]], 'body', scope='fixture'), [rows[1]])
            rows[1]['_filter_reason'] = 'rule'
            self.assertEqual(self.search.update(rows, 'body', scope='fixture'), [])
            rows[1]['_saved'] = '1'
            self.assertEqual(self.search.update(rows, 'body', scope='fixture'), [rows[1]])
            self.assertEqual(scans.call_count, 1)

    def test_hidden_rows_never_return_and_saved_rows_bypass_noise_filters(self):
        rows = [{'title': 'Hidden', 'body': 'needle', '_hidden': '1', '_saved': '1'},
                {'title': 'Filtered', 'body': 'needle', '_filter_reason': 'rule'},
                {'title': 'Saved', 'body': 'needle', '_filter_reason': 'rule', '_saved': '1'}]
        self.assertEqual(finish_search(self.search, rows, 'needle'), [rows[2]])
        self.search.update(rows, 'needle', True, scope='fixture')
        deadline = time.monotonic() + 3
        while self.search.pending and time.monotonic() < deadline:
            self.search.update(rows, 'needle', True, scope='fixture')
            time.sleep(0.002)
        self.assertEqual(self.search.items, rows[1:])

    def test_old_query_completion_cannot_publish_into_a_new_query(self):
        entered, release = threading.Event(), threading.Event()
        rows = self.seed()

        def delayed(body):
            if 'COMPLETE_TAIL' in body:
                entered.set()
                if not release.wait(3):
                    raise RuntimeError('Test release missing')
            return dashboard.search_body_text(body)

        self.search._extract_text = delayed
        self.addCleanup(release.set)
        self.search.update(rows, 'complete', scope='fixture')
        self.assertTrue(entered.wait(1))
        self.search.update(rows, 'different', scope='fixture')
        self.assertEqual(self.search.items, [])
        release.set()
        self.assertEqual(finish_search(self.search, rows, 'different'), [rows[1]])
        self.assertEqual(self.search.unavailable, 0)

    def test_source_change_and_clear_cancel_current_job_without_old_results(self):
        entered, release = threading.Event(), threading.Event()

        def delayed(body):
            entered.set()
            release.wait(3)
            return body

        self.search._extract_text = delayed
        self.addCleanup(release.set)
        first = [{'title': 'First', 'body': 'matching old'}]
        self.search.update(first, 'matching', scope='old')
        self.assertTrue(entered.wait(1))
        self.search.update([], '', scope='new')
        self.assertFalse(self.search.pending)
        self.assertEqual(self.search.items, [])
        release.set()
        second = [{'title': 'Second', 'body': 'matching new'}]
        self.assertEqual(finish_search(self.search, second, 'matching', scope='new'), second)

    def test_same_url_refresh_cannot_reuse_old_body_or_old_link_object(self):
        rows = self.seed([{'title': 'Story', 'url': 'https://example.invalid/same', 'body': 'OLD_NEEDLE'}])
        self.assertEqual(finish_search(self.search, rows, 'needle'), rows)
        fresh = self.seed([{'title': 'Story', 'url': 'https://example.invalid/same', 'body': 'NEW_BODY'}])
        self.assertEqual(finish_search(self.search, fresh, 'needle'), [])
        fresh[0]['url'] = 'https://example.invalid/current'
        self.assertIs(finish_search(self.search, fresh, 'new')[0], fresh[0])

    def test_stale_digest_missing_and_corrupt_bodies_are_partial_not_false_matches(self):
        rows = self.seed()
        with self.connection:
            self.connection.execute("UPDATE items SET data = 'invalid JSON' WHERE position = 0")
            self.connection.execute('DELETE FROM items WHERE position = 1')
        self.assertEqual(finish_search(self.search, rows, 'cache'), [])
        self.assertEqual(self.search.unavailable, 2)
        fresh = self.seed([{'title': 'Old title', 'body': 'OLD_NEEDLE'}])
        with self.connection:
            self.connection.execute('UPDATE items SET data = ?', (json.dumps({'body': 'NEW_NEEDLE'}),))
        self.assertEqual(finish_search(self.search, fresh, 'new'), [])
        self.assertEqual(self.search.unavailable, 1)

    def test_match_cache_eviction_never_drops_correct_full_search_results(self):
        rows = [{'title': f'Needle {index}', 'body': 'complete'} for index in range(40)]
        with mock.patch.object(archive_search, 'MATCH_CACHE_ENTRIES', 2), \
             mock.patch.object(archive_search, 'MATCH_CACHE_BYTES', 1200):
            self.assertEqual(finish_search(self.search, rows, 'needle'), rows)
            self.assertLessEqual(self.search.cache_stats()['entries'], 2)
            self.assertLessEqual(self.search.cache_stats()['estimated_bytes'], 1200)
            self.assertEqual(self.search.update(rows, 'needle', scope='fixture'), rows)

    def test_closed_session_releases_rows_body_references_and_match_cache(self):
        self.seed()
        standalone = BodyStore(self.connection)
        rows = dashboard.cached_items(self.connection, 'fixture', body_store=standalone)
        reference = weakref.ref(standalone)
        finish_search(self.search, rows, 'tail')
        worker = self.search._worker
        self.search.close()
        for thread in worker.threads:
            thread.join(1)
            self.assertFalse(thread.is_alive())
        self.assertEqual(self.search.cache_stats()['estimated_bytes'], 0)
        self.assertEqual(self.search.items, [])
        rows = None
        standalone.close()
        standalone = None
        gc.collect()
        self.assertEqual(self.search._rows, [])
        self.assertEqual(self.search._signature, ())
        self.assertEqual(self.search._matches, {})
        self.assertIsNone(reference())
        with self.assertRaisesRegex(RuntimeError, 'closed'):
            self.search.update([], 'query')

    def test_no_query_does_not_start_a_worker(self):
        rows = self.seed()
        self.assertEqual(self.search.update(rows, ''), rows)
        self.assertIsNone(self.search._worker)

    def test_memory_body_batches_are_bounded_and_contain_no_connection_or_reference(self):
        entered, release = threading.Event(), threading.Event()
        rows = self.seed([{'title': f'Article {index}', 'body': 'full context ' * 25000 + ' TAIL'}
                          for index in range(30)])

        def delayed(body):
            entered.set()
            release.wait(3)
            return body

        self.search._extract_text = delayed
        self.addCleanup(release.set)
        self.search.update(rows, 'tail', scope='fixture')
        self.assertTrue(entered.wait(1))
        for _ in range(10):
            self.search.update(rows, 'tail', scope='fixture')
        job = self.search._job
        with job.batches.mutex:
            queued = list(job.batches.queue)
        self.assertLessEqual(len(queued), archive_search.BODY_BATCH_QUEUE)
        for batch in queued:
            if batch is None:
                continue
            self.assertLessEqual(len(batch), archive_search.BODY_BATCH_ITEMS)
            for _, metadata, payload, serialized, digest in batch:
                self.assertIsInstance(metadata, str)
                self.assertIsInstance(payload, str)
                self.assertTrue(serialized)
                self.assertEqual(len(digest), 64)
                self.assertNotIsInstance(payload, (sqlite3.Connection, dashboard.BodyReference))
        self.assertEqual(self.store.cache_stats()['misses'], 0)
        release.set()

    def test_latest_job_replaces_queued_obsolete_work_without_growing_backlog(self):
        entered, release = threading.Event(), threading.Event()

        def delayed(body):
            entered.set()
            release.wait(3)
            return body

        self.search._extract_text = delayed
        self.addCleanup(release.set)
        rows = [{'title': 'Entry', 'body': 'only lastneedle matches'}]
        self.search.update(rows, 'first', scope='fixture')
        self.assertTrue(entered.wait(1))
        for number in range(50):
            self.search.update(rows, f'query{number}', scope='fixture')
            self.assertLessEqual(len(self.search._worker.pending), 2)
            self.assertLessEqual(self.search._worker.requests.qsize(), 1)
        self.search.update(rows, 'lastneedle', scope='fixture')
        release.set()
        self.assertEqual(finish_search(self.search, rows, 'lastneedle'), rows)

    def test_parser_failure_has_recovery_and_new_query_can_succeed(self):
        rows = self.seed()
        self.search._extract_text = lambda body: (_ for _ in ()).throw(RuntimeError('controlled parser failure'))
        self.assertEqual(finish_search(self.search, rows, 'tail'), [])
        self.assertIn('Search failed', self.search.error)
        self.search._extract_text = dashboard.search_body_text
        self.assertEqual(finish_search(self.search, rows, 'different'), [rows[1]])
        self.assertEqual(self.search.error, '')


class DiskSearchTests(unittest.TestCase):
    def test_rollback_journal_lock_fails_once_without_a_timeout_per_row_and_can_recover(self):
        with tempfile.TemporaryDirectory() as directory:
            with contextlib.closing(dashboard.open_cache(Path(directory) / 'archive.sqlite3')) as connection:
                dashboard.cache_items(connection, 'fixture', [{'title': str(index), 'body': 'needle'} for index in range(100)])
                # BEGIN EXCLUSIVE does not block readers in WAL; use the actual
                # rollback-mode lock this fallback/error regression exercises.
                connection.execute('PRAGMA journal_mode=DELETE')
                store, search = BodyStore(connection), dashboard.ArchiveSearch()
                try:
                    rows = dashboard.cached_items(connection, 'fixture', body_store=store)
                    connection.execute('BEGIN EXCLUSIVE')
                    started = time.monotonic()
                    self.assertEqual(finish_search(search, rows, 'needle'), [])
                    self.assertLess(time.monotonic()-started, 0.5)
                    self.assertIn('Search failed', search.error)
                    connection.rollback()
                    fresh = dashboard.cached_items(connection, 'fixture', body_store=store)
                    self.assertEqual(finish_search(search, fresh, 'needle'), fresh)
                    self.assertEqual(search.error, '')
                finally:
                    connection.rollback()
                    search.close()
                    store.close()

    def test_mixed_disk_and_memory_refs_are_read_on_the_correct_threads(self):
        with tempfile.TemporaryDirectory() as directory:
            with contextlib.closing(dashboard.open_cache(Path(directory) / 'archive.sqlite3')) as disk, \
                 contextlib.closing(dashboard.open_cache(':memory:')) as memory:
                dashboard.cache_items(disk, 'disk', [{'title': 'Disk article', 'body': 'disk_needle'}])
                dashboard.cache_items(memory, 'memory', [{'title': 'Memory article', 'body': 'memory_needle'}])
                disk_store, memory_store = BodyStore(disk), BodyStore(memory)
                search = dashboard.ArchiveSearch()
                try:
                    rows = dashboard.cached_items(disk, 'disk', body_store=disk_store) + \
                           dashboard.cached_items(memory, 'memory', body_store=memory_store)
                    self.assertEqual(finish_search(search, rows, 'needle'), rows)
                    self.assertEqual(search.unavailable, 0)
                finally:
                    search.close()
                    disk_store.close()
                    memory_store.close()

    def test_worker_owns_readonly_connection_closes_it_and_leaves_flags_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'archive ? #.sqlite3'
            with contextlib.closing(dashboard.open_cache(path)) as connection:
                dashboard.cache_items(connection, 'fixture', [{'title': 'Article', 'body': 'OWN_FULL_END'}])
                store, search = BodyStore(connection), dashboard.ArchiveSearch()
                original_connect = sqlite3.connect
                created, closed, statements = [], [], []

                class TrackedConnection(sqlite3.Connection):
                    def close(self):
                        closed.append(threading.get_ident())
                        super().close()

                def connect(database, **options):
                    self.assertTrue(options['uri'])
                    self.assertIn('mode=ro', database)
                    self.assertNotEqual(threading.get_ident(), threading.main_thread().ident)
                    created.append(threading.get_ident())
                    return original_connect(database, factory=TrackedConnection, **options)

                try:
                    rows = dashboard.cached_items(connection, 'fixture', body_store=store)
                    connection.set_trace_callback(statements.append)
                    with mock.patch.object(archive_search.sqlite3, 'connect', side_effect=connect):
                        self.assertEqual(finish_search(search, rows, 'full_end'), rows,
                                         (search.error, search.unavailable, created, closed))
                    self.assertEqual(len(created), 1)
                    self.assertEqual(closed, created)
                    self.assertFalse(any('SELECT data FROM items' in statement for statement in statements))
                    self.assertEqual(connection.execute('SELECT read, saved, hidden FROM items').fetchone(), (0, 0, 0))
                    with contextlib.closing(original_connect(store.readonly_uri, uri=True)) as readonly:
                        with self.assertRaises(sqlite3.OperationalError):
                            readonly.execute('DELETE FROM items')
                finally:
                    search.close()
                    store.close()

    def test_search_releases_read_cursor_before_parsing_so_ui_writes_do_not_block(self):
        with tempfile.TemporaryDirectory() as directory:
            with contextlib.closing(dashboard.open_cache(Path(directory) / 'archive.sqlite3')) as connection:
                dashboard.cache_items(connection, 'fixture', [{'title': 'Article', 'body': 'needle'}])
                store, search = BodyStore(connection), dashboard.ArchiveSearch()
                entered, release = threading.Event(), threading.Event()

                def delayed(body):
                    entered.set()
                    release.wait(3)
                    return body

                search._extract_text = delayed
                try:
                    rows = dashboard.cached_items(connection, 'fixture', body_store=store)
                    search.update(rows, 'needle', scope='fixture')
                    self.assertTrue(entered.wait(1))
                    started = time.monotonic()
                    dashboard.set_item_flag(connection, 'fixture', rows[0], 'saved', True)
                    self.assertLess(time.monotonic() - started, 0.5)
                    release.set()
                    self.assertEqual(finish_search(search, rows, 'needle'), rows)
                    self.assertEqual(search.items[0]['_saved'], '1')
                finally:
                    release.set()
                    search.close()
                    store.close()


class SearchRenderingTests(unittest.TestCase):
    def test_pending_empty_and_error_states_are_distinct_at_both_widths(self):
        source = {'id': 'fixture', 'title': 'Fixture', 'type': 'json', '_items': []}
        for width in (96, 180):
            for pending, error, expected in ((True, '', 'Searching…'), (False, '', 'No matching items'),
                                             (False, 'Search failed. Change / Search.', 'Search unavailable')):
                window = GridWindow(width)
                with mock.patch.multiple(dashboard.curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                    dashboard.draw(window, [source], 0, [], 0, 0, 'Fixture', 'preview', 'post', [],
                                   search_query='needle', search_pending=pending, search_error=error)
                _, split = dashboard.pane_layout(width)
                reader = '\n'.join(window.line(row)[split+2:] for row in range(2, window.height-2))
                self.assertIn(expected, reader)
                self.assertNotIn('OPEN ORIGINAL', reader)
                self.assertNotIn('COPY LINK', reader)


class SearchTerminalTests(unittest.TestCase):
    def test_real_pty_refresh_with_active_query_never_runs_a_synchronous_body_search(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'refresh.json'
            fixture.write_text(json.dumps([{'title': 'Same', 'url': 'https://example.invalid/same',
                                           'body': 'BEFORE_REFRESH needle'}]))
            bootstrap = ('import dashboard\n'
                         'original = dashboard.search_items\n'
                         'def no_blocking_search(items, query, include_filtered=False):\n'
                         '    if query.strip():\n'
                         '        raise AssertionError("Active query searched on the input thread")\n'
                         '    return original(items, query, include_filtered)\n'
                         'dashboard.search_items = no_blocking_search\n'
                         'dashboard.main()\n')
            with TerminalHarness('--json', str(fixture), '--cache', str(Path(directory) / 'demo.sqlite3'),
                                 bootstrap=bootstrap) as terminal:
                terminal.read_until(b'BEFORE_REFRESH')
                terminal.select_source('json')
                terminal.write(b'\t/needle\n')
                terminal.read_until(b'Filtered by /needle')
                fixture.write_text(json.dumps([{'title': 'Same', 'url': 'https://example.invalid/same',
                                               'body': 'AFTER_REFRESH needle'}]))
                terminal.write(b'r')
                terminal.read_until(b'AFTER_REFRESH')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)

    def run_slow(self, actions, expected, disk=False):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'search.json'
            fixture.write_text(json.dumps([
                {'title': 'First', 'body': 'OLD_BODY needle'},
                {'title': 'Second', 'body': 'NEW_BODY otherneedle'},
            ]))
            bootstrap = ('import dashboard, time\n'
                         'def delayed(body):\n'
                         '    print("WORKER_PARSE_STARTED", flush=True)\n'
                         '    time.sleep(2)\n'
                         '    return dashboard.extract_html_details(body)[0]\n'
                         'dashboard.search_body_text=delayed\n'
                         'dashboard.main()\n')
            cache = str(Path(directory) / 'demo.sqlite3') if disk else ':memory:'
            with TerminalHarness('--json', str(fixture), '--cache', cache, bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OLD_BODY')
                terminal.select_source('json')
                terminal.write(b'\t/needle\n')
                terminal.read_until(b'WORKER_PARSE_STARTED')
                terminal.read_until(b'Searching complete content')
                started = time.monotonic()
                terminal.write(actions)
                terminal.read_until(expected, timeout=0.8)
                self.assertLess(time.monotonic()-started, 0.8)
                terminal.write(b'q')
                self.assertEqual(terminal.wait(timeout=0.8), 0)

    def test_real_pty_can_clear_query_during_slow_memory_parse(self):
        self.run_slow(b'/\n', b'Search cleared.')

    def test_real_pty_can_show_help_during_slow_disk_parse_and_quit_after_return(self):
        self.run_slow(b'??', b'HELP', disk=True)

    def test_real_pty_quit_does_not_wait_for_slow_worker(self):
        self.run_slow(b'q', b'\x1b[?1049l')

    def test_real_pty_latest_query_cannot_show_first_query_body(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'switch.json'
            fixture.write_text(json.dumps([{'title': 'First', 'body': 'OLD_BODY oldneedle'},
                                           {'title': 'Second', 'body': 'NEW_BODY newneedle'}]))
            bootstrap = ('import dashboard, time\n'
                         'def delayed(body):\n'
                         '    if "OLD_BODY" in body:\n'
                         '        print("OLD_PARSE_STARTED", flush=True)\n'
                         '        time.sleep(0.35)\n'
                         '    return dashboard.extract_html_details(body)[0]\n'
                         'dashboard.search_body_text=delayed\n'
                         'dashboard.main()\n')
            with TerminalHarness('--json', str(fixture), '--cache', ':memory:', bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OLD_BODY')
                terminal.select_source('json')
                terminal.write(b'\t/oldneedle\n')
                terminal.read_until(b'OLD_PARSE_STARTED')
                terminal.output.clear()
                terminal.write(b'/newneedle\n')
                terminal.read_until(b'NEW_BODY')
                self.assertNotIn(b'OLD_BODY', terminal.output)
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)


if __name__ == '__main__':
    unittest.main()
