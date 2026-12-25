"""Bounded key transport must preserve native ordering, precision and cleanup."""
from contextlib import closing
import json
import math
import random
import sqlite3
import struct
import sys
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore, item_body
import queue_store


class Cursor:
    def __init__(self, value):
        self.value, self.fetches, self.closed = value, [], False

    def fetchone(self):
        self.fetches.append('one')
        if isinstance(self.value, Exception):
            raise self.value
        return (self.value,)

    def fetchall(self):
        self.fetches.append('all')
        if isinstance(self.value, Exception):
            raise self.value
        return self.value

    def close(self):
        self.closed = True


class Connection:
    def __init__(self, *cursors):
        self.cursors = iter(cursors)
        self.calls = []

    def execute(self, sql, arguments):
        self.calls.append((sql, arguments))
        return next(self.cursors)


class PageKeyTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.sources = [{'id': 'a', 'type': 'rss', 'title': 'A'},
                        {'id': 'b', 'type': 'rss', 'title': 'B', 'exclude_title_terms': '["noise"]'}]
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.addCleanup(dashboard.clear_content_caches)

    def query(self, source=False):
        return self.store.query_plan(source_id='a') if source else self.store.query_plan(view='unread')

    def native(self, sql, arguments=()):
        with closing(self.connection.execute(sql, arguments)) as cursor:
            return cursor.fetchall()

    def test_one_result_sorts_full_anchors_without_trusting_aggregate_order(self):
        rows = [(2**53+1, 'url:日本語\x00"?', 1792075200.000001, 2, 1),
                (9, 'plain', 1792075200.000002, 1, 2),
                (7, 'other', 1792075200.000002, 1, 1),
                (8, 'last', 1792075200.000002, 1, 1)]
        payload = json.dumps([[identity, key, repr(stamp), rank, position]
                              for identity, key, stamp, rank, position in rows])
        for source in (False, True):
            query = self.query(source)
            order = (lambda row: (row[4], row[0])) if source else (lambda row: (-row[2], row[3], row[4], row[0]))
            for reverse in (False, True):
                with self.subTest(source=source, reverse=reverse):
                    cursor = Cursor(payload)
                    connection = Connection(cursor)
                    with mock.patch.object(sqlite3, 'sqlite_version_info', (3, 53, 0)), \
                            mock.patch.object(self.store, 'connection', connection):
                        found = self.store._page_keys(query, 'SELECT owned_keys', (17,), reverse=reverse)
                    self.assertEqual(found, sorted(rows, key=order, reverse=reverse))
                    self.assertEqual(len(connection.calls), 1)
                    self.assertEqual(connection.calls[0][1], (17,))
                    self.assertEqual(cursor.fetches, ['one'])
                    self.assertTrue(cursor.closed)

    def test_oversize_sentinel_uses_complete_original_query_and_closes_both_cursors(self):
        rows = [(5, 'url:'+'x'*100000, 1.0000000000000002, 0, 4)]
        first, fallback = Cursor(None), Cursor(rows)
        connection = Connection(first, fallback)
        query = self.query()
        with mock.patch.object(sqlite3, 'sqlite_version_info', (3, 53, 0)), \
                mock.patch.object(self.store, 'connection', connection):
            self.assertEqual(self.store._page_keys(query, 'SELECT original', (1, 2)), rows)
        self.assertEqual(connection.calls[1], ('SELECT original', (1, 2)))
        self.assertEqual(first.fetches, ['one'])
        self.assertEqual(fallback.fetches, ['all'])
        self.assertTrue(first.closed and fallback.closed)

    def test_fetch_decode_and_fallback_errors_propagate_after_cursor_cleanup(self):
        query = self.query()
        for value, expected in ((sqlite3.OperationalError('owned failure'), sqlite3.OperationalError),
                                ('{invalid', json.JSONDecodeError), ('null', TypeError),
                                ('[[1,"url", "not a timestamp",0,0]]', ValueError)):
            with self.subTest(value=value):
                cursor = Cursor(value)
                connection = Connection(cursor)
                with mock.patch.object(sqlite3, 'sqlite_version_info', (3, 53, 0)), \
                        mock.patch.object(self.store, 'connection', connection), self.assertRaises(expected):
                    self.store._page_keys(query, 'SELECT original', ())
                self.assertTrue(cursor.closed)
                self.assertEqual(len(connection.calls), 1)
        first, fallback = Cursor(None), Cursor(sqlite3.OperationalError('owned fallback failure'))
        with mock.patch.object(sqlite3, 'sqlite_version_info', (3, 53, 0)), \
                mock.patch.object(self.store, 'connection', Connection(first, fallback)), self.assertRaises(sqlite3.OperationalError):
            self.store._page_keys(query, 'SELECT original', ())
        self.assertTrue(first.closed and fallback.closed)
        self.assertEqual(self.store.cache_stats()['entries'], 0)

    def test_native_packet_roundtrips_close_dates_ieee_values_and_integer_anchors(self):
        self.connection.execute('CREATE TEMP TABLE fixture(ident INTEGER,story TEXT,stamp,rank INTEGER,position INTEGER)').close()
        rng = random.Random(15)
        values = [None, 0, -1, 2**53+1, 1.0000000000000002, 1792075200.000001, 1792075200.000002,
                  5e-324, sys.float_info.max, -sys.float_info.max, float('inf'), float('-inf')]
        values += [struct.unpack('d', rng.randbytes(8))[0] for _ in range(512)]
        values = [value for value in values if not isinstance(value, float) or not math.isnan(value)]
        rows = [(2**53+index, 'url:日本語\x00"?'+str(index), stamp, index%3, 2**53+index)
                for index, stamp in enumerate(values)]
        self.connection.executemany('INSERT INTO fixture VALUES(?,?,?,?,?)', rows).close()
        for source in (False, True):
            query = self.query(source)
            order = 'position,ident' if source else 'COALESCE(stamp,0) DESC,rank,position,ident'
            for start in range(0, len(rows), queue_store.PAGE_SIZE):
                sql = ('SELECT ident,story,COALESCE(stamp,0),rank,position FROM fixture ORDER BY '+order+' LIMIT ? OFFSET ?')
                expected = self.native(sql, (queue_store.PAGE_SIZE, start))
                found = self.store._page_keys(query, sql, (queue_store.PAGE_SIZE, start))
                self.assertEqual(found, expected)
                for actual, native in zip(found, expected):
                    self.assertIs(type(actual[2]), type(native[2]))

    def test_native_byte_and_row_guards_fall_back_without_truncating_nul_or_unicode_keys(self):
        self.connection.execute('CREATE TEMP TABLE fixture(ident INTEGER,story TEXT,stamp,rank INTEGER,position INTEGER)').close()
        query = self.query()
        for name, keys in (('long-ascii', ['x'*70000]), ('nul', ['\x00'*12000]),
                           ('unicode', ['日本語'*4000]), ('escaped', ['"\\'*6000]),
                           ('too-many', [str(index) for index in range(queue_store.PAGE_SIZE+1)])):
            with self.subTest(name=name):
                self.connection.execute('DELETE FROM fixture').close()
                self.connection.executemany('INSERT INTO fixture VALUES(?,?,0,0,?)',
                    [(index, key, index) for index, key in enumerate(keys)]).close()
                sql = 'SELECT ident,story,stamp,rank,position FROM fixture ORDER BY ident'
                class Spy:
                    def __init__(inner):
                        inner.calls, inner.cursors = [], []
                    def execute(inner, statement, arguments):
                        inner.calls.append((statement, arguments))
                        cursor = self.connection.execute(statement, arguments)
                        inner.cursors.append(cursor)
                        return cursor
                spy = Spy()
                # Exercise packet guards separately from version selection;
                # these fixtures use integer anchors, not old REAL formatting.
                with mock.patch.object(sqlite3, 'sqlite_version_info', (3, 53, 0)), \
                        mock.patch.object(self.store, 'connection', spy):
                    found = self.store._page_keys(query, sql, ())
                self.assertEqual(found, self.native(sql))
                self.assertEqual(len(spy.calls), 2)
                self.assertEqual(spy.calls[1], (sql, ()))
                with closing(self.connection.execute(*spy.calls[0])) as cursor:
                    self.assertEqual(cursor.fetchone(), (None,))
                for cursor in spy.cursors:
                    with self.assertRaises(sqlite3.ProgrammingError):
                        cursor.fetchone()

    def test_native_packet_has_one_bounded_result_and_reads_no_bodies_or_summaries(self):
        dashboard.cache_items(self.connection, 'a', [{'title': 'Post '+str(index), 'body': 'OWN_BODY_'+str(index),
            'url': 'https://fixture.invalid/'+str(index)} for index in range(140)])
        query = self.query()
        sql, arguments = query.key_page(queue_store.PAGE_SIZE)
        expected = self.native(sql, arguments)
        calls = []
        class Spy:
            def execute(inner, statement, parameters):
                calls.append((statement, parameters))
                return self.connection.execute(statement, parameters)
        def authorize(action, table, field, *_):
            if action == sqlite3.SQLITE_READ and table == 'items' and field in {'data', 'summary'}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            with mock.patch.object(sqlite3, 'sqlite_version_info', (3, 53, 0)), \
                    mock.patch.object(self.store, 'connection', Spy()):
                self.assertEqual(self.store._page_keys(query, sql, arguments), expected)
            self.assertEqual(len(calls), 1)
            result = self.native(*calls[0])
            self.assertEqual(len(result), 1)
            self.assertEqual(len(result[0]), 1)
            self.assertLessEqual(len(result[0][0].encode()), queue_store.KEY_PACKET_BYTES)
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_empty_page_returns_empty_keys_and_closes_cursor(self):
        query = self.query()
        sql, arguments = query.key_page(queue_store.PAGE_SIZE)
        self.assertEqual(self.store._page_keys(query, sql, arguments), [])
        cursor = Cursor('[]')
        with mock.patch.object(sqlite3, 'sqlite_version_info', (3, 53, 0)), \
                mock.patch.object(self.store, 'connection', Connection(cursor)):
            self.assertEqual(self.store._page_keys(query, sql, arguments), [])
        self.assertTrue(cursor.closed)

    def test_adjacent_cold_pages_preserve_complete_duplicate_members_flags_and_own_bodies(self):
        for source in self.sources:
            dashboard.cache_items(self.connection, source['id'], [
                {'title': 'Post '+str(index), 'source': source['title'],
                 'url': 'https://fixture.invalid/'+str(index//2) if index%7 else '',
                 'published': '2026-10-15T12:00:00.'+f'{index:06d}'+'Z',
                 'body': f'OWN_{source["id"]}_{index}_END'} for index in range(250)])
        with self.connection:
            self.connection.execute('UPDATE items SET read=(position%11=0),saved=(position%13=0),hidden=(position%29=0)').close()
        self.store.max_pages = 1
        for options in ({'view': 'unread'}, {'view': 'today'}, {'view': 'saved'}, {'source_id': 'a'}, {'source_id': 'a', 'raw': True}):
            with self.subTest(options=options):
                self.store.tick(1792075200)
                rows = self.store.rows(**options)
                query = rows.query_plan
                oracle = self.native(query.winners+' SELECT ident,group_key,COALESCE(queue_time,0),source_rank,position '
                                     'FROM winners ORDER BY '+query.order, query.arguments)
                self.assertEqual(len(rows), len(oracle))
                for start in [*range(0, len(rows), queue_store.PAGE_SIZE), *reversed(range(0, len(rows), queue_store.PAGE_SIZE))]:
                    actual = self.store.page(rows, start)
                    expected = self.store.load_keys(query, [key[:2] for key in oracle[start:start+queue_store.PAGE_SIZE]])
                    for found, wanted in zip(actual, expected):
                        self.assertEqual({key: value for key, value in found.items() if key not in {'_body_ref','_group_items'}},
                                         {key: value for key, value in wanted.items() if key not in {'_body_ref','_group_items'}})
                        self.assertEqual([(member['_source_id'],member['_item_id'],member['_read'],member['_saved'])
                                          for member in found.get('_group_items', [found])],
                                         [(member['_source_id'],member['_item_id'],member['_read'],member['_saved'])
                                          for member in wanted.get('_group_items', [wanted])])
                    self.assertEqual(len(actual), len(expected))
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        sample = self.store.rows(source_id='a')[64]
        self.assertEqual(item_body(sample), f'OWN_a_{sample["title"].split()[-1]}_END')
        self.assertLessEqual(self.store.cache_stats()['anchors'], 1)


if __name__ == '__main__':
    unittest.main()
