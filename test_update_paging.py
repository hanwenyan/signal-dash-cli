"""Update queues reuse ordered keys without widening membership or state."""
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
import sqlite3
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore, item_body
import queue_store


NOW = 1791936000
VIEWS = ('ai-updates', 'finance-updates')


class UpdatePagingTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [
            {'id': "a?'", 'type': 'rss', 'title': 'AI A', 'group': 'AI labs & APIs',
             'exclude_title_terms': '["noise", "a%b_?"]', 'exclude_categories': '["résumé"]'},
            {'id': '日本語', 'type': 'rss', 'title': 'AI B', 'group': 'AI labs & APIs',
             'exclude_authors': '["u/noise"]'},
            {'id': 'business', 'type': 'rss', 'title': 'Business', 'group': 'Business & finance'},
            {'id': 'expert', 'type': 'rss', 'title': 'Workflow', 'group': 'Workflows & ideas'},
        ]
        dates = ('2026-10-14T00:00:00Z', '2026-10-13T23:00:00.25Z', '', 'invalid',
                 '1960-01-01T00:00:00Z', '1970-01-01T00:00:00Z', '2026-10-13',
                 '2026-10-15T00:00:00Z')
        for source in self.sources:
            self.seed(source['id'], [
                {'title': ('Noise ' if number % 17 == 0 else '') +
                          ('Funding announcement ' if number % 3 else 'Skill acquisition research ') + str(number),
                 'source': source['title'], 'url': '' if number % 11 == 0 else f'https://fixture.invalid/{number//2}',
                 'published': dates[number % len(dates)], 'body': f'OWN_{source["id"]}_{number}_END',
                 'author': '/u/Noise' if number % 19 == 0 else '',
                 'categories': '["RÉSUMÉ"]' if number % 23 == 0 else '[]'} for number in range(240)])
        self.seed('removed', [{'title': 'Funding removed', 'published': dates[-1],
                              'url': 'https://fixture.invalid/1', 'body': 'UNCONFIGURED'}])
        with self.connection:
            self.connection.execute('UPDATE items SET read=(position%7=0),saved=(position%13=0),hidden=(position%29=0)').close()
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.store.tick(NOW)

    def seed(self, identity, rows):
        with mock.patch.object(dashboard.time, 'time', lambda: NOW):
            dashboard.cache_items(self.connection, identity, rows, retain_days=60)

    def oracle(self, query):
        with closing(self.connection.execute(query.winners +
                ' SELECT ident,group_key,COALESCE(queue_time,0),source_rank,position '
                'FROM winners ORDER BY ' + query.order, query.arguments)) as cursor:
            return cursor.fetchall()

    def keys(self, query, **options):
        sql, arguments = query.key_page(17, **options)
        with closing(self.connection.execute(sql, arguments)) as cursor:
            return cursor.fetchall()

    def walk(self, query, reverse=False):
        expected = self.oracle(query)
        found, anchor = ([expected[-1]], expected[-1]) if reverse and expected else ([], None)
        while True:
            keys = self.keys(query, **({'before': anchor} if reverse else {'after': anchor}))
            if not keys:
                return found
            found.extend(keys)
            anchor = keys[-1]

    def test_update_candidates_use_ordered_covering_index_and_complete_story_predecessors(self):
        for view in VIEWS:
            query = self.store.query_plan(view=view)
            self.assertTrue(query.page_base, view)
            sql, arguments = query.key_page(64)
            with closing(self.connection.execute('EXPLAIN QUERY PLAN ' + sql, arguments)) as cursor:
                details = [row[-1] for row in cursor]
            for name in ('items_unread_order', 'items_queue_story'):
                self.assertTrue(any('USING COVERING INDEX ' + name in line for line in details), details)
            self.assertFalse(any('MATERIALIZE eligible' in line for line in details), details)

    def test_complete_forward_reverse_offsets_and_scope_order_match_window_oracle(self):
        for configured in (self.sources, self.sources[::-1], self.sources[1:]):
            with closing(dashboard.make_queue_store(self.connection, configured, self.bodies)) as store:
                for include in (False, True):
                    store.set_include_filtered(include)
                    for view in VIEWS:
                        query = store.query_plan(view=view)
                        expected = self.oracle(query)
                        self.assertEqual(self.walk(query), expected)
                        self.assertEqual(self.walk(query, reverse=True), expected[::-1])
                        for offset in (0, 16, 33, max(0, len(expected)-7)):
                            self.assertEqual(self.keys(query, offset=offset), expected[offset:offset+17])
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_only_bounded_update_pages_change_not_counts_full_keys_targets_or_deep_offsets(self):
        for view in VIEWS:
            query = self.store.query_plan(view=view)
            ordinary = replace(query, page_base='', page_arguments=())
            self.assertEqual(query.base, ordinary.base)
            self.assertEqual(query.keys_sql(), ordinary.keys_sql())
            self.assertEqual(query.keys_sql((1, 2)), ordinary.keys_sql((1, 2)))
            self.assertEqual(query.ordinal_sql('queue_story = ?'), ordinary.ordinal_sql('queue_story = ?'))
            self.assertEqual(query.key_page(17, offset=100), ordinary.key_page(17, offset=100))
            self.assertEqual(query.winners, ordinary.winners)
        for view in ('saved', 'media', 'mail', 'topic:ai labs & apis', 'topic:business & finance'):
            self.assertFalse(self.store.query_plan(view=view).page_base, view)
        for view in VIEWS:
            self.assertFalse(self.store.query_plan(source_id=self.sources[0]['id'], view=view).page_base)
        self.assertTrue(self.store.query_plan(view='unread').page_base)
        self.assertTrue(self.store.query_plan(view='today').page_base)

    def test_page_keys_are_body_free_and_never_promote_ineligible_or_earlier_duplicates(self):
        for view in VIEWS:
            query = self.store.query_plan(view=view)
            expected = self.oracle(query)
            self.assertGreater(len(expected), 70)
            anchor = expected[30]
            def authorize(action, table, column, *_):
                if action == sqlite3.SQLITE_READ and table == 'items' and column in {'data', 'summary'}:
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            self.connection.set_authorizer(authorize)
            try:
                self.assertEqual(self.keys(query), expected[:17])
                self.assertEqual(self.keys(query, after=anchor), expected[31:48])
                self.assertEqual(self.keys(query, before=anchor), expected[13:30][::-1])
                actual = self.walk(query)
                self.assertEqual(actual, expected)
                self.assertEqual(len({row[1] for row in actual}), len(actual))
            finally:
                self.connection.set_authorizer(None)
        self.assertEqual(self.store.cache_stats()['decoded_rows'], 0)

    def test_dense_first_page_filters_only_a_prefix_instead_of_complete_scope(self):
        with self.connection:
            self.connection.execute('DELETE FROM items').close()
        identity = self.sources[0]['id']
        self.seed(identity, [{'title': f'Funding announcement {number}',
            'url': f'https://fixture.invalid/unique/{number}', 'body': f'OWN_{number}_END',
            'published': datetime.fromtimestamp(NOW-number, timezone.utc).isoformat()}
            for number in range(2000)])
        self.store.invalidate()
        calls = []
        self.connection.create_function('counted_instr', 2,
            lambda haystack, needle: (calls.append(1) or haystack.find(needle)+1))
        original = queue_store.filter_expression
        def expression(settings):
            sql, args = original(settings)
            return sql.replace('instr(', 'counted_instr('), args
        with mock.patch.object(queue_store, 'filter_expression', side_effect=expression):
            for view in VIEWS:
                calls.clear()
                query = self.store.query_plan(view=view)
                sql, args = query.key_page(64)
                with closing(self.connection.execute(sql, args)) as cursor:
                    keys = cursor.fetchall()
                self.assertEqual(len(keys), 64)
                self.assertGreater(len(calls), 0)
                self.assertLess(len(calls), 500, view)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_flags_refresh_labels_and_full_own_bodies_keep_independent_membership(self):
        for flag, value in (('read', True), ('saved', True), ('hidden', True), ('hidden', False)):
            rows = self.store.rows(view='finance-updates')
            item = rows[0]
            before = self.store.flag_snapshot(item)
            dashboard.set_item_flag(self.connection, 'virtual', item, flag, value)
            self.store.flags_changed(before, flag=flag)
            self.assert_rows()
        identity = self.sources[0]['id']
        prepared = dashboard.prepare_cache_items(identity, [
            {'title': 'Lab raises €2 billion', 'published': '2026-10-15',
             'url': 'https://fixture.invalid/fresh', 'body': 'OWN_FRESH_COMPLETE_END'}])
        before = self.store.source_snapshot(identity, prepared)
        dashboard.cache_items(self.connection, identity, prepared, retain_days=60)
        self.store.source_changed(before)
        self.assert_rows()
        first = self.store.rows(view='finance-updates')[0]
        self.assertEqual(first['_finance_match'], 'funding')
        self.assertEqual(item_body(first), 'OWN_FRESH_COMPLETE_END')

    def assert_rows(self):
        physical = [{**source, '_items': dashboard.cached_items(self.connection, source['id'])}
                    for source in self.sources]
        for source in physical:
            dashboard.apply_source_filters(source)
        for view in VIEWS:
            rows = self.store.rows(view=view)
            expected = dashboard.view_items(view, physical, now=NOW, include_filtered=self.store.include_filtered)
            def signature(row):
                return (row['_source_id'], row['_item_id'], row.get('_finance_match', ''),
                        tuple((member['_source_id'], member['_item_id']) for member in row.get('_group_items', [row])))
            self.assertEqual([signature(row) for row in rows], [signature(row) for row in expected])
            for row in rows[::31]:
                self.assertTrue(item_body(row).startswith('OWN_'))
                self.assertTrue(item_body(row).endswith('_END'))
        self.assertEqual(self.store.counts(), self.store._count_values())

    def test_traversal_keeps_existing_cache_budgets_and_archive_unchanged(self):
        before = self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()
        for include in (False, True):
            self.store.set_include_filtered(include)
            for view in VIEWS:
                rows = self.store.rows(view=view)
                for _ in range(2):
                    for start in range(0, len(rows), queue_store.PAGE_SIZE):
                        rows[start:start+queue_store.PAGE_SIZE]
                        stats = self.store.cache_stats()
                        self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
                        self.assertLessEqual(stats['entries'], stats['max_entries'])
                        self.assertLessEqual(stats['anchors'], stats['entries'])
        self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall(), before)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_empty_ai_only_finance_only_and_unmatched_scopes_keep_complete_results(self):
        for configured in (self.sources[:2], self.sources[2:3]):
            with closing(dashboard.make_queue_store(self.connection, configured, self.bodies)) as store:
                view = 'ai-updates' if configured[0]['group'] == 'AI labs & APIs' else 'finance-updates'
                query = store.query_plan(view=view)
                self.assertEqual(self.walk(query), self.oracle(query))
        with self.connection:
            self.connection.execute('UPDATE items SET hidden=1').close()
        self.store.invalidate()
        for view in VIEWS:
            self.assertEqual(self.keys(self.store.query_plan(view=view)), [])
            self.assertEqual(len(self.store.rows(view=view)), 0)


if __name__ == '__main__':
    unittest.main()
