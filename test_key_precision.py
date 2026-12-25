"""Older SQLite key pages must keep native doubles and complete cursor order."""
import json
import math
import sqlite3
import unittest
from unittest import mock

import dashboard
import queue_store
import test_page_keys as fixture


class KeyPrecisionTests(unittest.TestCase):
    setUp = fixture.PageKeyTests.setUp
    query = fixture.PageKeyTests.query
    native = fixture.PageKeyTests.native

    def test_older_versions_fetch_original_anchors_once_without_json_or_printf(self):
        query = self.query()
        sql, arguments = 'SELECT original_native_keys ORDER BY position', (7, '日本語\x00')
        rows = [(2**53+1, 'url:日本語\x00', 6.748147992253538e+136, 0, 0),
                (2**53+2, 'other', -3.75130177838453e+127, 0, 1)]
        for version in ((3, 35, 0), (3, 44, 6), (3, 47, 1), (3, 51, 3), (3, 52, 0)):
            with self.subTest(version=version):
                cursor = fixture.Cursor(rows)
                class Connection:
                    def execute(inner, statement, parameters):
                        self.assertEqual((statement, parameters), (sql, arguments),
                                         'older SQLite must not format anchors through JSON/printf')
                        return cursor
                with mock.patch.object(sqlite3, 'sqlite_version_info', version), \
                        mock.patch.object(self.store, 'connection', Connection()):
                    self.assertEqual(self.store._page_keys(query, sql, arguments), rows)
                self.assertEqual(cursor.fetches, ['all'])
                self.assertTrue(cursor.closed)

    def test_older_native_fetch_failures_close_cursor_and_do_not_publish_a_page(self):
        query = self.query()
        cursor = fixture.Cursor(sqlite3.OperationalError('owned native key failure'))
        connection = fixture.Connection(cursor)
        with mock.patch.object(sqlite3, 'sqlite_version_info', (3, 47, 1)), \
                mock.patch.object(self.store, 'connection', connection), \
                self.assertRaisesRegex(sqlite3.OperationalError, 'owned native key failure'):
            self.store._page_keys(query, 'SELECT original', (13,))
        self.assertEqual(connection.calls, [('SELECT original', (13,))])
        self.assertEqual(cursor.fetches, ['all'])
        self.assertTrue(cursor.closed)
        self.assertEqual(self.store.cache_stats()['entries'], 0)

    def test_current_versions_keep_single_bounded_packet_fetch(self):
        query = self.query()
        row = (2**53+1, 'url:日本語\x00', 1792075200.000001, 0, 0)
        for version in ((3, 53, 0), (3, 53, 4)):
            with self.subTest(version=version):
                cursor = fixture.Cursor(json.dumps([[row[0], row[1], repr(row[2]), *row[3:]]]))
                connection = fixture.Connection(cursor)
                with mock.patch.object(sqlite3, 'sqlite_version_info', version), \
                        mock.patch.object(self.store, 'connection', connection):
                    self.assertEqual(self.store._page_keys(query, 'SELECT original', (19,)), [row])
                self.assertEqual(len(connection.calls), 1)
                self.assertIn('json_group_array', connection.calls[0][0])
                self.assertEqual(cursor.fetches, ['one'])
                self.assertTrue(cursor.closed)

    def test_native_forward_and_reverse_pages_keep_consecutive_double_boundaries(self):
        # On SQLite 3.47.1 the old formatter moves this double one ULP down.
        # Put it at the forward page boundary: a rounded cursor skips a post.
        values = [6.748147992253538e+136]
        for _ in range(queue_store.PAGE_SIZE - 1):
            values.insert(0, math.nextafter(values[0], math.inf))
        while len(values) < queue_store.PAGE_SIZE * 2:
            values.append(math.nextafter(values[-1], -math.inf))
        dashboard.cache_items(self.connection, 'a', [
            {'title': f'Precise post {index}', 'url': f'https://fixture.invalid/precise/{index}',
             'body': f'OWN_PRECISE_{index}_END'} for index in range(len(values))])
        identities = [row[0] for row in self.native('SELECT rowid FROM items WHERE source_id=? ORDER BY position,rowid', ('a',))]
        # Publication order need not match feed position (for example, sticky
        # or revised entries). Rounded dates must not borrow a position tie.
        self.connection.executemany('UPDATE items SET queue_time=?,queue_until=?,position=? WHERE rowid=?',
                                    [(value, value, -index, identity)
                                     for index, (value, identity) in enumerate(zip(values, identities))]).close()
        query = self.query()
        oracle = self.native(query.winners + ' SELECT ident,group_key,COALESCE(queue_time,0),source_rank,position '
                             'FROM winners ORDER BY ' + query.order, query.arguments)
        self.assertEqual(len(oracle), len(values))
        forward, anchor = [], None
        for _ in range(3):
            sql, arguments = query.key_page(queue_store.PAGE_SIZE, after=anchor)
            page = self.store._page_keys(query, sql, arguments)
            if not page:
                break
            forward.extend(page)
            anchor = page[-1]
        self.assertEqual([row[0] for row in forward], [row[0] for row in oracle])
        self.assertEqual(forward, oracle)
        self.assertEqual(len({row[0] for row in forward}), len(values))
        sql, arguments = query.key_page(queue_store.PAGE_SIZE, before=forward[queue_store.PAGE_SIZE])
        reverse = self.store._page_keys(query, sql, arguments, reverse=True)
        self.assertEqual(list(reversed(reverse)), oracle[:queue_store.PAGE_SIZE])
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_compatibility_keys_do_not_read_bodies_or_summaries(self):
        dashboard.cache_items(self.connection, 'a', [
            {'title': f'Post {index}', 'url': f'https://fixture.invalid/body-free/{index}', 'body': 'MUST_NOT_LOAD'}
            for index in range(200)])
        query = self.query()
        sql, arguments = query.key_page(queue_store.PAGE_SIZE)
        expected = self.native(sql, arguments)
        def authorize(action, table, column, *_):
            return (sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items'
                    and column in {'data', 'summary'} else sqlite3.SQLITE_OK)
        self.connection.set_authorizer(authorize)
        try:
            with mock.patch.object(sqlite3, 'sqlite_version_info', (3, 47, 1)):
                self.assertEqual(self.store._page_keys(query, sql, arguments), expected)
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        self.assertEqual(self.store.cache_stats()['decoded_rows'], 0)

    def test_compatibility_native_cursor_preserves_reverse_order_and_empty_results(self):
        query = self.query()
        for rows in ([], [(9, 'last', 1.0000000000000002, 2, 5), (8, 'first', 1.0000000000000004, 1, 4)]):
            with self.subTest(rows=len(rows)):
                cursor = fixture.Cursor(rows)
                connection = fixture.Connection(cursor)
                with mock.patch.object(sqlite3, 'sqlite_version_info', (3, 51, 3)), \
                        mock.patch.object(self.store, 'connection', connection):
                    self.assertEqual(self.store._page_keys(query, 'SELECT native_reverse', (), reverse=True), rows)
                self.assertEqual(connection.calls, [('SELECT native_reverse', ())])
                self.assertTrue(cursor.closed)


if __name__ == '__main__':
    unittest.main()
