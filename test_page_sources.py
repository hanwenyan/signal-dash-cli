"""Cold keys must use bounded configured-source lookups, not repeated scans."""
import contextlib
from dataclasses import replace
import json
import sqlite3
import unittest

import dashboard
import queue_store
import test_unread_paging as fixtures
from item_store import BodyStore, item_body


class PageSourceWorkTests(unittest.TestCase):
    def test_tied_date_page_uses_indexed_source_work_without_reading_article_json(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection, \
             contextlib.closing(BodyStore(connection)) as bodies:
            sources = [{'id': f'fixture-{number}', 'title': str(number), 'type': 'rss'} for number in range(40)]
            for number, source in enumerate(sources):
                dashboard.cache_items(connection, source['id'], [
                    {'title': f'Post {index}', 'url': f'https://fixture.invalid/story/{index // 3}',
                     'published': '2026-10-11T00:00:00Z', 'body': f'OWN_{index}_COMPLETE_END', '_kind': 'feed'}
                    for index in range(number, 4000, 40)], 30)
            with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
                query = store.query_plan(view='unread')
                with contextlib.closing(connection.execute(query.winners +
                        ' SELECT ident,group_key,COALESCE(queue_time,0),source_rank,position '
                        'FROM winners ORDER BY ' + query.order + ' LIMIT 64', query.arguments)) as cursor:
                    expected = cursor.fetchall()
                sql, arguments = query.key_page(64)
                steps = [0]
                def progress():
                    steps[0] += 1000
                    return 0
                def no_article_json(action, table, field, *_):
                    return (sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items'
                            and field in {'data', 'summary'} else sqlite3.SQLITE_OK)
                connection.set_authorizer(no_article_json)
                connection.set_progress_handler(progress, 1000)
                try:
                    self.assertEqual(store._page_keys(query, sql, arguments), expected)
                finally:
                    connection.set_authorizer(None)
                    connection.set_progress_handler(None, 0)
                self.assertLess(steps[0], 1000000, 'cold key work repeatedly scans configured sources')
                self.assertEqual(store.cache_stats()['decoded_rows'], 0)
                self.assertEqual(bodies.cache_stats()['misses'], 0)


class PageSourceSemanticsTests(unittest.TestCase):
    setUp = fixtures.UnreadPagingTests.setUp
    oracle = fixtures.UnreadPagingTests.oracle
    keys = fixtures.UnreadPagingTests.keys
    walk = fixtures.UnreadPagingTests.walk

    def test_packet_contains_only_source_scalars_and_keeps_ordinary_bindings(self):
        self.sources[0].update(url='https://fixture.invalid/SECRET', client_secret='SECRET', body='SECRET')
        settings = self.store.settings
        expected = [[policy.identity, policy.rank, policy.mail, policy.local, policy.group, policy.imported]
                    for policy in settings]
        _, filters = queue_store.filter_expression(settings)
        for view in ('unread', 'today'):
            query = self.store.query_plan(view=view)
            self.assertEqual(json.loads(query.page_arguments[0]), expected)
            self.assertNotIn('SECRET', query.page_arguments[0])
            cutoff = (self.store.cutoff, self.store.cutoff) if view == 'today' else ()
            self.assertEqual(query.page_arguments[1:], filters + cutoff + filters + cutoff)
            self.assertEqual(query.arguments, tuple(value for row in expected for value in row) + filters + cutoff)
            self.assertIn(' AS (VALUES ', query.base)

    def test_unicode_nul_numeric_and_punctuation_ids_keep_all_keys_and_own_bodies(self):
        identities = ['1', '01', '1.0', '1e0', 'true', 'é', 'e\u0301', '中文', '💫',
                      'slash\\id', 'quote"and\'', 'alpha\0tail', 'alpha\0other', '\n',
                      'with,comma', '$[0]', 'x); DROP TABLE items; --', '']
        sources = []
        for number, identity in enumerate(identities):
            source = {'id': identity, 'title': str(number), 'type': 'gmail' if number == 4 else 'local' if number == 10 else 'rss',
                      'exclude_title_terms': '["noise"]' if number % 4 == 0 else '[]'}
            sources.append(source)
            dashboard.cache_items(self.connection, identity, [
                {'title': ('Noise ' if index % 3 == 0 else '') + f'Post {number}/{index}',
                 'url': f'https://fixture.invalid/shared/{index}' if index % 3 == 0 else f'https://fixture.invalid/{number}/{index}',
                 'published': ('2026-10-11T00:00:00Z', '2026-10-10', '', 'invalid', '1960-01-01', '1970-01-01')[index % 6],
                 'body': f'OWN_{number}_{index}_COMPLETE_END'} for index in range(8)])
        with contextlib.closing(dashboard.make_queue_store(self.connection, sources, self.bodies)) as store:
            store.tick(fixtures.NOW)
            for include in (False, True):
                store.set_include_filtered(include)
                for view in ('unread', 'today'):
                    query = store.query_plan(view=view)
                    expected = self.oracle(query)
                    self.assertEqual(self.walk(query), expected)
                    self.assertEqual(self.walk(query, reverse=True), expected[::-1])
                    for row in store.rows(view=view):
                        with contextlib.closing(self.connection.execute(
                                "SELECT json_extract(data,'$.body') FROM items WHERE source_id=? AND item_id=?",
                                (row['_source_id'], row['_item_id']))) as cursor:
                            self.assertEqual(item_body(row), cursor.fetchone()[0])
            self.assertEqual(store.counts(), store._count_values())

    def test_interleaved_scopes_on_one_connection_never_share_source_lookup_state(self):
        left = [dict(source) for source in self.sources]
        right = [dict(source) for source in self.sources[1:][::-1]]
        with contextlib.closing(dashboard.make_queue_store(self.connection, left, self.bodies)) as first, \
             contextlib.closing(dashboard.make_queue_store(self.connection, right, self.bodies)) as second:
            for store in (first, second, first, second):
                store.tick(fixtures.NOW)
                for include in (True, False):
                    store.set_include_filtered(include)
                    for view in ('unread', 'today'):
                        query = store.query_plan(view=view)
                        self.assertEqual(self.walk(query), self.oracle(query))
            first.close()
            self.assertEqual(self.walk(second.query_plan(view='unread')), self.oracle(second.query_plan(view='unread')))

    def test_nonstandard_scalar_policies_keep_original_values_semantics(self):
        dashboard.cache_items(self.connection, '1', [{'title': 'Numeric-looking ID', 'body': 'OWN_NUMERIC_END',
                                                     'published': '2026-10-11T00:00:00Z'}])
        for changes in ({'identity': b'1'}, {'identity': 1}, {'rank': .5}, {'mail': 1},
                        {'local': 0}, {'group': b'finance'}, {'group': None}):
            settings = (replace(self.store.settings[0], **changes), *self.store.settings[1:])
            for view in ('unread', 'today'):
                query = queue_store.plan(settings, view=view, cutoff=self.store.cutoff)
                self.assertIn(' AS (VALUES ', query.page_base)
                _, filters = queue_store.filter_expression(settings)
                self.assertEqual(query.page_arguments, query.arguments + filters +
                                 ((self.store.cutoff, self.store.cutoff) if view == 'today' else ()))
                self.assertEqual(self.walk(query), self.oracle(query))
        settings = (replace(self.store.settings[0], rank=1 << 64), *self.store.settings[1:])
        query = queue_store.plan(settings, view='unread')
        self.assertIn(' AS (VALUES ', query.page_base)
        sql, arguments = query.key_page(17)
        with self.assertRaises(OverflowError):
            self.connection.execute(sql, arguments)

    def test_signed_int64_rank_extremes_remain_exact_across_cursors(self):
        settings = tuple(replace(policy, rank=rank) for policy, rank in zip(
            self.store.settings, (-(1 << 63), -1, 0, (1 << 63) - 1)))
        for view in ('unread', 'today'):
            query = queue_store.plan(settings, view=view, cutoff=self.store.cutoff)
            expected = self.oracle(query)
            self.assertEqual(self.walk(query), expected)
            self.assertEqual(self.walk(query, reverse=True), expected[::-1])
            for offset in (0, 32, 65):
                self.assertEqual(self.keys(query, offset=offset), expected[offset:offset + 17])

    def test_disabling_automatic_indexes_changes_cost_not_membership(self):
        self.connection.execute('PRAGMA automatic_index=OFF')
        for include in (False, True):
            self.store.set_include_filtered(include)
            for view in ('unread', 'today'):
                query = self.store.query_plan(view=view)
                self.assertEqual(self.walk(query), self.oracle(query))
                self.assertEqual(self.walk(query, reverse=True), self.oracle(query)[::-1])

    def test_empty_subset_and_reordered_source_policies_match_complete_window(self):
        for settings in ((), self.store.settings[1:], self.store.settings[::-1]):
            for include in (False, True):
                for view in ('unread', 'today'):
                    query = queue_store.plan(settings, view=view, cutoff=self.store.cutoff, include_filtered=include)
                    expected = self.oracle(query)
                    self.assertEqual(self.walk(query), expected)
                    self.assertEqual(self.walk(query, reverse=True), expected[::-1])

    def test_lookup_creates_no_durable_schema_or_revision_state(self):
        schema = lambda: (self.connection.execute('SELECT name,sql FROM sqlite_master ORDER BY name').fetchall(),
                          self.connection.execute('SELECT name,sql FROM sqlite_temp_master ORDER BY name').fetchall())
        before, revision = schema(), self.connection.total_changes
        for view in ('unread', 'today'):
            self.assertEqual(self.walk(self.store.query_plan(view=view)), self.oracle(self.store.query_plan(view=view)))
        self.assertEqual(schema(), before)
        self.assertEqual(self.connection.total_changes, revision)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)


if __name__ == '__main__':
    unittest.main()
