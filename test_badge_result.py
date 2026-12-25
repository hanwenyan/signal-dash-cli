"""Consume badges in one native result without changing count dictionaries."""
import json
from contextlib import closing
import sqlite3
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore


class Cursor:
    def __init__(self, payload):
        self.payload, self.closed, self.fetches = payload, False, 0
    def fetchone(self):
        self.fetches += 1
        if isinstance(self.payload, Exception):
            raise self.payload
        return (self.payload,)
    def __iter__(self):
        raise AssertionError('badge results must not be fetched one source/view at a time')
    def close(self):
        self.closed = True


class Connection:
    def __init__(self, cursor):
        self.cursor, self.calls = cursor, []
    def execute(self, sql, arguments):
        self.calls.append((sql, arguments))
        return self.cursor


class BadgeResultTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.sources = [{'id': 'lab', 'title': 'Lab', 'type': 'rss', 'group': ''}]
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.addCleanup(dashboard.clear_content_caches)

    def test_one_fetch_preserves_unicode_identifiers_integer_precision_and_result_shape(self):
        identity = "source ' ? 日本語\x00"
        rows = [['source', identity, 9, 5, 3, 4],
                ['view', 'today', 0, 2**60, 2**59, 0],
                ['view', 'unread', 0, 6, 6, 0]]
        cursor = Cursor(json.dumps(rows, ensure_ascii=False))
        connection = Connection(cursor)
        with mock.patch.object(self.store, 'connection', connection):
            result = self.store._count_values()
        self.assertEqual(result, ({identity: (9, 5, 3, 4)},
                                  {'today': (2**60, 2**59), 'unread': (6, 6)}))
        self.assertEqual(cursor.fetches, 1)
        self.assertTrue(cursor.closed)
        self.assertEqual(len(connection.calls), 1)
        self.assertIn('json_group_array(json_array(', connection.calls[0][0])


    def test_empty_aggregate_keeps_empty_dictionaries_and_closes_cursor(self):
        cursor = Cursor('[]')
        with mock.patch.object(self.store, 'connection', Connection(cursor)):
            self.assertEqual(self.store._count_values(), ({}, {}))
        self.assertEqual(cursor.fetches, 1)
        self.assertTrue(cursor.closed)

    def test_fetch_and_decode_errors_propagate_and_close_without_partial_counts(self):
        for value, expected in ((sqlite3.OperationalError('owned fetch failure'), sqlite3.OperationalError),
                                ('{invalid', json.JSONDecodeError), ('null', TypeError), (None, TypeError)):
            with self.subTest(value=value):
                cursor = Cursor(value)
                with mock.patch.object(self.store, 'connection', Connection(cursor)):
                    with self.assertRaises(expected):
                        self.store._count_values()
                self.assertEqual(cursor.fetches, 1)
                self.assertTrue(cursor.closed)
                self.assertIsNone(self.store._counts)

    def test_native_many_source_and_scoped_badges_return_one_body_free_result(self):
        sources = [{'id': "source ' 日本語 ? " + str(index), 'title': 'Source ' + str(index),
                    'type': 'rss', 'group': ('AI labs & APIs', 'Business & finance', "Reader's ? 日本語", '')[index % 4]}
                   for index in range(48)]
        for index, source in enumerate(sources):
            dashboard.cache_items(self.connection, source['id'], [
                {'title': 'Lab raises 1.7B€' if index % 4 == 0 else 'Post ' + str(index),
                 'body': 'OWN_BODY_MUST_NOT_BE_IN_COUNTS', 'published': '2026-10-15'},
                {'title': 'Other post', 'body': 'OTHER_BODY', 'published': ''}])
        store = dashboard.make_queue_store(self.connection, sources, self.bodies)
        self.addCleanup(store.close)
        class Spy:
            def __init__(inner):
                inner.calls, inner.cursors = [], []
            def execute(inner, sql, arguments):
                inner.calls.append((sql, arguments))
                cursor = self.connection.execute(sql, arguments)
                inner.cursors.append(cursor)
                return cursor
        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and table == 'items' and column in {'data', 'summary'}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            for restriction, arguments, expected_sources in (('', (), 48),
                    (' AND i.source_id = ?', (sources[0]['id'],), 1)):
                with self.subTest(restriction=restriction):
                    spy = Spy()
                    with mock.patch.object(store, 'connection', spy):
                        physical, combined = store._count_values(restriction, arguments)
                    self.assertEqual(len(spy.calls), 1)
                    self.assertEqual(len(physical), expected_sources)
                    with self.assertRaises(sqlite3.ProgrammingError):
                        spy.cursors[0].fetchone()
                    with closing(self.connection.execute(*spy.calls[0])) as cursor:
                        result = cursor.fetchall()
                    self.assertEqual(len(result), 1)
                    self.assertEqual(len(result[0]), 1)
                    encoded = result[0][0]
                    self.assertNotIn('OWN_BODY', encoded)
                    self.assertLess(len(encoded.encode()), 32000)
                    rows = json.loads(encoded)
                    self.assertEqual(sum(row[0] == 'source' for row in rows), expected_sources)
                    for kind, identity, raw, total, unread, filtered in rows:
                        self.assertEqual(physical[identity] if kind == 'source' else combined[identity],
                                         (raw, total, unread, filtered) if kind == 'source' else (total, unread))
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_native_empty_archive_still_returns_zero_badges_for_configured_views(self):
        physical, combined = self.store._count_values()
        self.assertEqual(physical, {})
        self.assertTrue(combined)
        self.assertTrue(all(value == (0, 0) for value in combined.values()))
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)


if __name__ == '__main__':
    unittest.main()
