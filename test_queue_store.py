"""Paged queues must preserve the existing list implementation's behavior."""

import contextlib
import curses
import gc
import json
import random
from pathlib import Path
import tempfile
import time
import unittest
import weakref
from unittest import mock

import item_content
import dashboard
from item_store import BodyStore, item_body
from test_dashboard import GridWindow


class PagedQueueTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.body_store = BodyStore(self.connection)
        self.addCleanup(self.connection.close)
        self.addCleanup(self.body_store.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [
            {'id': 'a', 'title': 'A', 'type': 'rss', 'exclude_title_terms': '["meme"]'},
            {'id': 'b', 'title': 'B', 'type': 'rss', 'exclude_authors': '["u/noise"]'},
            {'id': 'mail', 'title': 'Mail', 'type': 'gmail'},
            {'id': 'local', 'title': 'Local', 'type': 'local'},
        ]

    def seed(self, source, items):
        dashboard.cache_items(self.connection, source, items, retain_days=30)

    def store(self):
        store = dashboard.make_queue_store(self.connection, self.sources, self.body_store)
        self.addCleanup(store.close)
        return store

    def golden(self, view=None, source=None, include=False, now=None):
        sources = [{**s, '_items': dashboard.cached_items(self.connection, s['id'], body_store=self.body_store)}
                   for s in self.sources]
        for row in sources:
            dashboard.apply_source_filters(row)
        if view:
            return dashboard.view_items(view, sources, now=now, include_filtered=include)
        rows = next(s['_items'] for s in sources if s['id'] == source)
        return dashboard.deduplicate_items(dashboard.search_items(rows, '', include))

    def signatures(self, rows):
        return [{key: value for key, value in row.items() if key not in {'_body_ref', '_group_items'}}
                for row in rows]

    def test_every_view_and_source_matches_list_semantics_across_dates_filters_and_groups(self):
        now = 1791676800
        self.seed('a', [
            {'title': 'Older representative', 'source': 'A', 'url': 'https://example.com/shared',
             'published': '2026-10-10T23:00:00Z', 'body': 'A_OWN_BODY'},
            {'title': 'Meme excluded', 'source': 'A', 'body': 'FILTERED'},
            {'title': 'Undated', 'source': 'A', 'body': 'UNDATED'},
            {'title': 'Old', 'source': 'A', 'published': '2020-01-01T00:00:00Z', 'body': 'OLD'},
            {'title': 'Negative date', 'source': 'A', 'published': '1960-01-01T00:00:00Z', 'body': 'NEGATIVE'},
            {'title': 'Broken date', 'source': 'A', 'published': 'bad date', 'body': 'BROKEN'},
        ])
        self.seed('b', [
            {'title': 'Newer representative', 'source': 'B', 'url': 'https://example.com/shared?utm_x=1',
             'published': '2026-10-11T00:00:00Z', 'body': 'B_OWN_BODY', 'image': 'https://example.com/pic.png'},
            {'title': 'Author excluded', 'source': 'B', 'author': '/u/Noise', 'body': 'AUTHOR'},
            {'title': 'Video', 'source': 'B', 'body': 'VIDEO', 'video': 'https://example.com/video'},
        ])
        self.seed('mail', [{'title': 'Mail', 'source': 'Mail', 'body': 'MAIL', 'published': '2026-10-11T00:00:00Z'}])
        self.seed('local', [{'title': 'Local', 'source': 'Local', 'body': 'LOCAL'}])
        rows = dashboard.cached_items(self.connection, 'a')
        dashboard.set_item_flag(self.connection, 'a', rows[0], 'read', True)
        dashboard.set_item_flag(self.connection, 'a', rows[1], 'saved', True)
        dashboard.set_item_flag(self.connection, 'a', rows[3], 'hidden', True)
        store = self.store()
        store.tick(now)
        for include in (False, True):
            store.set_include_filtered(include)
            for view, _ in dashboard.VIRTUAL_VIEWS:
                if view == 'health':
                    continue
                with self.subTest(view=view, include=include):
                    actual = store.rows(view=view)
                    expected = self.golden(view=view, include=include, now=now)
                    self.assertEqual(self.signatures(actual), self.signatures(expected))
                    self.assertEqual(actual.unread_count, sum(row.get('_read') != '1' for row in expected))
            for source in self.sources:
                with self.subTest(source=source['id'], include=include):
                    actual = store.rows(source_id=source['id'])
                    expected = self.golden(source=source['id'], include=include)
                    self.assertEqual(self.signatures(actual), self.signatures(expected))
                    self.assertEqual(actual.unread_count, sum(row.get('_read') != '1' for row in expected))

    def test_page_navigation_and_counts_decode_only_bounded_metadata_and_no_bodies(self):
        self.seed('a', [{'title': f'Post {i}', 'body': f'BODY_{i}_END', 'url': f'https://example.com/{i}'}
                        for i in range(1100)])
        store = self.store()
        rows = store.rows(source_id='a')
        with mock.patch.object(item_content, 'html_details', side_effect=AssertionError('queue parsed HTML')):
            self.assertEqual(len(rows), 1100)
            self.assertEqual(rows.unread_count, 1100)
            self.assertEqual(store.cache_stats()['decoded_rows'], 0)
            self.assertEqual(rows[0]['title'], 'Post 0')
            self.assertEqual(rows[-1]['title'], 'Post 1099')
            self.assertEqual([row['title'] for row in rows[62:68]], [f'Post {i}' for i in range(62, 68)])
            self.assertLessEqual(store.cache_stats()['decoded_rows'], 3 * store.page_size)
        self.assertEqual(self.body_store.cache_stats()['misses'], 0)
        self.assertEqual(item_body(rows[1044]), 'BODY_1044_END')
        self.assertEqual(self.body_store.cache_stats()['misses'], 1)

    def test_draw_without_prepopulated_badges_does_not_iterate_entire_paged_archive(self):
        self.seed('a', [{'title': f'Post {i}', 'url': f'https://example.com/{i}', 'body': f'OWN_BODY_{i}'} for i in range(1100)])
        store = self.store()
        store.counts()  # Cache counts before combined panes are inserted.
        for source in self.sources:
            source['_items'] = store.rows(source_id=source['id'], raw=True)
        self.sources[:0] = [{'id': '__unread__', 'title': 'Unread', 'type': 'combined', 'view': 'unread',
                             '_items': store.rows(view='unread')}]
        for source in self.sources:
            source.pop('_queue_unread', None)
        window = GridWindow()
        with mock.patch.object(curses, 'ACS_HLINE', 0, create=True), mock.patch.object(curses, 'ACS_VLINE', 0, create=True):
            dashboard.draw(window, self.sources, 0, store.rows(view='unread'), 1020, 0, 'Ready', 'items', 'post', [])
        self.assertLessEqual(store.cache_stats()['decoded_rows'], 128)
        self.assertIn('1100', window.line(2))
        self.assertEqual(self.body_store.cache_stats()['misses'], 1)

    def test_flags_groups_filters_counts_and_complete_own_bodies_survive_invalidation(self):
        shared = 'https://example.com/shared'
        self.seed('a', [{'title': 'A first', 'source': 'A', 'url': shared, 'body': 'A_BODY'},
                        {'title': 'Meme', 'source': 'A', 'body': 'MEME_BODY'}])
        self.seed('b', [{'title': 'B first', 'source': 'B', 'url': shared, 'body': 'B_BODY'},
                        {'title': 'B second', 'body': 'B_SECOND'}])
        store = self.store()
        rows = store.rows(view='unread')
        first = rows[0]
        self.assertEqual(first['_dedupe_count'], '2')
        self.assertEqual(item_body(first), 'A_BODY')
        dashboard.set_item_flag(self.connection, 'a', first, 'read', True)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['title'], 'B second')
        self.assertEqual(item_body(rows[0]), 'B_SECOND')
        store.set_include_filtered(True)
        meme = store.rows(source_id='a')[1]
        dashboard.set_item_flag(self.connection, 'a', meme, 'saved', True)
        store.set_include_filtered(False)
        self.assertEqual([r['title'] for r in store.rows(view='saved')], ['Meme'])
        self.assertEqual(store.rows(view='saved').unread_count, 1)
        dashboard.set_item_flag(self.connection, 'a', meme, 'hidden', True)
        self.assertEqual(len(store.rows(view='saved')), 0)

    def test_flag_deltas_update_all_counts_without_rescanning_unrelated_stories(self):
        self.seed('a', [{'title': f'Post {i}', 'source': 'A', 'url': f'https://example.com/{i}', 'body': 'OWN'} for i in range(600)])
        self.seed('b', [{'title': 'Duplicate', 'source': 'B', 'url': 'https://example.com/0', 'body': 'OTHER', 'image': 'https://example.com/image.png'}])
        store = self.store()
        store.counts()
        first = store.rows(view='unread')[0]
        with mock.patch.object(store, '_count_values', wraps=store._count_values) as count:
            for flag, value in [('read', True), ('saved', True), ('read', False), ('hidden', True)]:
                snapshot = store.flag_snapshot(first)
                dashboard.set_item_flag(self.connection, 'a', first, flag, value)
                store.flags_changed(snapshot)
                for view, _ in dashboard.VIRTUAL_VIEWS:
                    if view == 'health':
                        continue
                    expected = self.golden(view=view)
                    self.assertEqual(len(store.rows(view=view)), len(expected), view)
                    self.assertEqual(store.rows(view=view).unread_count, sum(row.get('_read') != '1' for row in expected), view)
            self.assertEqual(count.call_count, 8)
            self.assertTrue(all(call.args[0] for call in count.call_args_list))
        self.assertEqual(self.body_store.cache_stats()['misses'], 0)

    def test_unsaving_filtered_search_result_removes_it_without_snapshot_crash(self):
        # The queue's saved exception changes visibility when it is removed.
        self.seed('a', [{'title': 'Meme', 'body': 'COMPLETE_BODY'}])
        store = self.store()
        store.set_include_filtered(True)
        item = store.rows(source_id='a')[0]
        snapshot = store.flag_snapshot(item)
        dashboard.set_item_flag(self.connection, 'a', item, 'saved', True)
        store.flags_changed(snapshot)
        store.set_include_filtered(False)
        self.assertEqual(len(store.rows(source_id='a')), 1)
        snapshot = store.flag_snapshot(item)
        dashboard.set_item_flag(self.connection, 'a', item, 'saved', False)
        store.flags_changed(snapshot)
        self.assertEqual(len(store.rows(source_id='a')), 0)
        self.assertEqual(self.sources[0]['_filtered_count'], '1')

    def test_stable_selection_lookup_does_not_decode_the_entire_queue(self):
        self.seed('a', [{'title': f'Post {i}', 'body': f'BODY_{i}', 'url': f'https://example.com/{i}'} for i in range(300)])
        store = self.store()
        rows = store.rows(source_id='a')
        previous = rows[225]
        self.seed('a', [{'title': 'New', 'url': 'https://example.com/new', 'body': 'NEW'}])
        decoded = store.cache_stats()['decoded_rows']
        self.assertEqual(dashboard.selected_item_index(rows, previous), 226)
        self.assertEqual(store.cache_stats()['decoded_rows'], decoded)
        self.assertEqual(item_body(rows[226]), 'BODY_225')

    def test_clock_boundary_updates_today_without_deleting_older_unread_content(self):
        now = 1791676800
        self.seed('a', [{'title': 'Boundary', 'published': '2026-10-10T00:00:01Z', 'body': 'FULL_END'},
                        {'title': 'Undated', 'body': 'UNDATED'}])
        store = self.store()
        store.tick(now)
        today = store.rows(view='today')
        self.assertEqual([r['title'] for r in today], ['Boundary'])
        store.tick(now + 2)
        self.assertEqual(list(today), [])
        self.assertEqual(len(store.rows(view='unread')), 2)
        self.assertEqual(self.connection.execute('SELECT count(*) FROM items').fetchone()[0], 2)

    def test_page_cache_is_bounded_and_session_close_releases_projected_items(self):
        self.seed('a', [{'title': f'Post {i}', 'body': 'BODY', 'url': f'https://example.com/{i}'} for i in range(700)])
        store = self.store()
        rows = store.rows(source_id='a')
        for index in range(0, len(rows), store.page_size):
            rows[index]
            stats = store.cache_stats()
            self.assertLessEqual(stats['entries'], stats['max_entries'])
            self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
        reference = weakref.ref(rows[0]['_body_ref'])
        store.close()
        gc.collect()
        self.assertIsNone(reference())
        self.assertEqual(store.cache_stats()['entries'], 0)
        with self.assertRaisesRegex(RuntimeError, 'closed'):
            rows[0]

    def test_page_refresh_cannot_reuse_a_body_under_updated_metadata(self):
        self.seed('a', [{'title': 'Same', 'url': 'https://example.com/same', 'body': 'FIRST_OWN_BODY'}])
        store = self.store()
        rows = store.rows(source_id='a')
        old = rows[0]
        self.assertEqual(item_body(old), 'FIRST_OWN_BODY')
        self.seed('a', [{'title': 'Same', 'url': 'https://example.com/same', 'body': 'SECOND_OWN_BODY'}])
        new = rows[0]
        self.assertNotEqual(old['_body_ref'].digest, new['_body_ref'].digest)
        self.assertEqual(item_body(new), 'SECOND_OWN_BODY')
        self.assertEqual(item_body(old), 'FIRST_OWN_BODY')

    def test_gallery_choice_survives_flag_changes_and_page_eviction_but_not_changed_body(self):
        self.seed('a', [{'title': f'Post {i}', 'body': f'BODY_{i}',
                        'images': '["https://example.com/one.png", "https://example.com/two.png"]'} for i in range(700)])
        store = self.store()
        rows = store.rows(source_id='a')
        first = rows[0]
        first['_media_index'] = '1'
        dashboard.set_item_flag(self.connection, 'a', first, 'saved', True)
        self.assertEqual(dashboard.media_index(rows[0]), 1)
        for index in range(0, len(rows), store.page_size):
            rows[index]
        self.assertEqual(dashboard.media_index(rows[0]), 1)
        original = dashboard.cached_items(self.connection, 'a')[0]
        original['body'] = 'NEW_BODY'
        self.seed('a', [original])
        self.assertEqual(dashboard.media_index(rows[0]), 0)

    def test_projection_migration_and_older_writer_preserve_original_json_flags_and_order(self):
        self.seed('a', [{'title': 'Before', 'body': 'ORIGINAL_BODY', 'url': 'https://example.com/old'}])
        self.connection.execute('UPDATE items SET queue_version = 0')
        self.connection.commit()
        original = self.connection.execute('SELECT data, read, saved, hidden, position, updated_at FROM items').fetchall()
        store = self.store()
        self.assertEqual(store.rows(source_id='a')[0]['title'], 'Before')
        self.assertEqual(self.connection.execute('SELECT data, read, saved, hidden, position, updated_at FROM items').fetchall(), original)
        with self.connection:
            self.connection.execute('UPDATE items SET data = ?', (json.dumps({'title': 'After', 'body': 'NEW_END'}),))
        dashboard.ensure_item_summaries(self.connection, 'a')
        self.assertEqual(store.rows(source_id='a')[0]['title'], 'After')
        self.assertEqual(item_body(store.rows(source_id='a')[0]), 'NEW_END')

    def test_unicode_exact_author_category_and_literal_title_filters_match_golden(self):
        self.sources[0].update(exclude_title_terms='["STRASSE", "a%b_"]', exclude_categories='["résumé"]')
        self.sources[1]['exclude_authors'] = '["u/STRASSE"]'
        self.seed('a', [{'title': 'Straße', 'body': 'TITLE'}, {'title': 'a%b_', 'body': 'LITERAL'},
                        {'title': 'ab', 'body': 'KEEP'}, {'title': 'Category', 'categories': '["RÉSUMÉ"]', 'body': 'CAT'}])
        self.seed('b', [{'title': 'Author', 'author': '/u/Straße', 'body': 'AUTHOR'},
                        {'title': 'Different author', 'author': '/u/Strasse2', 'body': 'KEEP2'}])
        store = self.store()
        for include in (False, True):
            store.set_include_filtered(include)
            for source in ('a', 'b'):
                self.assertEqual(self.signatures(store.rows(source_id=source)), self.signatures(self.golden(source=source, include=include)))

    def test_inactive_unconfigured_sources_cannot_enter_queues_or_counts(self):
        self.seed('removed', [{'title': 'Removed source', 'body': 'REMOVED'}])
        self.seed('a', [{'title': 'Active', 'body': 'ACTIVE'}])
        store = self.store()
        self.assertEqual([r['title'] for r in store.rows(view='unread')], ['Active'])
        self.assertEqual(store.rows(view='unread').unread_count, 1)
        self.assertEqual(self.connection.execute('SELECT count(*) FROM items').fetchone()[0], 2)

    def test_indexed_representatives_match_golden_for_ties_filtered_competitors_and_partial_flags(self):
        randomizer = random.Random(42)
        dates = ['', 'invalid', '1960-01-01T00:00:00Z', '1970-01-01T00:00:00Z', '2026-10-11T00:00:00Z']
        for source in self.sources:
            items = [{'title': ('Meme ' if index % 9 == 0 else 'Post ') + str(index), 'source': source['title'],
                      'url': f'https://example.com/shared/{index % 20}' if index % 3 else '',
                      'published': randomizer.choice(dates), 'body': f"OWN_{source['id']}_{index}",
                      'image': 'https://example.com/image.png' if index % 11 == 0 else ''} for index in range(90)]
            randomizer.shuffle(items)
            self.seed(source['id'], items)
        with self.connection:
            self.connection.execute('UPDATE items SET read = (position % 4 = 0), saved = (position % 7 = 0), hidden = (position % 13 = 0)')
        store = self.store()
        now = 1791676800
        store.tick(now)
        for include in (False, True):
            store.set_include_filtered(include)
            for view, _ in dashboard.VIRTUAL_VIEWS:
                if view != 'health':
                    self.assertEqual(self.signatures(store.rows(view=view)), self.signatures(self.golden(view=view, include=include, now=now)), view)
            for source in self.sources:
                self.assertEqual(self.signatures(store.rows(source_id=source['id'])), self.signatures(self.golden(source=source['id'], include=include)), source['id'])

    def test_empty_duplicate_and_negative_index_slices_behave_like_lists(self):
        store = self.store()
        rows = store.rows(source_id='a')
        self.assertEqual(len(rows), 0)
        self.assertEqual(rows[:], [])
        with self.assertRaises(IndexError):
            rows[0]
        self.seed('a', [{'title': f'Post {i}', 'body': str(i)} for i in range(4)])
        self.assertEqual([r['title'] for r in rows[::-1]], ['Post 3', 'Post 2', 'Post 1', 'Post 0'])
        self.assertEqual([r['title'] for r in rows[-3:-1]], ['Post 1', 'Post 2'])
        with self.assertRaises(IndexError):
            rows[4]


if __name__ == '__main__':
    unittest.main()
