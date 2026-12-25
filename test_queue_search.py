import contextlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

import dashboard
import queue_search
from item_store import BodyStore, item_body
from test_dashboard import TerminalHarness, TODAY_FIXTURE_DAY


class PagedSearchTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'search.sqlite3'
        self.connection = dashboard.open_cache(self.path)
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.sources = [{'id': 'a', 'title': 'A', 'type': 'rss', 'exclude_title_terms': '["noise"]'},
                        {'id': 'b', 'title': 'B', 'type': 'rss'}]
        dashboard.cache_items(self.connection, 'a', [
            {'title': 'First', 'source': 'A', 'url': 'https://example.com/first', 'body': '<p>FIRST needle 漢字</p>',
             '_kind': 'feed', '_announcement_id': 'first-stable', 'published': TODAY_FIXTURE_DAY},
            {'title': 'Second', 'source': 'A', 'body': '<p>SECOND unique_end</p>'},
            {'title': 'Noise', 'body': 'FILTERED needle'},
        ], retain_days=30)
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.search = queue_search.QueueSearch(extract_text=dashboard.search_body_text,
                                              deduplicate=dashboard.deduplicate_items, worker_factory=dashboard.BackgroundWorker)
        self.addCleanup(self.search.close)
        self.addCleanup(dashboard.clear_content_caches)

    def finish(self, rows, query, timeout=5):
        self.search.update(rows, query)
        deadline = time.monotonic() + timeout
        while self.search.pending and time.monotonic() < deadline:
            self.search.update(rows, query)
            time.sleep(0.005)
        self.assertFalse(self.search.pending)
        self.assertFalse(self.search.error)
        return self.search.items

    def test_complete_own_body_unicode_multi_term_and_filtered_saved_exceptions(self):
        rows = self.store.rows(source_id='a')
        found = self.finish(rows, 'needle 漢字')
        self.assertEqual([r['title'] for r in found], ['First'])
        self.assertEqual(item_body(found[0]), '<p>FIRST needle 漢字</p>')
        self.assertEqual([r['title'] for r in self.finish(rows, 'unique_end')], ['Second'])
        self.assertEqual(list(self.finish(rows, 'missing')), [])
        self.store.set_include_filtered(True)
        noise = rows[2]
        dashboard.set_item_flag(self.connection, 'a', noise, 'saved', True)
        self.store.set_include_filtered(False)
        self.assertEqual([r['title'] for r in self.finish(rows, 'needle')], ['First', 'Noise'])

    def test_source_search_matches_members_before_deduplication_and_preserves_matching_body(self):
        dashboard.cache_items(self.connection, 'a', [
            {'title': 'No match', 'url': 'https://example.com/shared', 'body': 'OTHER_BODY'},
            {'title': 'Middle', 'url': 'https://example.com/middle', 'body': 'needle MIDDLE_BODY'},
            {'title': 'Matching second version', 'url': 'https://example.com/shared?utm_source=fixture',
             'body': 'needle SECOND_OWN_BODY'},
            {'title': 'Matching third version', 'url': 'https://example.com/shared?utm_source=third',
             'body': 'needle THIRD_OWN_BODY'},
            {'title': 'Noise', 'body': 'needle FILTERED_BODY'},
        ])
        raw = dashboard.cached_items(self.connection, 'a', body_store=self.bodies)
        dashboard.apply_source_filters({**self.sources[0], '_items': raw})
        expected = dashboard.deduplicate_items(dashboard.search_items(raw, 'needle'))
        found = self.finish(self.store.rows(source_id='a'), 'needle')
        signature = lambda rows: [{k: v for k, v in row.items() if k not in {'_body_ref', '_group_items'}} for row in rows]
        self.assertEqual(signature(found), signature(expected))
        self.assertEqual(item_body(found[1]), 'needle SECOND_OWN_BODY')
        self.assertEqual(found[1]['_dedupe_count'], '2')
        dashboard.set_item_flag(self.connection, 'a', found[1], 'read', True)
        self.store.invalidate(content=False)
        self.search.flags_changed(found[1], 'read', True)
        self.assertEqual(found[1]['_read'], '1')
        self.assertEqual(self.connection.execute("SELECT SUM(read) FROM items WHERE source_id = 'a'").fetchone()[0], 2)

    def test_metadata_search_does_not_read_article_bodies_on_either_thread(self):
        dashboard.cache_items(self.connection, 'a', [{'title': 'First', 'body': 'FIRST complete body'}])
        statements = []
        self.connection.set_trace_callback(statements.append)
        with mock.patch.object(BodyStore, '_load', side_effect=AssertionError('metadata match read a body')):
            self.assertEqual([r['title'] for r in self.finish(self.store.rows(source_id='a'), 'first')], ['First'])
        self.connection.set_trace_callback(None)
        self.assertFalse(any('SELECT data FROM items' in sql for sql in statements))
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_oversized_body_tail_is_not_truncated_by_paging_or_search_cache(self):
        dashboard.cache_items(self.connection, 'a', [{'title': 'Large', 'body': '<p>' + 'context ' * 180000 + ' FULL_FINAL_NEEDLE</p>'}])
        found = self.finish(self.store.rows(source_id='a'), 'full_final_needle')
        self.assertEqual([r['title'] for r in found], ['Large'])
        self.assertTrue(item_body(found[0]).endswith('FULL_FINAL_NEEDLE</p>'))

    def test_search_changes_never_publish_cancelled_results_and_backlog_remains_bounded(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.search.close()

        def slow(body):
            if 'FIRST' in body:
                started.set()
                release.wait(3)
            return dashboard.search_body_text(body)

        self.search = queue_search.QueueSearch(extract_text=slow, deduplicate=dashboard.deduplicate_items,
                                              worker_factory=dashboard.BackgroundWorker)
        self.addCleanup(self.search.close)
        rows = self.store.rows(source_id='a')
        self.search.update(rows, 'needle')
        self.assertTrue(started.wait(1))
        for index in range(30):
            self.search.update(rows, f'old{index}')
            self.assertLessEqual(len(self.search._worker.pending), 2)
        self.search.update(rows, 'unique_end')
        release.set()
        self.assertEqual([r['title'] for r in self.finish(rows, 'unique_end')], ['Second'])

    def test_slow_search_holds_no_metadata_read_lock_during_refresh_and_quits_promptly(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.search.close()

        def slow(body):
            started.set()
            release.wait(3)
            return dashboard.search_body_text(body)

        self.search = queue_search.QueueSearch(extract_text=slow, deduplicate=dashboard.deduplicate_items,
                                              worker_factory=dashboard.BackgroundWorker)
        self.addCleanup(self.search.close)
        rows = self.store.rows(source_id='a')
        self.search.update(rows, 'needle')
        self.assertTrue(started.wait(1))
        begin = time.monotonic()
        dashboard.cache_items(self.connection, 'a', [{'title': 'New', 'body': 'NEW_BODY needle'}], retain_days=30)
        self.assertLess(time.monotonic() - begin, 0.5)
        begin = time.monotonic()
        self.search.close()
        self.assertLess(time.monotonic() - begin, 0.1)
        release.set()
        deadline = time.monotonic() + 2
        while any(thread.is_alive() for thread in self.search._worker.threads) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(any(thread.is_alive() for thread in self.search._worker.threads))

    def test_only_the_worker_opens_and_reads_its_connection_and_main_updates_are_metadata_only(self):
        main_thread = threading.get_ident()
        threads = []
        connect = sqlite3.connect

        def inspect(*args, **kwargs):
            threads.append(threading.get_ident())
            return connect(*args, **kwargs)

        statements = []
        self.connection.set_trace_callback(statements.append)
        with mock.patch.object(queue_search.sqlite3, 'connect', inspect):
            self.assertEqual([r['title'] for r in self.finish(self.store.rows(source_id='a'), 'unique_end')], ['Second'])
        self.connection.set_trace_callback(None)
        self.assertTrue(threads)
        self.assertNotIn(main_thread, threads)
        self.assertFalse(any('SELECT data FROM items' in sql for sql in statements))

    def test_read_on_leave_in_search_removes_only_the_read_result_without_rescanning(self):
        rows = self.store.rows(view='unread')
        results = self.finish(rows, 'first')
        first = results[0]
        worker = self.search._worker
        dashboard.set_item_flag(self.connection, 'a', first, 'read', True)
        self.store.invalidate(content=False)
        self.search.flags_changed(first, 'read', True)
        with mock.patch.object(worker, 'submit', side_effect=AssertionError('flag-only gesture rescanned bodies')):
            self.assertEqual(len(self.search.update(rows, 'first')), 0)
        self.assertEqual(len(rows), 1)

    def test_minute_clock_does_not_rescan_unchanged_source_or_unread_search(self):
        rows = self.store.rows(view='unread')
        found = self.finish(rows, 'first')
        self.assertEqual(len(found), 1)
        worker = self.search._worker
        self.store.tick(self.store.cutoff + 86400 + 60)
        with mock.patch.object(worker, 'submit', side_effect=AssertionError('minute tick rescanned unchanged bodies')):
            self.assertEqual(len(self.search.update(rows, 'first')), 1)
        self.assertEqual(item_body(found[0]), '<p>FIRST needle 漢字</p>')

    def test_minute_clock_restarts_today_search_when_a_match_ages_out(self):
        now = 1791676800
        dashboard.cache_items(self.connection, 'a', [{'title': 'Boundary', 'published': '2026-10-10T00:00:01Z', 'body': 'BOUNDARY_END'}])
        self.store.tick(now)
        rows = self.store.rows(view='today')
        self.assertEqual(len(self.finish(rows, 'boundary')), 1)
        self.store.tick(now + 2)
        self.assertEqual(len(self.finish(rows, 'boundary')), 0)

    def test_idle_today_clock_preserves_completed_search_and_its_decoded_page(self):
        rows = self.store.rows(view='today')
        found = self.finish(rows, 'first')
        first, key = found[0], self.search.key
        self.store.tick(self.store.cutoff + 86400 + 60)
        with mock.patch.object(self.search._worker, 'submit', side_effect=AssertionError('idle Today search restarted')):
            self.assertIs(self.search.update(rows, 'first'), found)
            self.assertIs(found[0], first)
        self.assertEqual(self.search.key, key)
        self.assertEqual(item_body(first), '<p>FIRST needle 漢字</p>')

    def test_idle_today_clock_does_not_cancel_or_restart_pending_body_search(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.search.close()

        def slow(body):
            started.set()
            release.wait(3)
            return dashboard.search_body_text(body)

        self.search = queue_search.QueueSearch(extract_text=slow, deduplicate=dashboard.deduplicate_items,
                                              worker_factory=dashboard.BackgroundWorker)
        self.addCleanup(self.search.close)
        rows = self.store.rows(view='today')
        self.search.update(rows, 'needle')
        self.assertTrue(started.wait(1))
        key = self.search.key
        with mock.patch.object(self.search._worker, 'submit', side_effect=AssertionError('idle clock replaced pending search')):
            for _ in range(10):
                self.store.tick(self.store.cutoff + 86400 + 60)
                self.search.update(rows, 'needle')
                self.assertEqual(self.search.key, key)
        release.set()
        self.assertEqual([row['title'] for row in self.finish(rows, 'needle')], ['First'])

    def test_today_search_loses_aged_matching_member_even_when_its_duplicate_stays(self):
        now = 1791676800
        dashboard.cache_items(self.connection, 'a', [
            {'title': 'Older matching', 'url': 'https://example.com/shared',
             'published': '2026-10-10T00:00:01Z', 'body': 'OLD_MEMBER_NEEDLE'},
        ])
        dashboard.cache_items(self.connection, 'b', [
            {'title': 'Recent other', 'url': 'https://example.com/shared', 'body': 'OTHER_MEMBER_OWN_BODY',
             'published': '2026-10-10'},
        ])
        self.store.tick(now)
        rows = self.store.rows(view='today')
        found = self.finish(rows, 'old_member_needle')
        self.assertEqual([row['title'] for row in found], ['Older matching'])
        self.assertEqual(item_body(found[0]), 'OLD_MEMBER_NEEDLE')
        self.store.tick(now + 2)
        self.assertEqual(list(self.finish(rows, 'old_member_needle')), [])
        self.assertIn('Recent other', [row['title'] for row in rows])
        self.store.tick(now)
        self.assertEqual([row['title'] for row in self.finish(rows, 'old_member_needle')], ['Older matching'])

    def test_unsaving_filtered_matching_item_restarts_search_without_stale_snapshot(self):
        rows = self.store.rows(source_id='a')
        self.store.set_include_filtered(True)
        noise = rows[2]
        dashboard.set_item_flag(self.connection, 'a', noise, 'saved', True)
        self.store.set_include_filtered(False)
        found = self.finish(rows, 'filtered')
        selected = found[0]
        self.assertEqual(selected['title'], 'Noise')
        snapshot = self.store.flag_snapshot(selected)
        dashboard.set_item_flag(self.connection, 'a', selected, 'saved', False)
        self.store.flags_changed(snapshot)
        self.search.flags_changed(selected, 'saved', False)
        self.assertEqual(list(self.finish(rows, 'filtered')), [])

    def test_large_match_result_keeps_compact_ids_and_decodes_only_displayed_pages(self):
        dashboard.cache_items(self.connection, 'a', [{'title': f'Needle {i}', 'body': f'OWN_BODY_{i}'} for i in range(900)])
        rows = self.store.rows(source_id='a')
        found = self.finish(rows, 'needle')
        self.assertEqual(len(found), 900)
        self.assertIsInstance(found.identities, queue_search.array)
        self.assertEqual(found.identities.itemsize, 8)
        self.assertLessEqual(self.store.cache_stats()['decoded_rows'], 64)
        self.assertEqual(found[-1]['title'], 'Needle 899')
        self.assertEqual(item_body(found[-1]), 'OWN_BODY_899')
        self.assertLessEqual(self.store.cache_stats()['decoded_rows'], 64)

    def test_refresh_restarts_search_and_cannot_attach_new_body_to_old_metadata(self):
        rows = self.store.rows(source_id='a')
        old = self.finish(rows, 'first')[0]
        dashboard.cache_items(self.connection, 'a', [{'title': 'First changed', 'source': 'A', 'url': 'https://example.com/first',
                                                    'body': 'NEW_ONLY_NEEDLE', '_kind': 'feed', '_announcement_id': 'first-stable'}], retain_days=30)
        self.assertEqual(list(self.finish(rows, 'FIRST needle 漢字')), [])
        found = self.finish(rows, 'new_only_needle')
        self.assertEqual(found[0]['title'], 'First changed')
        self.assertEqual(item_body(found[0]), 'NEW_ONLY_NEEDLE')
        self.assertNotIn('NEW_ONLY_NEEDLE', item_body(old))

    def test_health_search_is_bounded_and_never_enters_an_archive_worker(self):
        rows = [{'title': 'Source health', 'source': 'Feed', 'body': 'fetch failed', '_kind': 'health'}]
        self.assertEqual(self.search.update(rows, 'failed', scope='health'), rows)
        self.assertIsNone(self.search._worker)
        self.assertEqual(self.search.update(rows, 'missing', scope='health'), [])

    def test_changed_search_batch_cannot_pair_a_later_body_with_an_earlier_identity(self):
        query = self.store.rows(source_id='a').query_plan
        job = queue_search.SearchJob(self.bodies.readonly_uri, self.store.settings, query, ('needle',), 2)
        original = queue_search.QueueStore.load_keys

        def removed(store, query, keys, **kwargs):
            return original(store, query, keys[1:], **kwargs)

        with mock.patch.object(queue_search.QueueStore, 'load_keys', removed):
            with self.assertRaisesRegex(RuntimeError, 'snapshot changed'):
                queue_search.scan(job, dashboard.search_body_text, dashboard.deduplicate_items, queue_search.MatchCache())


class PagedTerminalTests(unittest.TestCase):
    def test_source_search_uses_visible_records_and_merged_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            path, config = Path(directory) / 'cache.sqlite3', Path(directory) / 'config.toml'
            config.write_text('[[sources]]\nid="feed"\ntitle="Feed"\ntype="rss"\nurl="https://example.invalid/rss"\nexclude_title_terms=["noise"]\n')
            with contextlib.closing(dashboard.open_cache(path)) as connection:
                dashboard.cache_items(connection, 'feed', [
                    {'title': 'Visible', 'url': 'https://example.com/shared', 'body': 'MATCH_BODY', 'published': TODAY_FIXTURE_DAY},
                    {'title': 'Repeated', 'url': 'https://example.com/shared?utm_source=fixture', 'body': 'MATCH_BODY',
                     'published': TODAY_FIXTURE_DAY},
                    {'title': 'Noise', 'body': 'MATCH_BODY', 'published': TODAY_FIXTURE_DAY},
                ], retain_days=30)
            bootstrap = (
                'import dashboard,time\n'
                'original=dashboard.draw\n'
                'def draw(*args,**kw):\n'
                '    if kw.get("search_query") or (len(args)>11 and args[11]):\n'
                '        rows=args[3]\n'
                '        if rows:\n'
                '            print("SEARCH_ROWS="+str(len(rows))+":"+rows[0].get("_dedupe_count","1"),flush=True)\n'
                '    return original(*args,**kw)\n'
                'dashboard.draw=draw\n'
                'dashboard.source_items=lambda source,fetch=None: (time.sleep(10) or [])\n'
                'dashboard.main()\n'
            )
            with TerminalHarness('--config', str(config), '--cache', str(path), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'MATCH_BODY')
                terminal.select_source('feed')
                terminal.write(b'\t/match_body\n')
                terminal.read_until(b'SEARCH_ROWS=1:2')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)

    def test_large_queue_end_navigation_and_wheel_events_keep_pages_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            path, config = Path(directory) / 'cache.sqlite3', Path(directory) / 'config.toml'
            config.write_text('[[sources]]\nid="feed"\ntitle="Feed"\ntype="rss"\nurl="https://example.invalid/rss"\n')
            with contextlib.closing(dashboard.open_cache(path)) as connection:
                dashboard.cache_items(connection, 'feed', [
                    {'title': f'Story {i:05}', 'body': f'OWN_BODY_{i:05}', 'published': TODAY_FIXTURE_DAY}
                    for i in range(2100)], retain_days=30)
            bootstrap = (
                'import dashboard,json,time\n'
                'original=dashboard.draw\nstats={}\n'
                'def draw(*args,**kw):\n'
                '    rows=args[3]\n'
                '    if hasattr(rows,"store"):\n'
                '        stats.update(rows.store.cache_stats())\n'
                '        stats["selected"]=rows[args[4]]["title"] if rows else ""\n'
                '    return original(*args,**kw)\n'
                'dashboard.draw=draw\n'
                'dashboard.source_items=lambda source,fetch=None: (time.sleep(10) or [])\n'
                'dashboard.main()\nprint("PAGING_STATS="+json.dumps(stats))\n'
            )
            with TerminalHarness('--config', str(config), '--cache', str(path), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OWN_BODY_00000')
                terminal.select_source('feed')
                terminal.write(b'\tG')
                terminal.read_until(b'OWN_BODY_02099')
                terminal.write(b'\x1b[<64;45;10M\x1b[C\x1b[Aq')
                terminal.read_until(b'PAGING_STATS=')
                self.assertEqual(terminal.wait(), 0)
                stats = json.loads(terminal.output.split(b'PAGING_STATS=', 1)[1].splitlines()[0])
                self.assertEqual(stats['selected'], 'Story 02099')
                self.assertLessEqual(stats['entries'], stats['max_entries'])
                self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
                self.assertLess(stats['decoded_rows'], 500)
            with contextlib.closing(sqlite3.connect(path)) as connection:
                self.assertEqual(connection.execute('SELECT count(*) FROM items').fetchone()[0], 2100)


if __name__ == '__main__':
    unittest.main()
