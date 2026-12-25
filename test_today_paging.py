"""Today key pages preserve complete date/filter/group and body semantics."""
import contextlib
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore, item_body
import queue_store

NOW = 1791676800


class TodayPagingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'fixture.sqlite3'
        self.connection = dashboard.open_cache(self.path)
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [
            {'id': "a?'", 'title': 'A', 'type': 'rss', 'exclude_title_terms': '["noise", "a%b_?"]',
             'exclude_categories': '["résumé"]'},
            {'id': 'b', 'title': 'B', 'type': 'rss', 'exclude_authors': '["u/noise"]'},
            {'id': 'mail', 'title': 'Mail', 'type': 'gmail'},
            {'id': 'local', 'title': 'Local', 'type': 'local'},
        ]
        dates = ('2026-10-11T00:00:00Z', '2026-10-10T23:00:00.25Z', '', 'invalid',
                 '1960-01-01T00:00:00Z', '1970-01-01T00:00:00Z', '2026-10-10',
                 '2026-10-12T00:00:00Z', '1969-12-31T23:59:30Z', '2026-10-10T00:00:01Z')
        for source in self.sources:
            self.seed(source['id'], [
                {'title': ('Noise ' if number % 17 == 0 else 'Needle ') + str(number),
                 'source': source['title'], 'url': '' if number % 11 == 0 else f'https://fixture.invalid/{number//2}',
                 'published': dates[number % len(dates)], 'body': f'OWN_{source["id"]}_{number}_END',
                 'author': '/u/Noise' if number % 19 == 0 else '',
                 'categories': '["RÉSUMÉ"]' if number % 23 == 0 else '[]'} for number in range(160)])
        self.seed('removed', [{'title': 'Removed', 'published': dates[-1],
            'url': 'https://fixture.invalid/1', 'body': 'UNCONFIGURED'}])
        with self.connection:
            self.connection.execute('UPDATE items SET read=(position%7=0),saved=(position%13=0),hidden=(position%29=0)')
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.store.tick(NOW)

    def seed(self, source, items):
        with mock.patch.object(dashboard.time, 'time', lambda: NOW):
            dashboard.cache_items(self.connection, source, items, retain_days=30)

    def oracle(self, query):
        with contextlib.closing(self.connection.execute(query.winners +
                ' SELECT ident,group_key,COALESCE(queue_time,0),source_rank,position '
                'FROM winners ORDER BY ' + query.order, query.arguments)) as cursor:
            return cursor.fetchall()

    def keys(self, query, **options):
        sql, args = query.key_page(17, **options)
        with contextlib.closing(self.connection.execute(sql, args)) as cursor:
            return cursor.fetchall()

    def walk(self, query, reverse=False):
        expected = self.oracle(query)
        if not expected:
            return []
        found, anchor = ([expected[-1]], expected[-1]) if reverse else ([], None)
        while True:
            keys = self.keys(query, **({'before': anchor} if reverse else {'after': anchor}))
            if not keys:
                return found
            found.extend(keys)
            anchor = keys[-1]

    def test_complete_window_parity_for_filters_dates_and_forward_reverse_offsets(self):
        for include in (False, True):
            self.store.set_include_filtered(include)
            for now in (NOW, NOW + 2, NOW + 86400, 86350):
                self.store.tick(now)
                query = self.store.query_plan(view='today')
                expected = self.oracle(query)
                with self.subTest(include=include, now=now):
                    self.assertEqual(self.walk(query), expected)
                    self.assertEqual(self.walk(query, reverse=True), expected[::-1])
                    for offset in (0, 16, 33, max(0, len(expected)-7)):
                        self.assertEqual(self.keys(query, offset=offset), expected[offset:offset+17])
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        self.assertEqual(self.store.cache_stats()['decoded_rows'], 0)

    def test_subset_reordered_and_empty_configuration_keep_their_own_representatives(self):
        for sources in (self.sources[1:], self.sources[::-1], [], self.sources[-1:]):
            with contextlib.closing(dashboard.make_queue_store(self.connection, sources, self.bodies)) as store:
                store.tick(NOW)
                query = store.query_plan(view='today')
                self.assertEqual(self.walk(query), self.oracle(query))
                self.assertEqual(self.walk(query, reverse=True), self.oracle(query)[::-1])

    def test_ties_null_epoch_negative_and_fractional_dates_use_original_order(self):
        with self.connection:
            self.connection.execute('UPDATE items SET position=4')
        self.store.tick(86350)
        query = self.store.query_plan(view='today')
        expected = self.oracle(query)
        self.assertTrue(any(key[2] < 0 for key in expected))
        self.assertTrue(any(key[2] == 0 for key in expected))
        self.assertTrue(any(key[2] % 1 for key in expected))
        self.assertEqual(self.walk(query), expected)
        self.assertEqual(self.walk(query, reverse=True), expected[::-1])

    def test_cursor_keeps_earlier_representatives_and_indexable_full_tie_boundaries(self):
        query = self.store.query_plan(view='today')
        expected = self.oracle(query)
        anchor = expected[20]
        for option, operator, selected in (('after','<=',expected[21:38]), ('before','>=',expected[3:20][::-1])):
            sql, args = query.key_page(17, **{option:anchor})
            self.assertIn(f'COALESCE(e.queue_time,0) {operator} ? AND (', sql)
            self.assertIn('(e.source_rank,e.position,e.ident)', sql)
            self.assertNotIn('OFFSET', sql)
            with contextlib.closing(self.connection.execute('EXPLAIN QUERY PLAN '+sql,args)) as cursor:
                details = [row[-1] for row in cursor]
            self.assertTrue(any('items_today_order' in row and '<expr>' in row for row in details), details)
            self.assertTrue(any('items_queue_story' in row and 'queue_story=' in row for row in details), details)
            self.assertFalse(any('MATERIALIZE eligible' in row for row in details))
            self.assertEqual(self.keys(query, **{option:anchor}), selected)

    def test_page_keys_never_read_original_bodies_or_summaries(self):
        query = self.store.query_plan(view='today')
        expected = self.oracle(query)
        def deny_body(action, table, field, *_):
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items' and field in {'data','summary'} else sqlite3.SQLITE_OK
        self.connection.set_authorizer(deny_body)
        try:
            self.assertEqual(self.keys(query), expected[:17])
            self.assertEqual(self.keys(query, after=expected[16]), expected[17:34])
            self.assertEqual(self.keys(query, before=expected[16]), expected[:16][::-1])
        finally:
            self.connection.set_authorizer(None)

    def test_first_page_evaluates_a_bounded_prefix_instead_of_all_recent_rows(self):
        identity = self.sources[0]['id']
        with self.connection:
            self.connection.execute('DELETE FROM items')
        self.seed(identity, [{'title':f'Needle {number}', 'url':f'https://fixture.invalid/unique/{number}',
            'body':f'OWN_{number}_END', 'published':datetime.fromtimestamp(NOW-number,timezone.utc).isoformat()}
            for number in range(1000)])
        calls = []
        self.connection.create_function('counted_instr',2,lambda haystack,needle:(calls.append(1) or haystack.find(needle)+1))
        original = queue_store.filter_expression
        def expression(settings):
            sql,args = original(settings)
            return sql.replace('instr(','counted_instr('),args
        with mock.patch.object(queue_store,'filter_expression',side_effect=expression):
            query = self.store.query_plan(view='today')
            sql,args = query.key_page(64)
            with contextlib.closing(self.connection.execute(sql,args)) as cursor:
                keys = cursor.fetchall()
            self.assertEqual(len(keys),64)
            self.assertGreater(len(calls),0)
            self.assertLess(len(calls),500)
            calls.clear()
            rows = self.store.load_keys(query,[key[:2] for key in keys])
            self.assertEqual(len(rows),64)
        self.assertLess(len(calls),500)
        self.assertEqual(self.bodies.cache_stats()['misses'],0)

    def test_only_combined_today_pages_change_not_full_keys_targets_or_raw_rows(self):
        query = self.store.query_plan(view='today')
        self.assertTrue(query.page_base)
        self.assertIn('eligible AS MATERIALIZED',query.keys_sql())
        self.assertNotIn('predecessors',query.keys_sql((1,2)))
        self.assertNotIn('predecessors',query.ordinal_sql('queue_story = ?'))
        deep,args = query.key_page(17,offset=100)
        self.assertIn('eligible AS MATERIALIZED',deep)
        self.assertNotIn('predecessors',deep)
        self.assertEqual(args,query.arguments+(17,100))
        for alternative in [self.store.query_plan(source_id=self.sources[0]['id'],view='today'),
                            self.store.query_plan(view='today',raw=True),
                            *(self.store.query_plan(view=view) for view in ('saved','media','mail'))]:
            self.assertFalse(alternative.page_base)

    def test_flag_clock_and_import_changes_keep_current_representatives_and_own_bodies(self):
        rows = self.store.rows(view='today')
        for flag,value in (('read',True),('saved',True),('hidden',True),('hidden',False)):
            selected = rows[0]
            snapshot = self.store.flag_snapshot(selected)
            dashboard.set_item_flag(self.connection,selected['_source_id'],selected,flag,value)
            self.store.flags_changed(snapshot,flag=flag)
            self.assert_row_parity(rows)
        self.store.tick(NOW+86400)
        self.assert_row_parity(rows)
        self.seed(self.sources[0]['id'],[{'title':'Fresh own','published':'2026-10-13',
            'body':'OWN_FRESH_COMPLETE_END','url':'https://fixture.invalid/fresh'}])
        self.assert_row_parity(rows)

    def assert_row_parity(self, rows):
        expected = self.oracle(rows.query_plan)
        self.assertEqual(len(rows),len(expected))
        for index in (0,min(64,len(rows)-1),len(rows)-1):
            if index < 0:
                continue
            row = rows[index]
            ident = self.connection.execute('SELECT rowid FROM items WHERE source_id=? AND item_id=?',
                (row['_source_id'],row['_item_id'])).fetchone()[0]
            self.assertEqual(ident,expected[index][0])
            self.assertTrue(item_body(row).startswith('OWN_'))
            self.assertTrue(item_body(row).endswith('_END'))
        self.assertEqual(self.store.counts(),self.store._count_values())

    def test_index_reopen_preserves_data_flags_health_and_custom_indexes(self):
        before = self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()
        health = self.connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall()
        with self.connection:
            self.connection.execute('DROP INDEX IF EXISTS items_today_order')
            self.connection.execute('CREATE INDEX custom_keep ON items (saved,item_id)')
        with contextlib.closing(dashboard.open_cache(self.path)) as reopened:
            self.assertEqual(reopened.total_changes,0)
            self.assertEqual(reopened.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall(),before)
            self.assertEqual(reopened.execute('SELECT * FROM source_state ORDER BY source_id').fetchall(),health)
            self.assertIsNotNone(reopened.execute("SELECT sql FROM sqlite_master WHERE name='custom_keep'").fetchone())
            self.assertIn('COALESCE(queue_time,0)',reopened.execute("SELECT sql FROM sqlite_master WHERE name='items_today_order'").fetchone()[0])

    def test_reserved_unknown_index_is_not_overwritten_and_schema_rolls_back(self):
        with self.connection:
            self.connection.execute('DROP INDEX IF EXISTS items_today_order')
            self.connection.execute('CREATE INDEX items_today_order ON items (saved)')
        before = self.connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
        with self.assertRaisesRegex(ValueError,'reserved derived queue index'):
            dashboard.open_cache(self.path)
        self.assertEqual(self.connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall(),before)


if __name__ == '__main__':
    unittest.main()
