"""Selection ordinals preserve full-window semantics without ranking history."""
import contextlib
import unittest
from unittest import mock

import dashboard
import queue_store
from item_store import BodyStore, item_body


class QueueSelectionTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [{'id': 'a', 'title': 'A', 'type': 'rss', 'exclude_title_terms': '["noise"]',
                         'exclude_categories': '["résumé"]'},
                        {'id': 'b', 'title': 'B', 'type': 'rss', 'exclude_authors': '["u/noise"]'},
                        {'id': 'mail', 'title': 'Mail', 'type': 'gmail'},
                        {'id': 'local', 'title': 'Local', 'type': 'local'}]
        dates = ('2026-10-11T00:00:00Z', '2026-10-10T23:00:00Z', '', 'invalid',
                 '1960-01-01T00:00:00Z', '1970-01-01T00:00:00Z', '2026-10-10T00:00:01Z')
        for source in self.sources:
            dashboard.cache_items(self.connection, source['id'], [
                {'title': ('Noise ' if index % 11 == 0 else '') + f'Post {source["id"]} {index}',
                 'source': source['title'], 'body': f'<p>OWN_{source["id"]}_{index}_END</p>',
                 'url': '' if index % 7 == 0 else f'https://fixture.invalid/story/{index//2}',
                 'published': dates[index % len(dates)], 'author': '/u/Noise' if index % 13 == 0 else '',
                 'categories': '["RÉSUMÉ"]' if index % 17 == 0 else '[]',
                 'image': 'https://fixture.invalid/pic.png' if index % 5 == 0 else ''}
                for index in range(32)], retain_days=30)
        dashboard.cache_items(self.connection, 'removed', [{'title': 'Removed', 'url': 'https://fixture.invalid/story/1', 'body': 'REMOVED'}])
        with self.connection:
            self.connection.execute('UPDATE items SET read=(position%7=0),saved=(position%19=0),hidden=(position%23=0)')
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.now = 1791676800
        self.store.tick(self.now)

    def oracle(self, rows):
        query = rows.query_plan
        with contextlib.closing(self.connection.execute(query.winners +
                f' SELECT source_id,item_id,queue_story FROM winners ORDER BY {query.order}', query.arguments)) as cursor:
            return cursor.fetchall()

    def expected(self, ordered, previous, raw=False):
        reference = previous.get('_body_ref')
        canonical = reference.story_url if reference else previous.get('_story_url', '')
        identity = previous.get('_source_id'), previous.get('_item_id')
        return next((index for index, row in enumerate(ordered)
                     if (row[2] == canonical if canonical and not raw else row[:2] == identity)), None)

    def test_all_scopes_raw_modes_and_filters_match_independent_window_ordinals(self):
        with contextlib.closing(self.connection.execute('SELECT source_id,item_id,queue_story FROM items')) as cursor:
            previous = [{'_source_id': source, '_item_id': item, '_story_url': story}
                        for source, item, story in cursor]
        previous += [{'_source_id': row['_source_id'], '_item_id': row['_item_id']} for row in previous]
        previous += [{}, {'_story_url': 'https://fixture.invalid/absent'}, {'_source_id': 'a'}]
        for include in (False, True):
            self.store.set_include_filtered(include)
            scopes = [self.store.rows(source_id=source['id'], raw=raw) for raw in (False, True) for source in self.sources]
            scopes += [self.store.rows(view=view, raw=raw) for raw in (False, True)
                       for view in ('unread', 'saved', 'today', 'media', 'mail')]
            for rows in scopes:
                ordered = self.oracle(rows)
                with self.subTest(source=rows.source_id, view=rows.view, raw=rows.raw, include=include), \
                        mock.patch.object(BodyStore, '_load', side_effect=AssertionError('ordinal loaded a body')), \
                        mock.patch.object(self.store, 'decode', side_effect=AssertionError('ordinal decoded metadata')):
                    for old in previous:
                        self.assertEqual(rows.find_index(old), self.expected(ordered, old, rows.raw), old)
        self.assertEqual(self.store.cache_stats()['decoded_rows'], 0)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_single_statement_uses_bounded_target_and_no_full_window_ranking(self):
        rows = self.store.rows(view='unread')
        old = rows[len(rows)//2]
        statements = []
        self.connection.set_trace_callback(statements.append)
        try:
            self.assertEqual(rows.find_index(old), self.expected(self.oracle(rows), old))
        finally:
            self.connection.set_trace_callback(None)
        selected = [sql for sql in statements if 'selected AS MATERIALIZED' in sql]
        self.assertEqual(len(selected), 1)
        self.assertIn('eligible AS NOT MATERIALIZED', selected[0])
        self.assertIn('queue_story = ', selected[0])
        self.assertIn('LIMIT 1)', selected[0])
        self.assertIn('COUNT(DISTINCT e.group_key)', selected[0])
        self.assertNotIn('ROW_NUMBER', selected[0])
        self.assertNotIn('summary', selected[0])
        with contextlib.closing(self.connection.execute('EXPLAIN QUERY PLAN '+selected[0])) as cursor:
            self.assertTrue(any('items_queue_story' in row[-1] for row in cursor))

    def test_equal_positions_use_row_identity_as_the_final_tie_breaker(self):
        with self.connection:
            self.connection.execute('UPDATE items SET position=4 WHERE source_id=? AND position BETWEEN 4 AND 8', ('a',))
        with contextlib.closing(self.connection.execute('SELECT source_id,item_id,queue_story FROM items WHERE source_id=?', ('a',))) as cursor:
            previous = [{'_source_id': source, '_item_id': item, '_story_url': story} for source,item,story in cursor]
        for raw in (False, True):
            for rows in (self.store.rows(source_id='a', raw=raw), self.store.rows(view='unread', raw=raw)):
                ordered = self.oracle(rows)
                for old in previous:
                    self.assertEqual(rows.find_index(old), self.expected(ordered, old, raw))

    def test_missing_target_does_not_scan_filters_and_invalid_identity_avoids_sql(self):
        evaluations = []
        def counted(haystack, needle):
            evaluations.append(1)
            return haystack.find(needle)+1
        self.connection.create_function('counted_instr', 2, counted)
        original = queue_store.filter_expression
        def expression(settings):
            sql, arguments = original(settings)
            return sql.replace('instr(', 'counted_instr('), arguments
        with mock.patch.object(queue_store, 'filter_expression', side_effect=expression):
            rows = self.store.rows(view='unread')
            self.assertIsNone(rows.find_index({'_story_url': 'https://fixture.invalid/absent'}))
            self.assertIsNone(rows.find_index({'_source_id': 'absent', '_item_id': 'absent'}))
        self.assertEqual(evaluations, [])
        statements = []
        self.connection.set_trace_callback(statements.append)
        try:
            self.assertIsNone(rows.find_index({}))
            self.assertIsNone(self.store.rows(source_id='a', raw=True).find_index({'_story_url': 'https://fixture.invalid/story/1'}))
        finally:
            self.connection.set_trace_callback(None)
        self.assertEqual(statements, [])

    def test_saved_exception_hidden_flags_and_today_boundaries_update_restoration(self):
        with contextlib.closing(self.connection.execute('SELECT source_id,item_id,queue_story FROM items WHERE source_id="a" ORDER BY position LIMIT 12')) as cursor:
            old = [{'_source_id': source, '_item_id': item, '_story_url': story} for source,item,story in cursor]
        for step, (flag, value) in enumerate([('saved', 1), ('read', 1), ('hidden', 1), ('saved', 0), ('hidden', 0)]):
            with self.connection:
                self.connection.execute(f'UPDATE items SET {flag}=? WHERE source_id=? AND item_id=?',
                                        (value, old[1]['_source_id'], old[1]['_item_id']))
            self.store.tick(self.now+step*2)
            for view in ('unread', 'saved', 'today', 'media', 'mail'):
                rows = self.store.rows(view=view)
                ordered = self.oracle(rows)
                for previous in old:
                    self.assertEqual(rows.find_index(previous), self.expected(ordered, previous))

    def test_reference_restores_changed_representative_and_complete_current_body(self):
        original = {'title': 'Stable', 'source': 'A', 'url': 'https://fixture.invalid/stable',
                    'published': '2026-10-11T00:00:00Z', 'body': '<p>A_STABLE_END</p>'}
        dashboard.cache_items(self.connection, 'a', [original], retain_days=30)
        rows = self.store.rows(view='unread')
        selected = next(row for row in rows if row['title'] == 'Stable')
        dashboard.cache_items(self.connection, 'b', [{**original, 'title': 'New representative', 'source': 'B',
            'published': '2026-10-11T00:01:00Z', 'body': '<p>B_STABLE_END</p>'}], retain_days=30)
        for index in (0, 64, 0):
            if index < len(rows):
                rows[index]
        with mock.patch.object(BodyStore, '_load', side_effect=AssertionError('restoration loaded a body')):
            restored = rows.find_index(selected)
        self.assertEqual(restored, self.expected(self.oracle(rows), selected))
        self.assertEqual(rows[restored]['title'], 'New representative')
        self.assertEqual(item_body(rows[restored]), '<p>B_STABLE_END</p>')
        without_a = dashboard.make_queue_store(self.connection, self.sources[1:], self.bodies)
        self.addCleanup(without_a.close)
        without_a.tick(self.now)
        other = without_a.rows(view='unread')
        self.assertEqual(item_body(other[other.find_index(selected)]), '<p>B_STABLE_END</p>')

    def test_changed_item_url_keeps_previous_canonical_selection_priority(self):
        original = {'title': 'Stable identity', 'source': 'A', '_kind': 'feed', '_announcement_id': 'stable',
                    'url': 'https://fixture.invalid/old', 'published': '2026-10-11T00:00:00Z', 'body': 'A_OLD'}
        dashboard.cache_items(self.connection, 'a', [original], retain_days=30)
        physical = self.store.rows(source_id='a')
        selected = physical[0]
        dashboard.cache_items(self.connection, 'b', [{**original, 'title': 'Retained old story', 'source': 'B', 'body': 'B_OLD'}], retain_days=30)
        dashboard.cache_items(self.connection, 'a', [{**original, 'url': 'https://fixture.invalid/new', 'body': 'A_NEW'}], retain_days=30)
        rows = self.store.rows(view='unread')
        restored = rows.find_index(selected)
        self.assertEqual(rows[restored]['title'], 'Retained old story')
        self.assertEqual(item_body(rows[restored]), 'B_OLD')
        self.assertIsNone(physical.find_index(selected))
        raw = self.store.rows(source_id='a', raw=True)
        self.assertEqual(raw.find_index(selected), 0)
        self.assertEqual(item_body(raw[0]), 'A_NEW')
