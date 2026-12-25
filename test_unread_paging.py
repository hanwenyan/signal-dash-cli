"""Indexed Unread pages preserve full-window semantics and bounded reads."""
import contextlib
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import dashboard
import queue_store
import test_read_page_reuse as read_cases
from item_store import BodyStore, item_body

NOW = 1791676800


class UnreadPagingTests(unittest.TestCase):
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
                 '2026-10-12T00:00:00Z')
        for source in self.sources:
            dashboard.cache_items(self.connection, source['id'], [
                {'title': ('Noise ' if number % 17 == 0 else 'Needle ') + str(number),
                 'source': source['title'], 'url': '' if number % 11 == 0 else f'https://fixture.invalid/{number//2}',
                 'published': dates[number % len(dates)], 'body': f'OWN_{source["id"]}_{number}_END',
                 'author': '/u/Noise' if number % 19 == 0 else '',
                 'categories': '["RÉSUMÉ"]' if number % 23 == 0 else '[]'} for number in range(160)], retain_days=30)
        dashboard.cache_items(self.connection, 'removed', [{'title': 'Removed', 'published': dates[-1],
            'url': 'https://fixture.invalid/1', 'body': 'UNCONFIGURED'}])
        with self.connection:
            self.connection.execute('UPDATE items SET read=(position%7=0),saved=(position%13=0),hidden=(position%29=0)')
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.store.tick(NOW)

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
        if reverse:
            found, anchor = [expected[-1]], expected[-1]
        else:
            found, anchor = [], None
        while True:
            keys = self.keys(query, **({'before': anchor} if reverse else {'after': anchor}))
            if not keys:
                return found
            found.extend(keys)
            anchor = keys[-1]

    def test_full_forward_reverse_and_offsets_match_independent_window_for_both_filter_modes(self):
        for include in (False, True):
            self.store.set_include_filtered(include)
            query = self.store.query_plan(view='unread')
            expected = self.oracle(query)
            self.assertEqual(self.walk(query), expected)
            self.assertEqual(self.walk(query, reverse=True), expected[::-1])
            for offset in (0, 16, 33, max(0, len(expected)-7)):
                self.assertEqual(self.keys(query, offset=offset), expected[offset:offset+17])
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        self.assertEqual(self.store.cache_stats()['decoded_rows'], 0)

    def test_equal_positions_null_epoch_negative_and_fractional_dates_keep_tie_breakers(self):
        with self.connection:
            self.connection.execute('UPDATE items SET position=4')
        query = self.store.query_plan(view='unread')
        expected = self.oracle(query)
        self.assertEqual(self.walk(query), expected)
        self.assertEqual(self.walk(query, reverse=True), expected[::-1])
        self.assertTrue(any(key[2] < 0 for key in expected))
        self.assertTrue(any(key[2] == 0 for key in expected))
        self.assertTrue(any(key[2] % 1 for key in expected))

    def test_source_subset_and_reversed_configuration_order_use_their_own_representatives(self):
        for sources in (self.sources[1:], self.sources[::-1], []):
            with contextlib.closing(dashboard.make_queue_store(self.connection, sources, self.bodies)) as store:
                query = store.query_plan(view='unread')
                self.assertEqual(self.walk(query), self.oracle(query))
                self.assertEqual(self.walk(query, reverse=True), self.oracle(query)[::-1])

    def test_cursor_never_promotes_a_duplicate_whose_representative_is_before_the_boundary(self):
        query = self.store.query_plan(view='unread')
        expected = self.oracle(query)
        actual = self.walk(query)
        self.assertEqual(actual, expected)
        self.assertEqual(len({key[1] for key in actual}), len(actual))
        anchor = expected[20]
        self.assertEqual(self.keys(query, after=anchor), expected[21:38])
        self.assertEqual(self.keys(query, before=anchor), expected[3:20][::-1])

    def test_page_keys_read_neither_original_bodies_nor_summaries(self):
        query = self.store.query_plan(view='unread')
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

    def test_only_deduplicated_unread_and_today_pages_use_the_indexed_specialization(self):
        query = self.store.query_plan(view='unread')
        self.assertTrue(query.page_base)
        self.assertIn('eligible AS MATERIALIZED', query.keys_sql())
        self.assertNotIn('predecessors', query.keys_sql((1,2)))
        self.assertNotIn('predecessors', query.ordinal_sql('queue_story = ?'))
        deep,parameters = query.key_page(17,offset=100)
        self.assertIn('eligible AS MATERIALIZED',deep)
        self.assertNotIn('predecessors',deep)
        self.assertIn('INDEXED BY items_source_position',deep)
        self.assertEqual(parameters,query.arguments+(17,100))
        for alternative in [self.store.query_plan(source_id=self.sources[0]['id']),
                            self.store.query_plan(source_id=self.sources[0]['id'], view='unread'),
                            self.store.query_plan(view='unread', raw=True),
                            *(self.store.query_plan(view=view) for view in ('saved','media','mail'))]:
            self.assertFalse(alternative.page_base)
            self.assertEqual(alternative.page_arguments, ())
        today = self.store.query_plan(view='today')
        self.assertIn('INDEXED BY items_today_order', today.page_base)
        self.assertTrue(today.page_arguments)

    def test_reverse_cursor_has_an_indexable_date_range_and_preserves_complete_tie_boundary(self):
        query = self.store.query_plan(view='unread')
        anchor = self.oracle(query)[20]
        for option, operator in (('before','>='),('after','<=')):
            sql, args = query.key_page(17, **{option:anchor})
            self.assertIn(f'COALESCE(e.queue_time,0) {operator} ? AND (', sql)
            self.assertIn('(e.source_rank,e.position,e.ident)',sql)
            self.assertNotIn('OFFSET',sql)
            with contextlib.closing(self.connection.execute('EXPLAIN QUERY PLAN ' + sql,args)) as cursor:
                plan = [row[-1] for row in cursor]
            self.assertTrue(any('items_unread_order' in row and '<expr>' in row for row in plan),plan)
            self.assertTrue(any('items_queue_story' in row and 'queue_story=' in row for row in plan),plan)
            self.assertFalse(any('MATERIALIZE eligible' in row for row in plan))

    def test_first_page_evaluates_only_a_bounded_ordered_prefix_on_distinct_dates(self):
        identity = self.sources[0]['id']
        with self.connection:
            self.connection.execute('DELETE FROM items')
        dashboard.cache_items(self.connection,identity,[{'title':f'Needle {number}',
            'url':f'https://fixture.invalid/unique/{number}', 'body':f'OWN_{number}_END',
            'published':datetime.fromtimestamp(NOW-number,timezone.utc).isoformat()} for number in range(1000)],retain_days=30)
        calls = []
        self.connection.create_function('counted_instr',2,lambda haystack,needle:(calls.append(1) or haystack.find(needle)+1))
        original = queue_store.filter_expression
        def expression(settings):
            sql,args = original(settings)
            return sql.replace('instr(','counted_instr('),args
        with mock.patch.object(queue_store,'filter_expression',side_effect=expression):
            query = self.store.query_plan(view='unread')
            sql,args = query.key_page(64)
            with contextlib.closing(self.connection.execute(sql,args)) as cursor:
                keys = cursor.fetchall()
                self.assertEqual(len(keys),64)
            self.assertGreater(len(calls),0)
            self.assertLess(len(calls),500)
            calls.clear()
            loaded = self.store.load_keys(query,[key[:2] for key in keys])
            self.assertEqual(len(loaded),64)
        self.assertGreater(len(calls),0)
        self.assertLess(len(calls),500)
        self.assertEqual(self.bodies.cache_stats()['misses'],0)

    def test_mixed_story_and_plain_members_use_separate_bounded_lookups(self):
        query = self.store.query_plan(view='unread')
        keys = self.oracle(query)
        story = next(key for key in keys if key[1].startswith('url:'))
        plain = next(key for key in keys if not key[1].startswith('url:'))
        selected = [story[:2],plain[:2]]
        statements = []
        self.connection.set_trace_callback(statements.append)
        try:
            rows = self.store.load_keys(query,selected)
        finally:
            self.connection.set_trace_callback(None)
        self.assertEqual(len(rows),2)
        self.assertEqual(len(statements),2)
        plans = []
        for statement in statements:
            with contextlib.closing(self.connection.execute('EXPLAIN QUERY PLAN '+statement)) as cursor:
                plans.append([row[-1] for row in cursor])
        self.assertTrue(any('items_queue_story' in row and 'queue_story=' in row for row in plans[0]),plans)
        self.assertTrue(any('INTEGER PRIMARY KEY' in row for row in plans[1]),plans)
        self.assertFalse(any('items_unread_order' in row for plan in plans for row in plan),plans)
        for row,key in zip(rows,selected):
            identity = self.connection.execute('SELECT rowid FROM items WHERE source_id=? AND item_id=?',
                (row['_source_id'],row['_item_id'])).fetchone()[0]
            self.assertEqual(identity,key[0])
            self.assertTrue(item_body(row).startswith(f'OWN_{row["_source_id"]}_'))
        for allowed in ([key[0] for key in selected],tuple(key[0] for key in selected)):
            restricted = self.store.load_keys(query,selected,identities=allowed)
            self.assertEqual([row['_item_id'] for row in restricted],[row['_item_id'] for row in rows])

    def test_read_hide_and_saved_exceptions_keep_complete_current_representative_bodies(self):
        rows = self.store.rows(view='unread')
        for flag,value in (('read',True),('read',False),('hidden',True),('hidden',False),('saved',True)):
            selected = rows[0]
            snapshot = self.store.flag_snapshot(selected)
            dashboard.set_item_flag(self.connection,selected['_source_id'],selected,flag,value)
            self.store.flags_changed(snapshot,flag=flag)
            expected = self.oracle(rows.query_plan)
            self.assertEqual(len(rows),len(expected))
            for index in (0,min(64,len(rows)-1),len(rows)-1):
                actual = rows[index]
                key = self.connection.execute('SELECT rowid FROM items WHERE source_id=? AND item_id=?',
                    (actual['_source_id'],actual['_item_id'])).fetchone()[0]
                self.assertEqual(key,expected[index][0])
                self.assertTrue(item_body(actual).startswith(f'OWN_{actual["_source_id"]}_'))
                self.assertTrue(item_body(actual).endswith('_END'))
            self.assertEqual(self.store.counts(),self.store._count_values())

    def test_new_index_reopen_does_not_rewrite_records_flags_or_custom_indexes(self):
        before = self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()
        with self.connection:
            self.connection.execute('DROP INDEX items_unread_order')
            self.connection.execute('CREATE INDEX custom_keep ON items (saved,item_id)')
        with contextlib.closing(dashboard.open_cache(self.path)) as reopened:
            self.assertEqual(reopened.total_changes,0)
            self.assertEqual(reopened.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall(),before)
            self.assertIsNotNone(reopened.execute("SELECT sql FROM sqlite_master WHERE name='custom_keep'").fetchone())
            self.assertIn('COALESCE(queue_time,0)',reopened.execute("SELECT sql FROM sqlite_master WHERE name='items_unread_order'").fetchone()[0])

    def test_unknown_reserved_index_aborts_without_overwriting_it_or_other_schema(self):
        with self.connection:
            self.connection.execute('DROP INDEX items_unread_order')
            self.connection.execute('CREATE INDEX items_unread_order ON items (saved)')
        before = self.connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
        with self.assertRaisesRegex(ValueError,'reserved derived queue index'):
            dashboard.open_cache(self.path)
        self.assertEqual(self.connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall(),before)

    def test_disabled_and_small_page_caches_keep_keys_bodies_and_anchor_budgets_correct(self):
        rows = self.store.rows(view='unread')
        expected = self.oracle(rows.query_plan)
        for max_pages,max_bytes in ((0,4194304),(1,4194304),(8,1)):
            self.store.invalidate()
            self.store.max_pages,self.store.max_bytes = max_pages,max_bytes
            for index in (0,len(rows)-1,min(64,len(rows)-1),0):
                row = rows[index]
                self.assertEqual(self.connection.execute('SELECT rowid FROM items WHERE source_id=? AND item_id=?',
                    (row['_source_id'],row['_item_id'])).fetchone()[0],expected[index][0])
                self.assertTrue(item_body(row).endswith('_END'))
                stats = self.store.cache_stats()
                self.assertLessEqual(stats['entries'],max_pages)
                self.assertLessEqual(stats['estimated_bytes'],max_bytes)
                self.assertLessEqual(stats['anchors'],stats['entries'])


class UnreadInputTests(unittest.TestCase):
    def test_raw_arrow_read_on_leave_keeps_next_body_and_badges_correct(self):
        read_cases.ReadPageInputTests().exercise('keyboard',view='unread')

    def test_raw_sgr_click_read_on_leave_keeps_next_body_and_badges_correct(self):
        read_cases.ReadPageInputTests().exercise('click',view='unread')

    def test_raw_sgr_wheel_does_not_mark_skipped_posts_read(self):
        read_cases.ReadPageInputTests().exercise('wheel',view='unread')


if __name__=='__main__':
    unittest.main()
