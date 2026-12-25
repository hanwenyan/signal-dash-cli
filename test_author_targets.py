"""Author controls count only selectable targets, using disposable caches."""
import json
import sqlite3
import unittest
from unittest import mock

import author_mutes
from author_panel import AuthorPanel
import dashboard
from item_store import BodyStore
from test_author_mutes import SOURCE


class CountCursor:
    def __init__(self, cursor, record):
        self.cursor, self.record = cursor, record

    def fetchall(self):
        rows = self.cursor.fetchall()
        self.record['returned'] = len(rows)
        return rows

    def close(self):
        self.cursor.close()
        self.record['closed'] = True


class CountConnection:
    def __init__(self, connection):
        self.connection, self.counts, self.queries = connection, [], []

    @property
    def total_changes(self):
        return self.connection.total_changes

    def execute(self, sql, arguments=()):
        self.queries.append((sql, tuple(arguments)))
        cursor = self.connection.execute(sql, arguments)
        if 'GROUP BY queue_author' not in sql:
            return cursor
        record = {'sql': sql, 'arguments': tuple(arguments), 'closed': False}
        self.counts.append(record)
        return CountCursor(cursor, record)


def posts(count):
    return [{'title': f'Original Title {index}', 'author': f'/u/author{index:04}',
             'body': f'PRIVATE_BODY_{index}',
             'url': f'https://www.reddit.com/r/fixture/comments/target{index}/'}
            for index in range(count)]


class AuthorTargetTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.source = dict(SOURCE)
        self.meter = CountConnection(self.connection)

    def panel(self, current='author0000'):
        return AuthorPanel(self.source, current, ('items', 'post', 0, -1))

    def test_many_unselected_authors_do_not_cross_the_count_query_boundary(self):
        dashboard.cache_items(self.connection, self.source['id'], posts(2048))
        before = self.connection.execute('SELECT read,saved,hidden,data FROM items ORDER BY position').fetchall()
        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and table == 'items' and column == 'data':
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        panel = self.panel()
        try:
            with mock.patch.object(BodyStore, 'read', side_effect=AssertionError('body read')):
                panel.refresh(self.meter, self.source)
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual([(choice.author, choice.count) for choice in panel.choices], [('author0000', 1)])
        self.assertEqual(panel.examples, ('Original Title 0',))
        self.assertEqual(len(self.meter.counts), 1)
        query = self.meter.counts[0]
        self.assertEqual(query['returned'], 1)
        self.assertTrue(query['closed'])
        self.assertEqual(query['arguments'], (self.source['id'], 'author0000'))
        plan = self.connection.execute('EXPLAIN QUERY PLAN ' + query['sql'], query['arguments']).fetchall()
        self.assertTrue(any('items_author_filter' in row[-1] and 'queue_author=?' in row[-1] for row in plan), plan)
        self.assertEqual(self.connection.execute('SELECT read,saved,hidden,data FROM items ORDER BY position').fetchall(), before)

    def test_no_selectable_authors_skips_the_item_count_query(self):
        dashboard.cache_items(self.connection, self.source['id'], posts(200))
        panel = self.panel('')
        panel.refresh(self.meter, self.source)
        self.assertEqual(panel.choices, [])
        self.assertEqual(panel.examples, ())
        self.assertEqual(self.meter.counts, [])
        self.assertFalse(any('FROM items' in sql for sql, _ in self.meter.queries))

    def test_sparse_and_dominant_author_examples_keep_existing_order_and_counts(self):
        for dominant in (False, True):
            with self.subTest(dominant=dominant):
                rows = posts(2048)
                if dominant:
                    for row in rows:
                        row['author'] = '/u/author2047'
                dashboard.cache_items(self.connection, self.source['id'], rows)
                panel = self.panel('author2047')
                panel.refresh(self.meter, self.source)
                self.assertEqual(panel.choices[0].count, 2048 if dominant else 1)
                expected = ('Original Title 0', 'Original Title 1', 'Original Title 2') if dominant else ('Original Title 2047',)
                self.assertEqual(panel.examples, expected)
                self.assertEqual(self.meter.counts[-1]['returned'], 1)

    def test_maximum_personal_mutes_and_current_use_at_most_101_bound_targets(self):
        dashboard.cache_items(self.connection, self.source['id'], posts(200))
        for index in range(1, author_mutes.MAX_MUTES + 1):
            author_mutes.set_muted(self.connection, self.source, f'author{index:04}', True)
        panel = self.panel()
        panel.refresh(self.meter, self.source)
        self.assertEqual(len(panel.choices), 101)
        self.assertTrue(all(choice.count == 1 for choice in panel.choices))
        query = self.meter.counts[-1]
        self.assertEqual(query['returned'], 101)
        self.assertEqual(len(query['arguments']), 102)
        self.assertEqual(len(set(query['arguments'][1:])), 101)
        self.assertTrue(query['closed'])

    def test_overlapping_configured_and_personal_targets_are_not_counted_twice(self):
        dashboard.cache_items(self.connection, self.source['id'], posts(200))
        for name in ('author0000', 'expired'):
            author_mutes.set_muted(self.connection, self.source, name, True)
        self.source['_configured_exclude_authors'] = json.dumps(['u/author0000', 'u/unselected'])
        panel = self.panel()
        panel.refresh(self.meter, self.source)
        self.assertEqual([(choice.action, choice.author, choice.count) for choice in panel.choices],
                         [('unmute', 'author0000', 1), ('unmute', 'expired', 0), ('configured', 'author0000', 1)])
        self.assertEqual(set(self.meter.counts[-1]['arguments'][1:]), {'author0000', 'expired'})
        self.assertEqual(len(self.meter.counts[-1]['arguments']), 3)
        panel.move(1)
        self.meter.queries.clear()
        panel.refresh(self.meter, self.source)
        self.assertEqual(panel.examples, ())
        self.assertEqual(self.meter.queries, [])
        panel.render(44, 20)
        self.assertIn(panel.selected, panel.targets.values())

    def test_count_predicates_keep_read_rows_and_exclude_saved_hidden_old_projection_and_other_source(self):
        rows = posts(5)
        for row in rows:
            row['author'] = '/u/author0000'
        dashboard.cache_items(self.connection, self.source['id'], rows)
        dashboard.cache_items(self.connection, 'other', rows)
        with self.connection:
            self.connection.execute('UPDATE items SET read=1 WHERE source_id=? AND position=0', (self.source['id'],))
            self.connection.execute('UPDATE items SET saved=1 WHERE source_id=? AND position=1', (self.source['id'],))
            self.connection.execute('UPDATE items SET hidden=1 WHERE source_id=? AND position=2', (self.source['id'],))
            self.connection.execute('UPDATE items SET queue_version=0 WHERE source_id=? AND position=3', (self.source['id'],))
        panel = self.panel()
        panel.refresh(self.meter, self.source)
        self.assertEqual(panel.choices[0].count, 2)
        self.assertEqual(panel.examples, ('Original Title 0', 'Original Title 4'))
        before = self.connection.total_changes
        self.meter.queries.clear()
        for _ in range(100):
            panel.refresh(self.meter, self.source)
        self.assertEqual(self.meter.queries, [])
        self.assertEqual(self.connection.total_changes, before)
        with self.connection:
            self.connection.execute('UPDATE items SET hidden=1 WHERE source_id=? AND position=4', (self.source['id'],))
        panel.refresh(self.meter, self.source)
        self.assertEqual(panel.choices[0].count, 1)
        self.assertEqual(panel.examples, ('Original Title 0',))
        self.assertEqual(self.meter.counts[-1]['returned'], 1)

    def test_unsupported_source_scope_and_invalid_preferences_fail_before_counting(self):
        dashboard.cache_items(self.connection, self.source['id'], posts(20))
        panel = self.panel()
        with self.assertRaisesRegex(ValueError, 'source changed'):
            panel.refresh(self.meter, {**self.source, 'url': 'https://www.reddit.com/r/other/.rss'})
        self.assertEqual(self.meter.queries, [])
        identity, key = author_mutes.scope(self.source)
        with self.connection:
            self.connection.execute('INSERT INTO author_mutes VALUES(?,?,?)', (identity, key, 'invalid author'))
        with self.assertRaisesRegex(ValueError, 'Stored author filters are invalid'):
            panel.refresh(self.meter, self.source)
        self.assertEqual(self.meter.counts, [])
        self.assertIsNone(panel._revision)

    def test_author_data_is_bound_not_expanded_into_sql(self):
        dashboard.cache_items(self.connection, self.source['id'], posts(20))
        current = "author0000') OR 1=1 --"
        panel = self.panel(current)
        panel.refresh(self.meter, self.source)
        query = self.meter.counts[-1]
        self.assertNotIn(current, query['sql'])
        self.assertEqual(query['arguments'], (self.source['id'], current))
        self.assertEqual(query['returned'], 0)
        self.assertEqual(panel.choices[0].count, 0)

    def test_normalized_empty_configured_author_keeps_existing_readonly_count_semantics(self):
        # Existing literal config accepts a nonempty "u/" string. Preserve
        # its normalized-empty readonly choice rather than silently changing policy.
        dashboard.cache_items(self.connection, self.source['id'], [{'title': 'No author', 'body': 'BODY'}])
        self.source['_configured_exclude_authors'] = '["u/"]'
        panel = self.panel('')
        panel.refresh(self.meter, self.source)
        self.assertEqual([(choice.action, choice.author, choice.count) for choice in panel.choices], [('configured', '', 1)])
        self.assertEqual(panel.examples, ())


if __name__ == '__main__':
    unittest.main()
