"""Clock-only queue changes must not flush unrelated pages or read bodies."""

from datetime import datetime, timezone
import json
import unittest
from unittest import mock

import dashboard
import queue_store
from item_store import BodyStore, item_body


NOW = 1791676800


def post(title, offset=None, **fields):
    item = {'title': title, 'body': title + '_OWN_END', **fields}
    if offset is not None:
        item['published'] = datetime.fromtimestamp(NOW - 86400 + offset, timezone.utc).isoformat()
    return item


class QueueClockTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [
            {'id': '__today__', 'title': 'Today', 'type': 'combined', 'view': 'today'},
            {'id': 'a', 'title': 'A', 'type': 'rss', 'exclude_title_terms': '["meme"]'},
            {'id': 'b', 'title': 'B', 'type': 'rss', 'exclude_categories': '["noise"]'},
            {'id': 'mail', 'title': 'Mail', 'type': 'gmail'},
            {'id': 'local', 'title': 'Local', 'type': 'local'},
        ]

    def seed(self, source, items):
        dashboard.cache_items(self.connection, source, items, retain_days=30)

    def store(self):
        with mock.patch.object(queue_store.time, 'time', return_value=NOW):
            store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(store.close)
        return store

    def warm(self, store):
        rows = {name: store.rows(view=name) for name, _ in dashboard.VIRTUAL_VIEWS if name != 'health'}
        rows['a'] = store.rows(source_id='a')
        rows['raw'] = store.rows(source_id='a', raw=True)
        first = {name: queue[0] for name, queue in rows.items() if queue}
        return rows, first

    def test_idle_tick_preserves_pages_badges_search_tokens_and_gallery_choice(self):
        self.seed('a', [post('Recent', 80000, image='https://fixture.invalid/image.png'), post('Undated')])
        self.seed('mail', [post('Mail', 80000)])
        store = self.store()
        rows, first = self.warm(store)
        first['a']['_media_index'] = '1'
        counts, stats = store.counts(), store.cache_stats()
        tokens = {name: (queue.token, queue.search_token) for name, queue in rows.items()}
        statements = []
        self.connection.set_trace_callback(statements.append)
        self.addCleanup(self.connection.set_trace_callback, None)
        with mock.patch.object(store, '_count_values', side_effect=AssertionError('idle clock recounted the archive')):
            store.tick(NOW + 60)
            self.assertIs(store.counts(), counts)
            for name, before in first.items():
                self.assertIs(rows[name][0], before, name)
        self.assertEqual(store.cache_stats(), stats)
        self.assertEqual(tokens, {name: (queue.token, queue.search_token) for name, queue in rows.items()})
        self.assertEqual(first['a']['_media_index'], '1')
        self.assertEqual(len(statements), 1)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_identical_clock_time_executes_no_sql(self):
        self.seed('a', [post('Undated')])
        store = self.store()
        store.counts()
        statements = []
        self.connection.set_trace_callback(statements.append)
        self.addCleanup(self.connection.set_trace_callback, None)
        store.tick(NOW)
        self.assertEqual(statements, [])

    def test_clock_probe_uses_an_indexed_date_range_not_an_archive_position_scan(self):
        self.seed('a', [post(f'Older {i}', -86400) for i in range(1100)])
        self.seed('b', [post('Boundary', 1)])
        store = self.store()
        store.counts()
        statements = []
        self.connection.set_trace_callback(statements.append)
        store.tick(NOW + 2)
        self.connection.set_trace_callback(None)
        self.assertEqual(len(statements), 1)
        details = [row[-1] for row in self.connection.execute('EXPLAIN QUERY PLAN ' + statements[0])]
        self.assertTrue(any('items_queue_until' in detail and 'queue_until>?' in detail and 'queue_until<?' in detail
                            for detail in details), details)
        self.assertFalse(any('items_source_position' in detail for detail in details), details)

    def test_boundary_invalidates_only_today_and_recounts_it_lazily(self):
        self.seed('a', [post('Boundary', 1), post('Recent', 80000, image='https://fixture.invalid/image.png')])
        self.seed('mail', [post('Mail', 80000)])
        store = self.store()
        rows, first = self.warm(store)
        generation, before = store.generation, store.cache_stats()
        today_token, source_token = rows['today'].token, rows['a'].token
        with mock.patch.object(store, '_count_values', side_effect=AssertionError('clock recounted unrelated views')):
            with mock.patch.object(store, '_today_count_values', wraps=store._today_count_values) as count:
                store.tick(NOW + 2)
                self.assertEqual(count.call_count, 0)
                self.assertEqual(store.generation, generation)
                self.assertEqual(rows['a'].token, source_token)
                self.assertNotEqual(rows['today'].token, today_token)
                for name, item in first.items():
                    if name != 'today':
                        self.assertIs(rows[name][0], item, name)
                self.assertEqual(len(rows['today']), 2)
                self.assertEqual(rows['today'].unread_count, 2)
                self.assertEqual(count.call_count, 1)
        self.assertEqual(store.cache_stats()['page_queries'], before['page_queries'])
        self.assertEqual(store.cache_stats()['entries'], before['entries'] - 1)
        self.assertEqual(self.sources[0]['_queue_unread'], '2')
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_inclusive_boundary_and_clock_rollback_match_existing_view_semantics(self):
        self.seed('a', [post('Before', -1), post('Old cutoff', 0), post('Middle', 1),
                        post('New cutoff', 60), post('After', 61), post('Undated')])
        store = self.store()
        today = store.rows(view='today')
        for offset in (0, 60, 61, 62, 0, -1, 60):
            store.tick(NOW + offset)
            source = {**self.sources[1], '_items': dashboard.cached_items(self.connection, 'a', body_store=self.bodies)}
            expected = dashboard.view_items('today', [source], now=NOW + offset)
            self.assertEqual([row['title'] for row in today], [row['title'] for row in expected], offset)
            self.assertEqual(len(store.rows(view='unread')), 6)
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 6)

    def test_hidden_local_removed_and_filtered_rows_do_not_invalidate_today(self):
        self.seed('a', [post('Meme', 1), post('Hidden', 1), post('Undated'), post('Still recent', 80000)])
        self.seed('b', [post('Category', 1, categories='["noise"]')])
        self.seed('removed', [post('Removed', 1)])
        self.seed('local', [post('Local', 1)])
        with self.connection:
            self.connection.execute("UPDATE items SET hidden = 1 WHERE json_extract(summary, '$.title') = 'Hidden'")
        store = self.store()
        today = store.rows(view='today')
        first, token = today[0], today.token
        with mock.patch.object(store, '_count_values', side_effect=AssertionError('ineligible boundary triggered a recount')):
            store.tick(NOW + 2)
            self.assertIs(today[0], first)
        self.assertEqual(today.token, token)

    def test_saved_filtered_exception_ages_out_without_losing_saved_content(self):
        self.seed('a', [post('Meme', 1), post('Undated')])
        item = dashboard.cached_items(self.connection, 'a')[0]
        dashboard.set_item_flag(self.connection, 'a', item, 'saved', True)
        store = self.store()
        self.assertEqual(len(store.rows(view='today')), 1)
        saved = store.rows(view='saved')
        first = saved[0]
        store.tick(NOW + 2)
        self.assertEqual(list(store.rows(view='today')), [])
        self.assertIs(saved[0], first)
        self.assertEqual(item_body(saved[0]), 'Meme_OWN_END')

    def test_show_filtered_boundary_still_updates_today(self):
        self.seed('a', [post('Meme', 1), post('Undated')])
        store = self.store()
        store.set_include_filtered(True)
        today = store.rows(view='today')
        self.assertEqual(len(today), 1)
        store.tick(NOW + 2)
        self.assertEqual(list(today), [])
        self.assertEqual(len(store.rows(source_id='a')), 2)

    def test_duplicate_membership_updates_unread_badge_even_when_total_stays_equal(self):
        shared = 'https://fixture.invalid/shared'
        self.seed('a', [post('Older unread', 1, url=shared)])
        self.seed('b', [post('Newer read', 5, url=shared, images=json.dumps(['https://fixture.invalid/one.png', 'https://fixture.invalid/two.png']))])
        with self.connection:
            self.connection.execute("UPDATE items SET read = 1 WHERE source_id = 'b'")
        store = self.store()
        today = store.rows(view='today')
        self.assertEqual((len(today), today.unread_count), (1, 1))
        self.assertEqual(today[0]['_dedupe_count'], '2')
        today[0]['_media_index'] = '1'
        store.tick(NOW + 2)
        self.assertEqual((len(today), today.unread_count), (1, 0))
        self.assertEqual(today[0]['title'], 'Newer read')
        self.assertNotIn('_dedupe_count', today[0])
        self.assertEqual(dashboard.media_index(today[0]), 1)
        self.assertEqual(item_body(today[0]), 'Newer read_OWN_END')
        self.assertEqual(self.sources[0]['_queue_unread'], '0')

    def test_flag_snapshot_spanning_a_clock_boundary_cannot_subtract_old_today_membership(self):
        self.seed('a', [post('Boundary', 1), post('Recent', 80000)])
        store = self.store()
        boundary = store.rows(source_id='a')[0]
        snapshot = store.flag_snapshot(boundary)
        store.tick(NOW + 2)
        self.assertEqual(len(store.rows(view='today')), 1)
        dashboard.set_item_flag(self.connection, 'a', boundary, 'read', True)
        store.flags_changed(snapshot)
        self.assertEqual((len(store.rows(view='today')), store.rows(view='today').unread_count), (1, 1))
        self.assertEqual(len(store.rows(view='unread')), 1)

    def test_idle_clock_between_snapshot_and_flag_change_preserves_incremental_counts(self):
        self.seed('a', [post('Recent', 80000), post('Undated')])
        store = self.store()
        item = store.rows(source_id='a')[0]
        snapshot = store.flag_snapshot(item)
        store.tick(NOW + 60)
        with mock.patch.object(store, '_count_values', wraps=store._count_values) as count:
            dashboard.set_item_flag(self.connection, 'a', item, 'read', True)
            store.flags_changed(snapshot)
            self.assertEqual(store.rows(view='today').unread_count, 0)
            self.assertEqual(count.call_count, 1)
            self.assertTrue(count.call_args.args and count.call_args.args[0])

    def test_content_change_before_clock_still_invalidates_all_stale_pages(self):
        self.seed('a', [post('Before', 80000, url='https://fixture.invalid/stable')])
        store = self.store()
        rows = store.rows(source_id='a')
        first = rows[0]
        self.seed('a', [post('After', 80000, url='https://fixture.invalid/stable')])
        store.tick(NOW + 60)
        self.assertEqual(rows[0]['title'], 'After')
        self.assertEqual(item_body(rows[0]), 'After_OWN_END')
        self.assertEqual(item_body(first), 'Before_OWN_END')

    def test_cold_counts_use_current_cutoff_without_eager_or_double_recount(self):
        self.seed('a', [post('Boundary', 1), post('Recent', 80000)])
        store = self.store()
        with mock.patch.object(store, '_count_values', wraps=store._count_values) as count:
            with mock.patch.object(store, '_today_count_values', side_effect=AssertionError('cold clock eagerly recounted Today')):
                store.tick(NOW + 2)
                self.assertEqual(count.call_count, 0)
                self.assertEqual(len(store.rows(view='today')), 1)
                self.assertEqual(count.call_count, 1)

    def test_undated_invalid_and_future_dates_stay_stable_without_recount(self):
        self.seed('a', [post('Undated'), post('Invalid', published='invalid'), post('Future', 172800)])
        store = self.store()
        today = store.rows(view='today')
        token = today.token
        self.assertEqual([row['title'] for row in today], ['Future'])
        self.assertEqual(len(store.rows(view='unread')), 3)
        with mock.patch.object(store, '_count_values', side_effect=AssertionError('stable dates triggered a recount')):
            for offset in (1, 60, 600):
                store.tick(NOW + offset)
                self.assertEqual(len(today), 1)
        self.assertEqual(today.token, token)

    def test_repeated_boundaries_keep_cache_bytes_exact_and_pages_bounded(self):
        self.seed('a', [post(f'Boundary {i}', i) for i in range(1, 20)] + [post('Undated')])
        store = self.store()
        rows, _ = self.warm(store)
        for offset in range(22):
            store.tick(NOW + offset)
            for row in rows.values():
                if row:
                    row[0]
            stats = store.cache_stats()
            self.assertLessEqual(stats['entries'], stats['max_entries'])
            self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
            self.assertEqual(stats['estimated_bytes'], sum(cost for _, cost in store._pages.values()))
            self.assertEqual(len(rows['today']), 19 - min(19, max(0, offset - 1)))
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_empty_configuration_clock_does_not_query_or_dirty_counts(self):
        self.sources.clear()
        store = self.store()
        before = store.counts()
        statements = []
        self.connection.set_trace_callback(statements.append)
        self.addCleanup(self.connection.set_trace_callback, None)
        store.tick(NOW + 60)
        self.assertIs(store.counts(), before)
        self.assertEqual(statements, [])


if __name__ == '__main__':
    unittest.main()
