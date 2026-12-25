"""Source signature batching must be bounded, exact and body-free."""
from contextlib import closing
import hashlib
import json
import math
import random
import sqlite3
import struct
import sys
import unittest
from unittest import mock

import dashboard
import queue_store
import test_refresh_membership as fixture


FIELDS = ('item_id', 'read', 'saved', 'hidden', *queue_store._MEMBERSHIP_FIELDS)
SQL = 'SELECT ' + ','.join(FIELDS) + ' FROM items WHERE source_id = ? ORDER BY item_id'


class Cursor:
    def __init__(self, payload):
        self.payload, self.fetches, self.closed = payload, 0, False

    def fetchone(self):
        self.fetches += 1
        if isinstance(self.payload, Exception):
            raise self.payload
        return (self.payload,)

    def close(self):
        self.closed = True


class SourceSignatureTests(unittest.TestCase):
    setUp = fixture.RefreshMembershipTests.setUp

    def packing_supported(self):
        return sqlite3.sqlite_version_info >= (3, 53, 0)

    def native(self):
        with closing(self.connection.execute(SQL, ('a',))) as cursor:
            return cursor.fetchall()

    def legacy(self, *, positive_zero=False):
        digest = hashlib.sha256()
        for row in self.native():
            if positive_zero:
                row = tuple(0.0 if type(value) is float and value == 0 else value for value in row)
            digest.update(json.dumps(row).encode())
            digest.update(b'\n')
        return digest.hexdigest()

    def spy(self, *, one_fetch=False):
        connection = self.connection
        class Spy:
            def __init__(inner):
                inner.calls, inner.cursors, inner.fetches = [], [], 0

            def execute(inner, sql, arguments):
                inner.calls.append((sql, arguments))
                cursor = connection.execute(sql, arguments)
                inner.cursors.append(cursor)
                if not one_fetch:
                    return cursor
                class OneResult:
                    def fetchone(wrapper):
                        inner.fetches += 1
                        return cursor.fetchone()
                    def __iter__(wrapper):
                        raise AssertionError('source signature must cross SQLite once, not one row at a time')
                    def close(wrapper):
                        cursor.close()
                return OneResult()
        return Spy()

    def assert_closed(self, spy):
        for cursor in spy.cursors:
            with self.assertRaises(sqlite3.ProgrammingError):
                cursor.fetchone()

    def test_native_complete_signature_uses_one_fetch_and_never_reads_bodies(self):
        expected = self.legacy()
        prepared = dashboard.prepare_cache_items('a', [{**row, 'body': 'NEW_OWN'} for row in self.rows])
        if not self.packing_supported():
            self.assertIsNone(self.store._source_membership_rows('a'))
            self.assertEqual(self.store._source_membership_signature('a', prepared), expected)
            return
        def authorize(action, table, column, *_):
            return (sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items'
                    and column in {'data', 'summary'} else sqlite3.SQLITE_OK)
        self.connection.set_authorizer(authorize)
        try:
            for incoming in (None, prepared):
                with self.subTest(prepared=incoming is not None):
                    spy = self.spy(one_fetch=True)
                    with mock.patch.object(self.store, 'connection', spy):
                        self.assertEqual(self.store._source_membership_signature('a', incoming), expected)
                    self.assertEqual(len(spy.calls), 1)
                    self.assertEqual(spy.fetches, 1)
                    self.assert_closed(spy)
                    with closing(self.connection.execute(*spy.calls[0])) as cursor:
                        payload = cursor.fetchone()[0]
                    self.assertEqual(len(json.loads(payload)), len(self.rows))
                    self.assertLessEqual(len(payload.encode()), queue_store.SOURCE_SIGNATURE_BYTES)
                    self.assertNotIn('NEW_OWN', payload)
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        self.assertEqual(self.store.cache_stats()['decoded_rows'], 0)

    def test_packet_empty_source_preserves_digest_and_rejects_missing_prepared_ids(self):
        self.connection.execute('DELETE FROM items WHERE source_id=?', ('a',)).close()
        self.assertEqual(self.store._source_membership_rows('a'), [] if self.packing_supported() else None)
        self.assertEqual(self.store._source_membership_signature('a'), self.legacy())
        self.assertEqual(self.store._source_membership_signature('a', dashboard.prepare_cache_items('a', [])), self.legacy())
        self.assertIsNone(self.store._source_membership_signature('a', dashboard.prepare_cache_items('a', self.rows)))

    def test_packet_orders_by_explicit_sequence_not_aggregate_delivery_order(self):
        expected = self.native()
        rows = [[index, *row] for index, row in enumerate(expected, 1)]
        for row in rows:
            for index in (6, 11):
                if row[index] is not None:
                    row[index] = repr(row[index])
        cursor = Cursor(json.dumps(list(reversed(rows))))
        class Connection:
            def execute(inner, *_):
                return cursor
        with mock.patch.object(sqlite3, 'sqlite_version_info', (3, 53, 0)), \
                mock.patch.object(self.store, 'connection', Connection()):
            self.assertEqual(self.store._source_membership_rows('a'), expected)
        self.assertEqual(cursor.fetches, 1)
        self.assertTrue(cursor.closed)

    def test_packet_contains_entire_source_beyond_a_single_queue_page(self):
        dashboard.cache_items(self.connection, 'a', [
            {'title': 'Full post '+str(index), 'url': 'https://fixture.invalid/full/'+str(index), 'body': 'OWN_'+str(index)}
            for index in range(500)], 30)
        expected = self.legacy()
        spy = self.spy(one_fetch=self.packing_supported())
        with mock.patch.object(self.store, 'connection', spy):
            self.assertEqual(self.store._source_membership_signature('a'), expected)
        self.assertEqual(spy.fetches, int(self.packing_supported()))
        if self.packing_supported():
            self.assertEqual(len(self.store._source_membership_rows('a')), 500 + len(self.rows))
        else:
            self.assertIsNone(self.store._source_membership_rows('a'))
        self.assert_closed(spy)

    def test_packet_preserves_close_timestamps_and_arbitrary_finite_ieee_values(self):
        rng = random.Random(53)
        values = [None, 0.0, -0.0, 1.0000000000000002, 1792075200.000001, 1792075200.000002,
                  5e-324, sys.float_info.max, -sys.float_info.max, float('inf'), float('-inf')]
        values += [struct.unpack('d', rng.randbytes(8))[0] for _ in range(256)]
        values = [value for value in values if value is None or not math.isnan(value)]
        for index, value in enumerate(values):
            with self.subTest(index=index, value=value):
                self.connection.execute('UPDATE items SET queue_time=?,queue_until=? WHERE source_id=?',
                                        (value, value, 'a')).close()
                rows = self.store._source_membership_rows('a')
                if self.packing_supported():
                    self.assertIsNotNone(rows)
                    self.assertEqual(rows, self.native())
                    for found, native in zip(rows, self.native()):
                        self.assertIs(type(found[5]), type(native[5]))
                        self.assertIs(type(found[-2]), type(native[-2]))
                else:
                    self.assertIsNone(rows)
                # SQLite 3.55 formats -0.0 as 0.0. Both sort and compare alike.
                self.assertIn(self.store._source_membership_signature('a'), {self.legacy(), self.legacy(positive_zero=True)})

    def test_packet_preserves_unicode_nul_ids_nulls_large_integers_and_native_order(self):
        for index, identity in enumerate(('日本語\x00z', '日本語\x00a', '09 ? "\\')):
            self.connection.execute('UPDATE items SET item_id=?,read=?,saved=?,queue_title=NULL,queue_media=NULL '
                                    'WHERE source_id=? AND position=?',
                                    (identity, 2**60 + index, -(2**60) + index, 'a', index)).close()
        for reverse in (False, True):
            self.connection.execute(f'PRAGMA reverse_unordered_selects={int(reverse)}').close()
            self.assertEqual(self.store._source_membership_rows('a'), self.native() if self.packing_supported() else None)
            self.assertEqual(self.store._source_membership_signature('a'), self.legacy())

    def test_native_budget_guard_does_not_construct_oversize_json_or_truncate_source(self):
        for value in ('x'*200000, '\x00'*200000, '日本語'*30000, '"\\'*100000):
            with self.subTest(kind=value[:3]):
                self.connection.execute('UPDATE items SET queue_title=? WHERE source_id=? AND position=0', (value, 'a')).close()
                with mock.patch.object(queue_store, 'SOURCE_SIGNATURE_BYTES', 1024):
                    self.connection.create_function('json_array', -1, lambda *_: (_ for _ in ()).throw(AssertionError('oversize JSON built')))
                    try:
                        self.assertIsNone(self.store._source_membership_rows('a'))
                        self.assertEqual(self.store._source_membership_signature('a'), self.legacy())
                    finally:
                        self.connection.create_function('json_array', -1, None)

    def test_oversize_fallback_streams_complete_original_query_and_closes_both_cursors(self):
        expected = self.legacy()
        spy = self.spy()
        with mock.patch.object(queue_store, 'SOURCE_SIGNATURE_BYTES', 1), mock.patch.object(self.store, 'connection', spy):
            self.assertEqual(self.store._source_membership_signature('a'), expected)
        self.assertEqual(len(spy.calls), 2 if self.packing_supported() else 1)
        self.assertEqual(spy.calls[-1], (SQL, ('a',)))
        self.assert_closed(spy)

    def test_older_sqlite_streams_exact_values_without_attempting_the_packet_query(self):
        self.connection.execute('UPDATE items SET queue_time=?,queue_until=? WHERE source_id=?',
                                (-3.75130177838453e+127, 6.748147992253538e+136, 'a')).close()
        expected = self.legacy()
        for version in ((3, 47, 1), (3, 51, 3), (3, 52, 0)):
            with self.subTest(version=version):
                spy = self.spy()
                with mock.patch.object(sqlite3, 'sqlite_version_info', version), mock.patch.object(self.store, 'connection', spy):
                    self.assertEqual(self.store._source_membership_signature('a'), expected)
                self.assertEqual(spy.calls, [(SQL, ('a',))])
                self.assert_closed(spy)

    def test_unusual_storage_types_keep_exact_legacy_fallback_including_errors(self):
        for column, value in (('read', 0.25), ('queue_time', 'not a timestamp'), ('queue_media', 'text'),
                              ('queue_title', b'opaque'), ('item_id', b'opaque identity')):
            with self.subTest(column=column):
                self.connection.execute('SAVEPOINT unusual').close()
                try:
                    self.connection.execute(f'UPDATE items SET {column}=? WHERE source_id=? AND position=0', (value, 'a')).close()
                    self.assertIsNone(self.store._source_membership_rows('a'))
                    if isinstance(value, bytes):
                        with self.assertRaises(TypeError):
                            self.store._source_membership_signature('a')
                        with self.assertRaises(TypeError):
                            self.legacy()
                    else:
                        self.assertEqual(self.store._source_membership_signature('a'), self.legacy())
                finally:
                    self.connection.execute('ROLLBACK TO unusual').close()
                    self.connection.execute('RELEASE unusual').close()

    def test_prepared_id_and_projection_mismatches_do_not_reuse_signature(self):
        variants = (self.rows[:-1], self.rows + [{'title': 'New extra', 'url': 'https://fixture.invalid/extra'}],
                    [{**row, 'title': 'Edited '+row['title']} for row in self.rows])
        for items in variants:
            for limit in (1, queue_store.SOURCE_SIGNATURE_BYTES):
                with self.subTest(length=len(items), limit=limit), mock.patch.object(queue_store, 'SOURCE_SIGNATURE_BYTES', limit):
                    self.assertIsNone(self.store._source_membership_signature('a', dashboard.prepare_cache_items('a', items)))
        duplicate = dashboard.prepare_cache_items('a', self.rows + [self.rows[0]])
        self.assertEqual(self.store._source_membership_signature('a', duplicate), self.legacy())

    def test_packet_and_streaming_paths_produce_identical_signatures_across_budget_changes(self):
        prepared = dashboard.prepare_cache_items('a', self.rows)
        before = self.store._source_membership_signature('a', prepared)
        with mock.patch.object(queue_store, 'SOURCE_SIGNATURE_BYTES', 1):
            self.assertEqual(self.store._source_membership_signature('a'), before)
            self.assertEqual(self.store._source_membership_signature('a', prepared), before)
        self.assertEqual(self.store._source_membership_signature('a'), before)

    def test_fetch_and_decode_failures_close_cursor_without_publishing_counts(self):
        cached = self.store._counts
        for value, error in ((sqlite3.OperationalError('owned fetch failure'), sqlite3.OperationalError),
                             ('{bad', json.JSONDecodeError), ('null', AttributeError)):
            with self.subTest(value=value):
                cursor = Cursor(value)
                class Connection:
                    def execute(inner, *_):
                        return cursor
                with mock.patch.object(sqlite3, 'sqlite_version_info', (3, 53, 0)), \
                        mock.patch.object(self.store, 'connection', Connection()), self.assertRaises(error):
                    self.store._source_membership_signature('a')
                self.assertEqual(cursor.fetches, 1)
                self.assertTrue(cursor.closed)
                self.assertIs(self.store._counts, cached)


if __name__ == '__main__':
    unittest.main()
