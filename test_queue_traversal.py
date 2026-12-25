"""Cursor traversal must preserve complete queue/search semantics and bounds."""
import contextlib
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard
import queue_search
import queue_store
from item_store import BodyStore, item_body


class QueueTraversalTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.connection = dashboard.open_cache(Path(self.directory.name)/'fixture.sqlite3')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [{'id': 'a', 'title': 'A', 'type': 'rss', 'exclude_title_terms': '["noise"]'},
                        {'id': 'b', 'title': 'B', 'type': 'rss', 'exclude_authors': '["u/noise"]'},
                        {'id': 'mail', 'title': 'Mail', 'type': 'gmail'},
                        {'id': 'local', 'title': 'Local', 'type': 'local'}]
        dates = ('2026-10-11T00:00:00Z', '2026-10-10T23:00:00Z', '', 'invalid',
                 '1960-01-01T00:00:00Z', '1970-01-01T00:00:00Z', '2026-10-10T00:00:01Z')
        for source in self.sources:
            total = 370 if source['id'] == 'a' else 260 if source['id'] == 'b' else 20
            dashboard.cache_items(self.connection, source['id'], [
                {'title': ('Noise ' if index % 17 == 0 else '') + f'Needle {source["id"]} {index}',
                 'source': source['title'], 'body': f'<p>OWN_{source["id"]}_{index}_END</p>',
                 'url': '' if index % 11 == 0 else f'https://fixture.invalid/story/{index}',
                 'published': dates[index % len(dates)],
                 'author': '/u/Noise' if index % 19 == 0 else '',
                 'image': 'https://fixture.invalid/pic.png' if index % 5 == 0 else ''}
                for index in range(total)], retain_days=30)
        with self.connection:
            self.connection.execute('UPDATE items SET read=(position%7=0),saved=(position%19=0),hidden=(position%23=0)')
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.now = 1791676800
        self.store.tick(self.now)

    def keys(self, query):
        with contextlib.closing(self.connection.execute(query.keys_sql(), query.arguments)) as cursor:
            return cursor.fetchall()

    def walk(self, query, reverse=False, batch=31):
        anchor, found = None, []
        while True:
            sql, parameters = query.key_page(batch, **({'before': anchor} if reverse and anchor is not None else
                                                      {'after': anchor}))
            if reverse and anchor is None:
                # Seed the reverse walk just beyond the final key, then use
                # before-cursors for every earlier batch.
                sql, parameters = query.key_page(1, offset=len(self.keys(query))-1)
            with contextlib.closing(self.connection.execute(sql, parameters)) as cursor:
                keys = cursor.fetchall()
            if not keys:
                return found
            found.extend(key[:2] for key in keys)
            anchor = keys[-1]

    def test_forward_and_reverse_keys_match_full_order_across_views_and_filters(self):
        for include in (False, True):
            self.store.set_include_filtered(include)
            queries = [self.store.query_plan(source_id='a'), self.store.query_plan(view='unread'),
                       *(self.store.query_plan(view=view) for view in ('saved', 'media', 'mail', 'today'))]
            for query in queries:
                with self.subTest(include=include, order=query.order, arguments=query.arguments[-2:]):
                    expected = self.keys(query)
                    self.assertEqual(self.walk(query), expected)
                    self.assertEqual(self.walk(query, reverse=True), expected[::-1])
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        self.assertEqual(self.store.cache_stats()['decoded_rows'], 0)

    def test_compact_combined_selectors_match_independent_full_window_order(self):
        # The oracle ranks the complete eligible scope, independently of the
        # predecessor selector and its materialization strategy.
        for include in (False, True):
            self.store.set_include_filtered(include)
            queries = [self.store.query_plan(source_id='a'), self.store.query_plan(source_id='a', raw=True),
                       *(self.store.query_plan(view=view, raw=raw) for raw in (False, True)
                         for view in ('unread', 'saved', 'media', 'mail', 'today'))]
            for query in queries:
                with self.subTest(include=include, order=query.order, raw=query.raw, arguments=query.arguments[-2:]):
                    with contextlib.closing(self.connection.execute(query.winners +
                            f' SELECT ident, group_key FROM winners ORDER BY {query.order}', query.arguments)) as cursor:
                        expected = cursor.fetchall()
                    self.assertEqual(self.keys(query), expected)
                    self.assertEqual(self.walk(query, batch=37), expected)
                    if expected:
                        identities = tuple(identity for identity, _ in expected[::19])
                        with contextlib.closing(self.connection.execute(query.keys_sql(identities),
                                query.arguments + identities)) as cursor:
                            self.assertEqual(cursor.fetchall(), expected[::19])
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        self.assertEqual(self.store.cache_stats()['decoded_rows'], 0)

    def test_combined_selectors_share_compact_keys_except_indexed_unread_and_today_pages(self):
        for query in [self.store.query_plan(source_id='a'), self.store.query_plan(source_id='a', raw=True),
                      self.store.query_plan(view='unread', raw=True)]:
            self.assertIn('eligible AS NOT MATERIALIZED (', query.keys_sql())
            self.assertNotIn('eligible AS MATERIALIZED (', query.keys_sql())
        for view in ('unread', 'saved', 'media', 'mail', 'today'):
            query = self.store.query_plan(view=view)
            sql, parameters = query.key_page(64)
            if view in {'unread', 'today'}:
                self.assertIn('predecessors AS NOT MATERIALIZED', sql)
                self.assertIn('INDEXED BY items_queue_story', sql)
                self.assertNotIn('eligible AS MATERIALIZED', sql)
                self.assertIn('eligible AS MATERIALIZED', query.keys_sql())
            else:
                projection = sql.split('eligible AS MATERIALIZED (SELECT ', 1)[1].split(' FROM candidates', 1)[0]
                self.assertEqual(projection, 'ident, group_key, queue_story, queue_time, source_rank, position')
            self.assertEqual(parameters[-1], 64)
            # Completed search pages target a bounded set of known row IDs.
            # They must not materialize the full combined archive again.
            self.assertIn('eligible AS NOT MATERIALIZED (', query.keys_sql((1, 2)))

    def test_adjacent_pages_seek_forward_and_back_without_offsets_or_wrong_bodies(self):
        self.store.max_pages = 1
        rows = self.store.rows(source_id='a')
        rows[0]
        statements = []
        self.connection.set_trace_callback(statements.append)
        try:
            second = rows[64]
            self.assertEqual(item_body(second), f'<p>OWN_a_{second["title"].split()[-1]}_END</p>')
            first = rows[0]
            self.assertEqual(item_body(first), f'<p>OWN_a_{first["title"].split()[-1]}_END</p>')
        finally:
            self.connection.set_trace_callback(None)
        selected = [sql for sql in statements if 'SELECT e.ident, e.group_key,' in sql]
        self.assertEqual(len(selected), 2)
        self.assertTrue(all('OFFSET' not in sql for sql in selected))
        self.assertIn('(e.position,e.ident) >', selected[0])
        self.assertIn('(e.position,e.ident) <', selected[1])
        self.assertIn('e.position DESC', selected[1])
        self.assertEqual(self.store.cache_stats()['anchors'], 1)

    def test_arbitrary_jumps_and_cache_eviction_keep_complete_results_and_bounded_anchors(self):
        self.store.max_pages = 2
        rows = self.store.rows(view='unread')
        expected = self.keys(rows.query_plan)
        for index in (0, len(rows)-1, 64, 192, 128, 0):
            row = rows[index]
            with contextlib.closing(self.connection.execute('SELECT rowid FROM items WHERE source_id=? AND item_id=?',
                                                           (row['_source_id'], row['_item_id']))) as cursor:
                self.assertEqual(cursor.fetchone()[0], expected[index][0])
            stats = self.store.cache_stats()
            self.assertLessEqual(stats['anchors'], stats['entries'])
            self.assertLessEqual(stats['entries'], 2)
            self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
        self.store.invalidate()
        self.store.max_bytes = 1
        first = rows[0]
        self.assertIn('OWN_', item_body(first))
        self.assertEqual(self.store.cache_stats()['anchors'], 0)
        self.assertEqual(self.store.cache_stats()['entries'], 0)
        self.store.close()
        self.assertEqual(self.store.cache_stats()['anchors'], 0)

    def test_cursor_does_not_promote_a_duplicate_whose_representative_is_before_it(self):
        query = self.store.query_plan(view='unread')
        expected = self.keys(query)
        actual = self.walk(query, batch=7)
        self.assertEqual(actual, expected)
        groups = [key for _, key in actual]
        self.assertEqual(len(groups), len(set(groups)))
        self.assertEqual(self.walk(query, reverse=True, batch=7), expected[::-1])

    def test_flags_filters_and_today_boundaries_invalidate_only_valid_anchor_scopes(self):
        unread = self.store.rows(view='unread')
        selected = unread[0]
        snapshot = self.store.flag_snapshot(selected)
        dashboard.set_item_flag(self.connection, selected['_source_id'], selected, 'read', True)
        self.store.flags_changed(snapshot)
        self.assertEqual(self.store.cache_stats()['anchors'], 0)
        unread[0]
        self.store.set_include_filtered(True)
        self.assertEqual(self.store.cache_stats()['anchors'], 0)
        unread[0]
        today = self.store.rows(view='today')
        today[0]
        self.store.tick(self.now+2)
        self.assertTrue(self.store._page_edges)
        self.assertFalse(any(stamp[0][2] == 'today' for stamp in self.store._page_edges))
        self.assertTrue(any(stamp[0][2] == 'unread' for stamp in self.store._page_edges))

    def test_raw_tied_positions_and_null_zero_negative_dates_keep_deterministic_order(self):
        with self.connection:
            self.connection.execute("UPDATE items SET position=7 WHERE source_id='a'")
        query = self.store.query_plan(source_id='a', raw=True)
        self.assertEqual(self.walk(query, batch=13), self.keys(query))
        self.assertEqual(self.walk(query, reverse=True, batch=13), self.keys(query)[::-1])

    def test_search_batches_use_bound_cursors_and_never_load_metadata_matches_bodies(self):
        connect = queue_search.sqlite3.connect
        for rows in (self.store.rows(source_id='a'), self.store.rows(view='unread')):
            statements = []
            def inspect(*args, **kwargs):
                connection = connect(*args, **kwargs)
                connection.set_trace_callback(statements.append)
                return connection
            job = queue_search.SearchJob(self.bodies.readonly_uri, self.store.settings, rows.query_plan, ('needle',), len(rows))
            with mock.patch.object(queue_search.sqlite3, 'connect', side_effect=inspect), \
                    mock.patch.object(BodyStore, '_load', side_effect=AssertionError('metadata search read a body')):
                outcome = queue_search.scan(job, dashboard.search_body_text, dashboard.deduplicate_items, queue_search.MatchCache())
            self.assertEqual(list(outcome.identities), [identity for identity, _ in self.keys(rows.query_plan)])
            selectors = [sql for sql in statements if 'SELECT e.ident, e.group_key,' in sql]
            self.assertGreaterEqual(len(selectors), 3)
            self.assertTrue(all('OFFSET' not in sql for sql in selectors))
            self.assertEqual(job.processed, len(rows))

    def test_source_search_preserves_secondary_matching_versions_beyond_a_batch_boundary(self):
        shared = 'https://fixture.invalid/secondary-versions'
        dashboard.cache_items(self.connection, 'a', [
            {'title': 'Unrelated primary', 'url': shared, 'body': 'PRIMARY_ONLY'},
            *({'title': f'Filler {index}', 'body': 'OTHER_CONTEXT'} for index in range(300)),
            {'title': 'Matching secondary', 'url': shared+'?utm_source=fixture', 'body': 'secondary_tail SECOND_OWN_END'},
            {'title': 'Matching tertiary', 'url': shared+'?utm_source=third', 'body': 'secondary_tail THIRD_OWN_END'},
        ], retain_days=30)
        rows = self.store.rows(source_id='a')
        job = queue_search.SearchJob(self.bodies.readonly_uri, self.store.settings, rows.query_plan, ('secondary_tail',), len(rows))
        outcome = queue_search.scan(job, dashboard.search_body_text, dashboard.deduplicate_items, queue_search.MatchCache())
        found = queue_search.MatchedRows(rows, outcome.identities, outcome.groups)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['title'], 'Matching secondary')
        self.assertEqual(found[0]['_dedupe_count'], '2')
        self.assertEqual(item_body(found[0]), 'secondary_tail SECOND_OWN_END')

    def test_empty_queries_and_invalid_cursor_requests_are_safe(self):
        query = queue_store.plan(())
        sql, parameters = query.key_page(7)
        with contextlib.closing(self.connection.execute(sql, parameters)) as cursor:
            self.assertEqual(cursor.fetchall(), [])
        anchor = (1, 'url:example', 0, 0, 0)
        for values in ({'limit': 0}, {'limit': 1, 'offset': -1},
                       {'limit': 1, 'after': anchor, 'before': anchor},
                       {'limit': 1, 'after': anchor, 'offset': 2}, {'limit': 1, 'after': ()}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                query.key_page(**values)
        sql, parameters = query.key_page(3, after=anchor)
        self.assertNotIn('url:example', sql)
        self.assertIn(1, parameters)


if __name__ == '__main__':
    unittest.main()
