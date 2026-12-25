"""Cover key scans without changing rows, index prefixes or migration safety."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import cache_projection
import dashboard
from item_store import BodyStore
import queue_store


PREFIXES = {'items_queue_story':'queue_story, source_id, position',
            'items_unread_order':'read, COALESCE(queue_time,0) DESC, source_id, position'}
EXTRA = {'items_queue_story':'read, queue_time, item_id, saved, queue_title, queue_author, queue_categories, hidden, queue_version, queue_finance',
         'items_unread_order':'queue_story, queue_time, item_id, saved, queue_title, queue_author, queue_categories, hidden, queue_version, queue_finance'}


class CoveringPlanTests(unittest.TestCase):
    def test_unread_candidates_and_complete_predecessors_use_covering_indexes(self):
        from benchmarks.queue_counts import seed, NOW
        self.addCleanup(dashboard.clear_content_caches)
        with closing(dashboard.open_cache(':memory:')) as connection, closing(BodyStore(connection)) as bodies:
            sources = seed(connection, 4000, 40, True)
            with closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
                store.tick(NOW)
                query = store.query_plan(view='unread')
                sql, arguments = query.key_page(64)
                with closing(connection.execute('EXPLAIN QUERY PLAN '+sql, arguments)) as cursor:
                    details = [row[-1] for row in cursor]
                for name in PREFIXES:
                    self.assertTrue(any('USING COVERING INDEX '+name in line for line in details), details)
                with closing(connection.execute(query.winners+
                        ' SELECT ident,group_key,COALESCE(queue_time,0),source_rank,position FROM winners ORDER BY '+query.order,
                        query.arguments)) as cursor:
                    expected = cursor.fetchall()[:64]
                self.assertEqual(store._page_keys(query,sql,arguments), expected)
                self.assertEqual(bodies.cache_stats()['misses'], 0)
                self.assertEqual(store.cache_stats()['decoded_rows'], 0)


class CoveringMigrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory(prefix='signal-dash-covering-test-'))
        self.path = Path(self.directory)/'owned.sqlite3'
        self.connection = dashboard.open_cache(self.path)
        self.addCleanup(lambda: self.connection.close())
        self.addCleanup(dashboard.clear_content_caches)
        for identity in ('a','日本語\x00'):
            dashboard.cache_items(self.connection,identity,[
                {'title':f'Post {index}', 'url':f'https://fixture.invalid/{index}',
                 'body':f'OWN_{identity}_{index}_END', 'published':'2026-10-11',
                 'author':'/u/Example','categories':'["news"]'} for index in range(12)])
        with self.connection:
            self.connection.execute('UPDATE items SET read=position%2,saved=position%3,hidden=position%5').close()
            self.connection.execute('CREATE INDEX user_owned_index ON items(updated_at)').close()

    def state(self, connection=None):
        connection = connection or self.connection
        names = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {name:sorted(connection.execute('SELECT * FROM "'+name.replace('"','""')+'"').fetchall(),key=repr) for name in names}

    def schema(self, connection=None):
        connection = connection or self.connection
        return connection.execute("SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()

    def legacy(self, version=3):
        with self.connection:
            for name, columns in PREFIXES.items():
                self.connection.execute('DROP INDEX '+name).close()
                self.connection.execute(f'CREATE INDEX {name} ON items ({columns}) WHERE hidden = 0 AND queue_version = {version}').close()

    def initialize(self):
        with self.connection:
            self.connection.execute('BEGIN').close()
            dashboard._initialize_cache(self.connection)

    def assert_covering_definitions(self):
        for name,prefix in PREFIXES.items():
            definition = self.connection.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?",(name,)).fetchone()[0]
            expected = f'CREATE INDEX {name} ON items ({prefix}, {EXTRA[name]}) WHERE hidden = 0 AND queue_version = {queue_store.PROJECTION_VERSION}'
            self.assertEqual(cache_projection.normalized(definition), cache_projection.normalized(expected))

    def test_upgrade_from_current_narrow_indexes_preserves_every_row_and_user_index(self):
        self.legacy()
        before, changes = self.state(),self.connection.total_changes
        self.initialize()
        self.assertEqual(self.state(),before)
        self.assertEqual(self.connection.total_changes,changes)
        self.assert_covering_definitions()
        self.assertIsNotNone(self.connection.execute("SELECT sql FROM sqlite_master WHERE name='user_owned_index'").fetchone())

    def test_known_old_projection_predicates_upgrade_without_touching_originals(self):
        for version in (2,):
            with self.subTest(version=version):
                self.legacy(version)
                before = self.state()
                self.initialize()
                self.assertEqual(self.state(),before)
                self.assert_covering_definitions()

    def test_pre_article_covering_indexes_upgrade_without_touching_originals(self):
        for version in (3,4):
            with self.subTest(version=version):
                with self.connection:
                    for name,prefix in PREFIXES.items():
                        self.connection.execute('DROP INDEX '+name)
                        previous=EXTRA[name].removesuffix(', queue_finance')
                        self.connection.execute(f'CREATE INDEX {name} ON items ({prefix}, {previous}) '
                                                f'WHERE hidden = 0 AND queue_version = {version}')
                before=self.state()
                self.initialize()
                self.assertEqual(self.state(),before)
                self.assert_covering_definitions()

    def test_story_v1_and_unread_v2_are_recognized_as_exact_known_shapes(self):
        self.legacy(2)
        with self.connection:
            self.connection.execute('DROP INDEX items_queue_story').close()
            self.connection.execute('CREATE INDEX items_queue_story ON items (queue_story, source_id, position) '
                                    'WHERE hidden = 0 AND queue_version = 1').close()
        before = self.state()
        self.initialize()
        self.assertEqual(self.state(),before)
        self.assert_covering_definitions()

    def test_upgrade_reads_only_derived_columns_and_never_reprojects_or_updates_items(self):
        self.legacy()
        before = self.state()
        def authorize(action, table, column, *_):
            if table == 'items' and (action == sqlite3.SQLITE_UPDATE or
                    action == sqlite3.SQLITE_READ and column in {'data','summary'}):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            with mock.patch.object(queue_store,'projection',side_effect=AssertionError('reprojected original')):
                self.initialize()
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.state(),before)
        self.assert_covering_definitions()

    def test_warm_initialization_never_rebuilds_covering_indexes_or_rewrites_rows(self):
        self.initialize()
        before,changes = self.state(),self.connection.total_changes
        statements = []
        self.connection.set_trace_callback(statements.append)
        try:
            for _ in range(4):
                self.initialize()
        finally:
            self.connection.set_trace_callback(None)
        self.assertEqual(self.state(),before)
        self.assertEqual(self.connection.total_changes,changes)
        self.assertFalse(any(sql.startswith('DROP INDEX') or any(sql.startswith('CREATE INDEX '+name) for name in PREFIXES)
                             for sql in statements),statements)
        self.assert_covering_definitions()

    def test_unknown_reserved_shape_rolls_back_prior_cover_upgrade_and_keeps_all_user_data(self):
        self.legacy()
        with self.connection:
            self.connection.execute('DROP INDEX items_unread_order').close()
            self.connection.execute('CREATE INDEX items_unread_order ON items(saved)').close()
        before, schema = self.state(),self.schema()
        self.connection.close()
        with self.assertRaisesRegex(ValueError,'unknown definition'):
            dashboard.open_cache(self.path)
        with closing(sqlite3.connect(self.path)) as inspect:
            self.assertEqual(self.state(inspect),before)
            self.assertEqual(self.schema(inspect),schema)

    def test_interrupted_second_upgrade_rolls_back_both_index_definitions(self):
        self.legacy()
        before,schema = self.state(),self.schema()
        ensure = cache_projection.ensure_index
        def interrupt(connection,name,*args,**kwargs):
            if name == 'items_unread_order':
                raise RuntimeError('owned interrupted index upgrade')
            return ensure(connection,name,*args,**kwargs)
        self.connection.close()
        with mock.patch.object(cache_projection,'ensure_index',interrupt), \
                self.assertRaisesRegex(RuntimeError,'owned interrupted index upgrade'):
            dashboard.open_cache(self.path)
        with closing(sqlite3.connect(self.path)) as inspect:
            self.assertEqual(self.state(inspect),before)
            self.assertEqual(self.schema(inspect),schema)

    def test_unrecognized_wide_shape_is_not_accepted_as_a_historical_index(self):
        variants = [('queue_story,source_id,position,queue_digest',3),
                    (PREFIXES['items_queue_story']+', '+EXTRA['items_queue_story'],2)]
        for columns,version in variants:
            with self.subTest(version=version):
                self.legacy()
                with self.connection:
                    self.connection.execute('DROP INDEX items_queue_story').close()
                    self.connection.execute(f'CREATE INDEX items_queue_story ON items({columns}) '
                                            f'WHERE hidden = 0 AND queue_version = {version}').close()
                before, schema = self.state(),self.schema()
                with self.assertRaisesRegex(ValueError,'unknown definition'):
                    self.initialize()
                self.assertEqual(self.state(),before)
                self.assertEqual(self.schema(),schema)


if __name__ == '__main__':
    unittest.main()
