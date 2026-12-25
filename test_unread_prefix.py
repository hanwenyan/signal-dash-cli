"""Only proven removed Unread stories may leave a reusable decoded prefix."""
import contextlib
from dataclasses import replace
import gc
import sqlite3
import unittest
from unittest import mock
import weakref

import dashboard
import queue_store
from item_store import BodyStore, item_body

NOW = 1791676800
VIEWS = ('unread', 'ai-updates', 'finance-updates')


def post(source, index, **values):
    return {'title': f'Acme raises $200 million in funding #{index}' if source == 'a' else f'{source} {index}',
            'url': f'https://fixture.invalid/story/{index}', 'published': '2026-10-11T00:00:00Z',
            'body': f'OWN_{source}_{index}_COMPLETE_END', '_kind': 'feed', **values}


class UnreadPrefixTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [
            {'id': 'a', 'title': 'Lab', 'type': 'rss', 'group': 'AI labs & APIs',
             'exclude_title_terms': '["noise"]'},
            {'id': 'b', 'title': 'Finance', 'type': 'rss', 'group': 'Business & finance'},
            {'id': 'mail', 'title': 'Mail', 'type': 'gmail'},
        ]
        for source in ('a', 'b'):
            dashboard.cache_items(self.connection, source, [post(source, index) for index in range(170)])
        dashboard.cache_items(self.connection, 'mail', [post('mail', index) for index in range(2)])
        with mock.patch.object(queue_store.time, 'time', return_value=NOW):
            self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)

    def change(self, item, flag='read', value=True, snapshot=None):
        snapshot = self.store.flag_snapshot(item) if snapshot is None else snapshot
        dashboard.set_item_flag(self.connection, 'virtual', item, flag, value)
        self.store.flags_changed(snapshot, flag=flag)

    def oracle(self, rows):
        query = rows.query_plan
        with contextlib.closing(self.connection.execute(query.winners +
                f' SELECT source_id,item_id FROM winners ORDER BY {query.order}', query.arguments)) as cursor:
            return cursor.fetchall()

    def assert_order(self, rows):
        self.assertEqual([(row['_source_id'], row['_item_id']) for row in rows], self.oracle(rows))
        self.assertEqual(self.store.counts(), self.store._count_values())

    def assert_budgets(self):
        stats = self.store.cache_stats()
        self.assertLessEqual(stats['entries'], stats['max_entries'])
        self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
        self.assertEqual(stats['estimated_bytes'], sum(cost for _, cost in self.store._pages.values()))
        self.assertLessEqual(stats['anchors'], stats['entries'])

    def test_warm_next_item_and_hint_need_no_page_query_decode_or_body_read(self):
        for include in (False, True):
            self.store.set_include_filtered(include)
            for view in VIEWS:
                with self.subTest(include=include, view=view):
                    rows = self.store.rows(view=view)
                    first, following = rows[0], rows[1]
                    self.assertEqual(first['_source_id'], 'a')  # Includes a cross-feed Finance match.
                    before = self.store.cache_stats()
                    self.change(first)
                    with mock.patch.object(self.store, 'page', side_effect=AssertionError('rebuilt warm prefix')), \
                         mock.patch.object(self.store, 'decode', side_effect=AssertionError('decoded warm metadata')), \
                         mock.patch.object(BodyStore, '_load', side_effect=AssertionError('loaded a body')):
                        self.assertIs(rows[0], following)
                        self.assertEqual(rows.find_index(following, hint=0), 0)
                    self.assertEqual(self.store.cache_stats()['page_queries'], before['page_queries'])
                    self.assertEqual(self.store.cache_stats()['decoded_rows'], before['decoded_rows'])
                    self.assertEqual(self.bodies.cache_stats()['misses'], 0)
                    self.assertEqual(self.store.counts(), self.store._count_values())
                    self.assert_budgets()

    def test_direct_full_page_replaces_partial_prefix_with_a_complete_page(self):
        rows = self.store.rows(view='unread')
        first = rows[0]
        self.change(first)
        before = self.store.cache_stats()['page_queries']
        page = self.store.page(rows, 0)
        self.assertEqual(len(page), queue_store.PAGE_SIZE)
        self.assertEqual([(row['_source_id'], row['_item_id']) for row in page], self.oracle(rows)[:64])
        self.assertEqual(self.store.cache_stats()['page_queries'], before + 1)
        self.assertIs(rows[63], page[63])
        self.assert_budgets()

    def test_tail_index_rebuilds_instead_of_indexing_a_short_prefix(self):
        rows = self.store.rows(view='unread')
        self.change(rows[0])
        before = self.store.cache_stats()['page_queries']
        self.assertEqual((rows[63]['_source_id'], rows[63]['_item_id']), self.oracle(rows)[63])
        self.assertEqual(self.store.cache_stats()['page_queries'], before + 1)
        self.assert_order(rows)

    def test_deep_and_reverse_pages_never_use_a_shifted_prefix_cursor(self):
        rows = self.store.rows(view='unread')
        first = rows[0]
        rows[64], rows[128]
        self.change(first)
        expected = self.oracle(rows)
        for index in (64, 63, 127, 128, 0, len(rows) - 1, 65):
            self.assertEqual((rows[index]['_source_id'], rows[index]['_item_id']), expected[index])
        self.assert_order(rows)
        self.assert_budgets()

    def test_removal_beyond_the_prefix_keeps_its_complete_cursor(self):
        rows = self.store.rows(view='unread')
        first, last, target = rows[0], rows[63], rows[128]
        before = self.store.cache_stats()['page_queries']
        self.change(target)
        self.assertIs(rows[0], first)
        self.assertIs(rows[63], last)
        self.assertEqual(self.store.cache_stats()['page_queries'], before)
        self.assert_order(rows)

    def test_uncached_hint_inside_a_partial_page_uses_ordinal_not_page_reload(self):
        rows = self.store.rows(view='unread')
        first, target = rows[0], rows[64]
        self.change(first)
        with mock.patch.object(self.store, 'page', side_effect=AssertionError('cold hint loaded a page')):
            self.assertEqual(rows.find_index(target, hint=63), 63)

    def test_repeated_reads_reuse_prefixes_with_exact_counts_and_own_bodies(self):
        rows = self.store.rows(view='unread')
        rows[0]
        before = self.store.cache_stats()['page_queries']
        for index in range(80):
            first, following = rows[0], rows[1]
            self.change(first)
            self.assertIs(rows[0], following)
            self.assertEqual(rows.find_index(following, hint=0), 0)
            self.assertEqual(self.store.counts(), self.store._count_values())
            self.assert_budgets()
        self.assertLessEqual(self.store.cache_stats()['page_queries'] - before, 2)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        self.assertEqual(item_body(rows[0]), 'OWN_a_80_COMPLETE_END')
        self.assert_order(rows)

    def test_partial_duplicate_read_rebuilds_affected_view_and_uses_peer_body(self):
        rows, updates = self.store.rows(view='unread'), self.store.rows(view='ai-updates')
        rows[0]
        next_update = updates[1]
        self.change(self.store.rows(source_id='a', raw=True)[0])
        self.assertIsNone(rows.cached_item(0))
        self.assertIs(updates[0], next_update)
        shared = next(row for row in rows if row['url'].endswith('/0') and row['_source_id'] != 'mail')
        self.assertEqual(shared['_source_id'], 'b')
        self.assertEqual(item_body(shared), 'OWN_b_0_COMPLETE_END')
        self.assert_order(rows)

    def test_marking_unread_cannot_reuse_a_prefix_missing_the_returning_story(self):
        rows = self.store.rows(view='unread')
        first = rows[0]
        self.change(first)
        self.assertIsNotNone(rows.cached_item(0))
        self.change(first, value=False)
        self.assertIsNone(rows.cached_item(0))
        self.assertEqual(item_body(rows[0]), 'OWN_a_0_COMPLETE_END')
        self.assert_order(rows)

    def test_save_hide_mode_and_stale_snapshot_discard_partial_prefixes(self):
        for action in ('saved', 'hidden', 'mode', 'stale'):
            with self.subTest(action=action):
                rows = self.store.rows(view='unread')
                self.change(rows[0])
                self.assertIsNotNone(rows.cached_item(0))
                target = rows[0]
                if action in {'saved', 'hidden'}:
                    self.change(target, flag=action)
                elif action == 'mode':
                    self.store.set_include_filtered(not self.store.include_filtered)
                else:
                    snapshot = self.store.flag_snapshot(target)
                    self.store.invalidate(content=False)
                    rows[0]
                    self.change(target, snapshot=snapshot)
                self.assertIsNone(rows.cached_item(0))
                self.assert_order(rows)

    def test_content_refresh_reloads_current_complete_body(self):
        rows = self.store.rows(view='unread')
        self.change(rows[0])
        old = rows[0]
        dashboard.cache_items(self.connection, 'a', [post('a', index, body=f'CURRENT_a_{index}_END') for index in range(170)])
        self.store.source_changed(None)
        self.assertIsNone(rows.cached_item(0))
        self.assertIsNot(rows[0], old)
        self.assertEqual(item_body(rows[0]), 'CURRENT_a_1_END')
        self.assert_order(rows)

    def test_complete_duplicate_group_larger_than_a_page_does_not_leave_a_peer(self):
        dashboard.cache_items(self.connection, 'b', [post('b', 0, title=f'Peer {index}') for index in range(75)])
        rows = self.store.rows(view='unread')
        first, following = rows[0], rows[1]
        self.assertGreater(len(first['_group_items']), queue_store.PAGE_SIZE)
        self.change(first)
        self.assertIs(rows[0], following)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM items WHERE source_id='b' AND read=0").fetchone(), (0,))
        self.assert_order(rows)

    def test_identity_only_story_and_media_choice_survive_prefix_reuse(self):
        dashboard.cache_items(self.connection, 'a', [post('a', -1, url='', published='2026-10-12T00:00:00Z'),
            *[post('a', index, images='["https://fixture.invalid/0.png","https://fixture.invalid/1.png"]') for index in range(170)]])
        rows = self.store.rows(view='unread')
        first, following = rows[0], rows[1]
        self.assertEqual(first['url'], '')
        self.change(first)
        self.assertIs(rows[0], following)
        following['_media_index'] = '1'  # Changed after invalidation, before a full-page refill.
        self.assertEqual(dashboard.media_index(rows[0]), 1)
        full = self.store.page(rows, 0)
        self.assertEqual(dashboard.media_index(full[0]), 1)
        self.assertEqual(item_body(full[0]), 'OWN_a_0_COMPLETE_END')
        self.assert_order(rows)

    def test_filtered_peer_returns_only_after_a_visibility_mode_change(self):
        for source in ('a', 'b'):
            posts = [post(source, index) for index in range(170)]
            posts[0].update(published='2026-10-12T00:00:00Z')
            if source == 'a':
                posts[0]['title'] = 'Noise funding story'
            dashboard.cache_items(self.connection, source, posts)
        self.store.set_include_filtered(True)
        self.store.counts()
        self.store.set_include_filtered(False)
        rows = self.store.rows(view='unread')
        first, following = rows[0], rows[1]
        self.assertEqual(first['_source_id'], 'b')
        self.change(first)
        self.assertIs(rows[0], following)
        self.assertEqual(self.connection.execute("SELECT read FROM items WHERE source_id='a' AND queue_title='noise funding story'").fetchone(), (0,))
        self.store.set_include_filtered(True)
        self.assertIsNone(rows.cached_item(0))
        self.assertEqual(item_body(rows[0]), 'OWN_a_0_COMPLETE_END')
        self.assert_order(rows)

    def test_clock_changes_do_not_expire_an_unread_prefix(self):
        rows = self.store.rows(view='unread')
        first, following = rows[0], rows[1]
        self.change(first)
        self.store.tick(NOW + 48 * 3600)
        self.assertIs(rows[0], following)
        self.assert_order(rows)

    def test_disabled_and_reduced_cache_budgets_keep_fresh_membership(self):
        for max_pages, max_bytes in ((0, 4 * 1024 * 1024), (1, 4 * 1024 * 1024), (8, 1)):
            with self.subTest(max_pages=max_pages, max_bytes=max_bytes):
                self.store.invalidate()
                self.store.max_pages, self.store.max_bytes = max_pages, max_bytes
                rows = self.store.rows(view='unread')
                first = rows[0]
                self.change(first)
                self.assertNotEqual(rows[0]['url'], first['url'])
                self.assert_budgets()
                self.assert_order(rows)

    def test_close_releases_retained_body_references_and_prefix_markers(self):
        rows = self.store.rows(view='unread')
        first = rows[0]
        reference = weakref.ref(rows[1]['_body_ref'])
        self.change(first)
        self.assertIsNotNone(reference())
        self.store.close()
        gc.collect()
        self.assertIsNone(reference())
        self.assertEqual(self.store.cache_stats()['entries'], 0)
        self.assertEqual(self.store.cache_stats()['anchors'], 0)

    def test_prefix_cache_hits_participate_in_existing_lru_eviction(self):
        self.store.max_pages = 2
        rows = self.store.rows(view='unread')
        first, following = rows[0], rows[1]
        self.change(first)
        source = self.store.rows(source_id='a')
        source[0]
        self.assertIs(rows[0], following)
        self.store.rows(source_id='b')[0]
        self.assertIs(rows.cached_item(0), following)
        self.assertIsNone(source.cached_item(0))
        self.assert_budgets()

    def test_failed_refill_drops_old_charge_then_recovers_current_complete_page(self):
        rows = self.store.rows(view='unread')
        self.change(rows[0])
        with mock.patch.object(self.store, '_page_keys', side_effect=sqlite3.OperationalError('owned refill failure')):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'owned refill failure'):
                self.store.page(rows, 0)
        self.assertEqual(self.store.cache_stats()['entries'], 0)
        self.assertEqual(self.store.cache_stats()['estimated_bytes'], 0)
        self.assertEqual(self.store.cache_stats()['anchors'], 0)
        self.assertEqual(item_body(rows[0]), 'OWN_a_1_COMPLETE_END')
        self.assert_order(rows)

    def test_author_policy_change_discards_a_partial_prefix_and_selects_current_peer(self):
        dashboard.cache_items(self.connection, 'a', [post('a', index, author='/u/muted') for index in range(170)])
        rows = self.store.rows(view='unread')
        self.change(rows[0])
        old = rows[0]
        settings = tuple(replace(policy, authors=('muted',)) if policy.identity == 'a' else policy
                         for policy in self.store.settings)
        self.store.authors_changed(None, settings)
        self.assertIsNone(rows.cached_item(0))
        self.assertIsNot(rows[0], old)
        self.assertEqual(item_body(rows[0]), 'OWN_b_1_COMPLETE_END')
        self.assert_order(rows)

    def test_mixed_flags_scopes_and_modes_keep_complete_window_order_and_own_bodies(self):
        for step in range(24):
            self.store.set_include_filtered(step % 4 == 0)
            rows = self.store.rows(view=VIEWS[step % len(VIEWS)])
            if not rows:
                continue
            target = rows[min(step % 7, len(rows) - 1)]
            flag = ('read', 'read', 'read', 'saved', 'hidden', 'read')[step % 6]
            self.change(target, flag=flag, value=step % 5 != 0)
            for view in VIEWS:
                current = self.store.rows(view=view)
                self.assert_order(current)
                for index in {0, len(current) - 1} if current else ():
                    row = current[index]
                    with contextlib.closing(self.connection.execute(
                            "SELECT json_extract(data,'$.body') FROM items WHERE source_id=? AND item_id=?",
                            (row['_source_id'], row['_item_id']))) as cursor:
                        self.assertEqual(item_body(row), cursor.fetchone()[0])
            self.assert_budgets()


if __name__ == '__main__':
    unittest.main()
