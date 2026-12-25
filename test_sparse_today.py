"""Sparse Today pages skip old history without truncating dense candidates."""
from contextlib import closing
from datetime import datetime, timezone
import sqlite3
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore, item_body
import queue_store


NOW = 1791676800


def post(title, stamp='', *, url=None):
    published = datetime.fromtimestamp(stamp, timezone.utc).isoformat() if isinstance(stamp, (int, float)) else stamp
    return {'title': title, 'url': url or 'https://fixture.invalid/' + title.replace(' ', '-'),
            'published': published, 'body': 'OWN_' + title + '_END', '_kind': 'feed'}


class SparseTodayTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [{'id': 'a', 'title': 'A', 'type': 'rss', 'group': 'AI labs & APIs',
                         'exclude_title_terms': '["noise"]'},
                        {'id': 'b', 'title': 'B', 'type': 'rss', 'group': 'Business & finance'},
                        {'id': 'mail', 'title': 'Mail', 'type': 'gmail'},
                        {'id': 'local', 'title': 'Local', 'type': 'local'}]
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.store.tick(NOW)

    def seed(self, identity, rows):
        dashboard.cache_items(self.connection, identity, rows, 30)

    def oracle(self, rows):
        query = rows.query_plan
        with closing(self.connection.execute(query.winners +
                f' SELECT source_id,item_id FROM winners ORDER BY {query.order}', query.arguments)) as cursor:
            return cursor.fetchall()

    def assert_parity(self):
        rows = self.store.rows(view='today')
        actual = list(rows)
        self.assertEqual([(row['_source_id'], row['_item_id']) for row in actual], self.oracle(rows))
        return actual

    def test_native_page_work_does_not_grow_with_strictly_expired_history(self):
        small = {}
        for count in (100, 2100):
            values = [post(f'Old {index}', NOW - 30 * 86400) for index in range(count)]
            values += [post(f'Undated {index}') for index in range(12)]
            values += [post(f'Recent {index}', NOW - 60) for index in range(12)]
            self.seed('a', values)
            for include in (False, True):
                self.store.set_include_filtered(include)
                self.store.invalidate()
                rows = self.store.rows(view='today')
                self.assertEqual(len(rows), 12)  # Warm badges outside the measurement.
                steps = 0
                def progress():
                    nonlocal steps
                    steps += 1
                    return 0
                self.connection.set_progress_handler(progress, 100)
                try:
                    with mock.patch.object(BodyStore, 'read', side_effect=AssertionError('page loaded a body')):
                        page = self.store.page(rows, 0)
                finally:
                    self.connection.set_progress_handler(None, 0)
                self.assertEqual(len(page), 12)
                if count == 100:
                    small[include] = steps
                else:
                    with self.subTest(include_filtered=include):
                        self.assertLessEqual(steps, 2 * small[include] + 20,
                                             'sparse Today page visited expired history')

    def test_dates_local_filter_saved_hidden_and_duplicate_members_keep_full_window_semantics(self):
        self.store.tick(NOW + 12 * 3600)
        cutoff = self.store.cutoff
        day = datetime.fromtimestamp(cutoff, timezone.utc).date().isoformat()
        ended = datetime.fromtimestamp(cutoff - 86400, timezone.utc).date().isoformat()
        self.seed('a', [post('Exact cutoff', cutoff), post('Expired exact', cutoff - 1),
                        post('Overlapping day', day), post('Ended day', ended),
                        post('Undated'), post('Invalid date', 'not-a-date'), post('Future', cutoff + 7 * 86400),
                        post('Noise', cutoff + 5), post('Saved noise', cutoff + 5), post('Hidden', cutoff + 5),
                        post('Shared A', cutoff + 30, url='https://fixture.invalid/shared')])
        self.seed('b', [post('Shared B', cutoff + 31, url='https://fixture.invalid/shared')])
        self.seed('mail', [post('Inbox', cutoff + 5)])
        self.seed('local', [post('Local', cutoff + 60)])
        self.seed('unconfigured', [post('Not configured', cutoff + 60)])
        with self.connection:
            self.connection.execute("UPDATE items SET saved=1 WHERE json_extract(data,'$.title')='Saved noise'")
            self.connection.execute("UPDATE items SET hidden=1 WHERE json_extract(data,'$.title')='Hidden'")
        before = self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()
        for include in (False, True):
            self.store.set_include_filtered(include)
            actual = self.assert_parity()
            titles = {row['title'] for row in actual}
            self.assertTrue({'Exact cutoff', 'Overlapping day', 'Future', 'Saved noise', 'Inbox'} <= titles)
            self.assertFalse({'Undated', 'Invalid date', 'Expired exact', 'Ended day', 'Hidden', 'Local', 'Not configured'} & titles)
            self.assertEqual('Noise' in titles, include)
            shared, = [row for row in actual if row.get('_dedupe_count') == '2']
            self.assertEqual(len(shared['_group_items']), 2)
            for row in actual:
                self.assertEqual(item_body(row), 'OWN_' + row['title'] + '_END')
        self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall(), before)

    def test_exact_page_size_uses_sparse_path_but_larger_view_keeps_ordered_prefix(self):
        self.seed('a', [post(f'Recent {index}', NOW - index) for index in range(queue_store.PAGE_SIZE)])
        rows = self.store.rows(view='today')
        with mock.patch.object(self.store, '_sparse_today_keys', wraps=self.store._sparse_today_keys) as sparse:
            self.assertEqual(len(self.store.page(rows, 0)), queue_store.PAGE_SIZE)
            self.assertEqual(sparse.call_count, 1)
        self.seed('a', [post('Extra recent', NOW + 1)])
        with mock.patch.object(self.store, '_sparse_today_keys', side_effect=AssertionError('large view probed sparse candidates')):
            self.assertEqual(len(rows), queue_store.PAGE_SIZE + 1)
            self.assertEqual(rows[0]['title'], 'Extra recent')
            self.assertEqual(len(self.store.page(rows, queue_store.PAGE_SIZE)), 1)

    def test_large_duplicate_group_falls_back_without_losing_any_member(self):
        count = queue_store.PAGE_SIZE + 17
        self.seed('a', [post(f'Duplicate {index}', NOW - index, url='https://fixture.invalid/shared') for index in range(count)])
        rows = self.store.rows(view='today')
        self.assertEqual(len(rows), 1)
        self.assertIsNone(self.store._sparse_today_keys(rows.query_plan))
        row = rows[0]
        self.assertEqual(len(row['_group_items']), count)
        self.assertEqual(int(row['_dedupe_count']), count)
        for member in row['_group_items']:
            self.assertEqual(item_body(member), 'OWN_' + member['title'] + '_END')

    def test_global_guard_includes_unconfigured_and_local_candidates(self):
        self.seed('a', [post('Current', NOW)])
        self.seed('local', [post(f'Local {index}', NOW) for index in range(queue_store.PAGE_SIZE)])
        self.seed('unconfigured', [post(f'Outside {index}') for index in range(queue_store.PAGE_SIZE)])
        rows = self.store.rows(view='today')
        self.assertEqual(len(rows), 1)
        self.assertIsNone(self.store._sparse_today_keys(rows.query_plan))
        self.assertEqual([row['title'] for row in rows], ['Current'])

    def test_guard_cursor_closes_before_followup_fallback_or_failure(self):
        query = self.store.rows(view='today').query_plan
        for value in (0, queue_store.PAGE_SIZE, queue_store.PAGE_SIZE + 1,
                      sqlite3.OperationalError('controlled guard read failure')):
            with self.subTest(value=type(value).__name__ if isinstance(value, Exception) else value):
                class Cursor:
                    closed = False
                    def fetchone(self):
                        if isinstance(value, Exception):
                            raise value
                        return value,
                    def close(self):
                        self.closed = True
                cursor = Cursor()
                connection = mock.Mock()
                connection.execute.return_value = cursor
                def keys(*args, **kwargs):
                    self.assertTrue(cursor.closed)
                    return []
                with mock.patch.object(self.store, 'connection', connection), \
                     mock.patch.object(self.store, '_page_keys', side_effect=keys) as packet:
                    if isinstance(value, Exception):
                        with self.assertRaisesRegex(sqlite3.OperationalError, 'controlled guard'):
                            self.store._sparse_today_keys(query)
                        packet.assert_not_called()
                    else:
                        result = self.store._sparse_today_keys(query)
                        self.assertEqual(result, None if value > queue_store.PAGE_SIZE else [])
                        self.assertEqual(packet.call_count, int(value <= queue_store.PAGE_SIZE))
                self.assertTrue(cursor.closed)
                self.assertEqual(connection.execute.call_args.args[1], (self.store.cutoff, queue_store.PAGE_SIZE + 1))

    def test_other_scopes_never_use_sparse_today_path(self):
        self.seed('a', [post(f'Recent {index}', NOW - index) for index in range(80)])
        scopes = [self.store.rows(source_id='a', raw=raw) for raw in (False, True)]
        scopes += [self.store.rows(view=view) for view in ('unread', 'saved', 'media', 'mail', 'ai-updates', 'finance-updates')]
        scopes += [self.store.rows(view='today', raw=True)]
        with mock.patch.object(self.store, '_sparse_today_keys', side_effect=AssertionError('unrelated scope used sparse path')):
            for rows in scopes:
                self.store.page(rows, 0)

    def test_empty_sparse_page_does_not_repeat_the_original_key_query(self):
        self.seed('a', [post('Expired', NOW - 30 * 86400)])
        rows = self.store.rows(view='today')
        with mock.patch.object(self.store, '_page_keys', wraps=self.store._page_keys) as keys:
            self.assertEqual(self.store.page(rows, 0), ())
            self.assertEqual(keys.call_count, 1)
            self.assertIn('items_queue_until', keys.call_args.args[1])

    def test_flag_clock_and_body_refresh_keep_current_complete_content(self):
        first = post('Current', NOW - 1)
        self.seed('a', [first, post('Undated')])
        row = self.assert_parity()[0]
        self.assertEqual(item_body(row), 'OWN_Current_END')
        snapshot = self.store.flag_snapshot(row)
        dashboard.set_item_flag(self.connection, 'a', row, 'saved', True)
        self.store.flags_changed(snapshot, flag='saved')
        self.seed('a', [{**first, 'body': 'OWN_NEW_COMPLETE_END'}, post('Undated')])
        current = self.assert_parity()[0]
        self.assertEqual((item_body(current), current['_saved']), ('OWN_NEW_COMPLETE_END', '1'))
        self.store.tick(NOW + 2 * 86400)
        self.assertEqual(self.assert_parity(), [])
        self.assertIn('Undated', [row['title'] for row in self.store.rows(source_id='a')])


if __name__ == '__main__':
    unittest.main()
