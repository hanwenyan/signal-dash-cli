"""Read-only actions retain bounded pages without stale flags, bodies or membership."""
import contextlib
import curses
import gc
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
import weakref

import dashboard
import queue_store
from item_store import BodyStore, item_body
from test_dashboard import GridWindow

NOW = 1791676800
SHARED = 'https://fixture.invalid/shared'


def post(title, url='', **values):
    return {'title': title, 'url': url, 'published': '2026-10-11T00:00:00Z',
            'body': f'{title}_OWN_COMPLETE_END', '_kind': 'feed', **values}


class ReadPageReuseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.connection = dashboard.open_cache(Path(self.directory.name) / 'fixture.sqlite3')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.sources = [
            {'id': 'a', 'title': 'A', 'type': 'rss', 'exclude_title_terms': '["noise"]'},
            {'id': 'b', 'title': 'B', 'type': 'rss'},
            {'id': 'mail', 'title': 'Mail', 'type': 'gmail'},
            {'id': 'local', 'title': 'Local', 'type': 'local'},
        ]
        dashboard.cache_items(self.connection, 'a', [post('Shared A', SHARED,
            images='["https://fixture.invalid/a.png","https://fixture.invalid/b.png"]'),
            post('Noise saved', 'https://fixture.invalid/noise'), *[post(f'A {number}') for number in range(150)]])
        dashboard.cache_items(self.connection, 'b', [post('Shared B', SHARED), post('Other B')])
        dashboard.cache_items(self.connection, 'mail', [post('Shared Mail', SHARED)])
        dashboard.cache_items(self.connection, 'local', [post('Local')])
        with self.connection:
            self.connection.execute("UPDATE items SET saved=1 WHERE source_id='a' AND position IN (0,1)")
        with mock.patch.object(queue_store.time, 'time', return_value=NOW):
            self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.addCleanup(dashboard.clear_content_caches)

    def warm(self):
        queues = {view: self.store.rows(view=view) for view, _ in dashboard.VIRTUAL_VIEWS if view != 'health'}
        queues.update(a=self.store.rows(source_id='a'), raw=self.store.rows(source_id='a', raw=True),
                      b=self.store.rows(source_id='b'))
        first = {key: rows[0] for key, rows in queues.items() if rows}
        return queues, first

    def change(self, item, flag='read', value=True):
        snapshot = self.store.flag_snapshot(item)
        dashboard.set_item_flag(self.connection, 'ignored-virtual-id', item, flag, value)
        self.store.flags_changed(snapshot, flag=flag)

    def test_read_updates_all_warm_views_and_duplicate_members_without_reloading_pages(self):
        queues, first = self.warm()
        for row in first.values():
            if row.get('images'):
                row['_media_index'] = '1'
        before = self.store.cache_stats()
        self.change(first['today'])
        for key, row in first.items():
            if key == 'unread':
                continue
            with self.subTest(view=key):
                self.assertIs(queues[key][0], row)
                expected = '1' if row.get('url') == SHARED else '0'
                self.assertEqual(row['_read'], expected)
                for member in row.get('_group_items', [row]):
                    self.assertEqual(member['_read'], expected)
                if row.get('images'):
                    self.assertEqual(dashboard.media_index(row), 1)
        self.assertEqual(self.store.cache_stats()['page_queries'], before['page_queries'])
        self.assertEqual(self.store.cache_stats()['decoded_rows'], before['decoded_rows'])
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        self.assertEqual(self.store.counts(), self.store._count_values())
        self.assertNotIn('Shared A', [row['title'] for row in queues['unread']])
        self.assertEqual(item_body(first['a']), 'Shared A_OWN_COMPLETE_END')
        self.assertEqual(item_body(first['b']), 'Shared B_OWN_COMPLETE_END')

    def test_partial_duplicate_reads_keep_group_unread_and_preserve_other_source_body(self):
        queues, first = self.warm()
        self.change(first['raw'])
        self.assertEqual(first['a']['_read'], '1')
        self.assertEqual(first['b']['_read'], '0')
        self.assertEqual(first['today']['_read'], '0')
        self.assertEqual(first['mail']['_read'], '0')
        self.assertEqual(first['saved']['_read'], '1')
        shared = next(row for row in queues['unread'] if row.get('url') == SHARED)
        self.assertEqual(shared['title'], 'Shared B')
        self.assertEqual(item_body(shared), 'Shared B_OWN_COMPLETE_END')
        self.assertEqual(self.store.counts(), self.store._count_values())

    def test_mark_unread_restores_unread_membership_and_updates_retained_flags(self):
        queues, first = self.warm()
        self.change(first['today'])
        self.assertEqual(first['today']['_read'], '1')
        self.change(first['today'], value=False)
        self.assertEqual(first['today']['_read'], '0')
        self.assertEqual(queues['unread'][0]['title'], 'Shared A')
        self.assertEqual(self.store.counts(), self.store._count_values())

    def test_today_read_does_not_mark_an_older_duplicate_outside_that_view(self):
        dashboard.cache_items(self.connection, 'b', [post('Older B', SHARED, published='2026-10-09')])
        queues, first = self.warm()
        self.change(first['today'])
        self.assertEqual(first['today']['_read'], '1')
        self.assertEqual(first['b']['_read'], '0')
        shared = next(row for row in queues['unread'] if row.get('url') == SHARED)
        self.assertEqual(shared['title'], 'Older B')
        self.assertEqual(item_body(shared), 'Older B_OWN_COMPLETE_END')
        self.assertEqual(self.store.counts(), self.store._count_values())

    def test_read_refresh_never_reads_body_or_summary_and_uses_the_story_index(self):
        queues, first = self.warm()
        before = self.store.cache_stats()['decoded_rows']
        statements = []
        def deny_body(action, table, field, *_):
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items' and field in {'data', 'summary'} else sqlite3.SQLITE_OK
        self.connection.set_authorizer(deny_body)
        self.connection.set_trace_callback(statements.append)
        try:
            self.change(first['today'])
            self.assertIs(queues['today'][0], first['today'])
        finally:
            self.connection.set_authorizer(None)
            self.connection.set_trace_callback(None)
        select = next(sql for sql in statements if sql.startswith('SELECT i.source_id,i.item_id,i.read'))
        details = [row[-1] for row in self.connection.execute('EXPLAIN QUERY PLAN ' + select)]
        self.assertTrue(any('items_queue_story' in line for line in details), details)
        self.assertEqual(self.store.cache_stats()['decoded_rows'], before)

    def test_plain_identity_refresh_does_not_change_unrelated_url_less_posts(self):
        rows = self.store.rows(source_id='a')
        target, other = rows[2], rows[3]
        self.change(target)
        self.assertIs(rows[2], target)
        self.assertIs(rows[3], other)
        self.assertEqual((target['_read'], other['_read']), ('1', '0'))

    def test_retained_forward_and_reverse_page_anchors_remain_correct(self):
        rows = self.store.rows(source_id='a')
        first, middle, last = rows[0], rows[64], rows[128]
        self.change(first)
        before = self.store.cache_stats()['page_queries']
        self.assertIs(rows[64], middle)
        self.assertIs(rows[128], last)
        self.assertEqual(self.store.cache_stats()['page_queries'], before)
        self.assertEqual(self.store.cache_stats()['anchors'], self.store.cache_stats()['entries'])
        for index in (127, 63, 0, 151):
            self.assertEqual(item_body(rows[index]), rows[index]['title'] + '_OWN_COMPLETE_END')

    def test_save_hide_content_filters_and_stale_snapshots_do_not_reuse_pages(self):
        for action in ('saved', 'hidden', 'content', 'filter', 'stale'):
            with self.subTest(action=action):
                self.store.set_include_filtered(False)
                rows = self.store.rows(source_id='b')
                before = rows[0]
                snapshot = self.store.flag_snapshot(before)
                if action in {'saved', 'hidden'}:
                    dashboard.set_item_flag(self.connection, 'b', before, action, True)
                    self.store.flags_changed(snapshot, flag=action)
                elif action == 'content':
                    dashboard.cache_items(self.connection, 'b', [post('New B', 'https://fixture.invalid/new')])
                    self.store.source_changed(None)
                elif action == 'filter':
                    self.store.set_include_filtered(True)
                else:
                    self.store.invalidate(content=False)
                    dashboard.set_item_flag(self.connection, 'b', before, 'read', True)
                    self.store.flags_changed(snapshot, flag='read')
                if rows:
                    self.assertIsNot(rows[0], before)
                self.assertEqual(self.store.counts(), self.store._count_values())

    def test_clock_crossing_before_read_update_falls_back_and_never_revives_expired_today(self):
        dashboard.cache_items(self.connection, 'b', [post('Boundary', published='2026-10-10T00:00:01Z')])
        item = self.store.rows(source_id='b')[0]
        snapshot = self.store.flag_snapshot(item)
        self.store.tick(NOW + 2)
        dashboard.set_item_flag(self.connection, 'b', item, 'read', True)
        self.store.flags_changed(snapshot, flag='read')
        self.assertNotIn('Boundary', [row['title'] for row in self.store.rows(view='today')])
        self.assertEqual(self.store.counts(), self.store._count_values())

    def test_read_metadata_failure_clears_partial_cache_but_keeps_committed_flags(self):
        _, first = self.warm()
        snapshot = self.store.flag_snapshot(first['today'])
        dashboard.set_item_flag(self.connection, 'ignored', first['today'], 'read', True)
        with mock.patch.object(self.store, '_restore_read_pages', side_effect=sqlite3.OperationalError('controlled read failure')):
            with self.assertRaises(sqlite3.OperationalError):
                self.store.flags_changed(snapshot, flag='read')
        self.assertEqual(self.store.cache_stats()['entries'], 0)
        self.assertEqual(self.store.counts(), self.store._count_values())
        self.assertEqual(self.store.rows(view='today')[0]['_read'], '1')

    def test_repeated_read_changes_keep_both_cache_budgets_and_release_on_close(self):
        rows = self.store.rows(source_id='a')
        for index in (0, 64, 128):
            rows[index]
        for count in range(50):
            self.change(rows[count % 64], value=count % 2 == 0)
            stats = self.store.cache_stats()
            self.assertLessEqual(stats['entries'], stats['max_entries'])
            self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
            self.assertEqual(stats['estimated_bytes'], sum(cost for _, cost in self.store._pages.values()))
        reference = weakref.ref(rows[128]['_body_ref'])
        self.store.close()
        gc.collect()
        self.assertIsNone(reference())
        self.assertEqual(self.store.cache_stats()['anchors'], 0)

    def test_recharging_read_metadata_can_evict_pages_to_honor_a_smaller_byte_budget(self):
        _, first = self.warm()
        self.store.max_bytes = self.store.cache_stats()['estimated_bytes'] // 2
        self.change(first['today'])
        stats = self.store.cache_stats()
        self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
        self.assertLessEqual(stats['anchors'], stats['entries'])
        self.assertEqual(stats['estimated_bytes'], sum(cost for _, cost in self.store._pages.values()))
        self.assertEqual(self.store.counts(), self.store._count_values())

    def test_disabled_page_cache_still_updates_flags_and_membership(self):
        self.store.max_pages = 0
        first = self.store.rows(view='today')[0]
        self.change(first)
        self.assertEqual(self.store.cache_stats()['entries'], 0)
        self.assertEqual(self.store.rows(view='today')[0]['_read'], '1')
        self.assertEqual(self.store.counts(), self.store._count_values())

    def test_invalid_flag_hint_does_not_change_the_cache(self):
        rows = self.store.rows(source_id='a')
        first = rows[0]
        before = self.store.cache_stats()
        with self.assertRaisesRegex(ValueError, 'unknown item flag'):
            self.store.flags_changed(None, flag='unexpected')
        self.assertIs(rows[0], first)
        self.assertEqual(self.store.cache_stats(), before)


class ReadPageInputTests(unittest.TestCase):
    def exercise(self, gesture, *, width=180, captures=None, view='today'):
        source = {'id': 'feed', 'title': 'Fixture Feed', 'type': 'rss', 'url': 'https://fixture.invalid/feed'}
        workers = []
        left = dashboard.pane_layout(width)[0] + 5
        keys, expected = {
            'keyboard': ('\x1b[C\x1b[Bq', 1),
            'click': (f'\x1b[<0;{left};5Mq', 1),
            'wheel': (f'\x1b[<65;{left};5Mq', 0),
        }[gesture]

        class IdleWorker:
            def __init__(self, concurrency=1, on_close=None, max_pending=None, *, daemon=True):
                self.pending, self.closed, self.threads = set(), False, []
                self.max_pending, self.on_close = max_pending, on_close
                workers.append(self)
            def submit(self, key, *_args, **_options):
                if self.closed or key in self.pending or len(self.pending) >= self.max_pending:
                    return False
                self.pending.add(key)
                return True
            def poll(self, limit=None): return []
            def close(self):
                if not self.closed:
                    self.closed = True
                    self.pending.clear()
                    if self.on_close:
                        self.on_close()

        class InputWindow(GridWindow):
            def __init__(self):
                super().__init__(width, 40)
                self.keys = list(map(ord, keys))
            def timeout(self, value): pass
            def keypad(self, value): pass
            def clearok(self, value): pass
            def refresh(self):
                if captures is not None:
                    captures.append([row.copy() for row in self.cells])
            def getch(self):
                if not self.keys:
                    raise AssertionError('Input loop consumed quit without exiting')
                return self.keys.pop(0)

        with tempfile.TemporaryDirectory() as directory, \
             contextlib.closing(dashboard.open_cache(Path(directory) / 'fixture.sqlite3')) as connection, \
             mock.patch.object(dashboard.time, 'time', return_value=NOW), \
             mock.patch.object(dashboard.time, 'monotonic', return_value=100):
            dashboard.cache_items(connection, 'feed', [post(f'Post {number}', f'https://fixture.invalid/post/{number}') for number in range(5)])
            dashboard.load_source_state(connection, source)
            with contextlib.closing(BodyStore(connection)) as bodies, \
                 contextlib.closing(dashboard.make_queue_store(connection, [source], bodies)) as store:
                source['_items'], source['_display_items'] = store.rows(source_id='feed', raw=True), store.rows(source_id='feed')
                virtual = [{'id': '__' + view + '__', 'title': title, 'type': 'combined', 'view': view,
                    '_items': store.rows(view=view) if view != 'health' else []} for view, title in dashboard.VIRTUAL_VIEWS]
                virtual.sort(key=lambda source: source['view'] != view)
                sources = [*virtual, source]
                store.sources = sources
                today = virtual[0]['_items']
                before = today[0]
                stats = store.cache_stats()
                window = InputWindow()
                with mock.patch.object(dashboard, 'BackgroundWorker', IdleWorker), \
                     mock.patch.object(dashboard, 'InlineImage'), \
                     mock.patch.object(dashboard, 'clear_terminal_graphics'), \
                     mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')), \
                     mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                    dashboard._run_ui(window, sources, connection, 'Generated input review.', bodies, store)
                if view=='unread' and gesture!='wheel':
                    self.assertEqual(today[0]['title'],'Post 1')
                    self.assertEqual(store.cache_stats()['page_queries'],stats['page_queries'])
                    self.assertEqual(store.cache_stats()['decoded_rows'],stats['decoded_rows'])
                else:
                    self.assertIs(today[0], before)
                    self.assertEqual(store.cache_stats()['page_queries'], stats['page_queries'])
                    self.assertEqual(store.cache_stats()['decoded_rows'], stats['decoded_rows'])
                read_count = int(gesture != 'wheel')
                self.assertEqual([read for read, in connection.execute('SELECT read FROM items ORDER BY position')],
                                 [read_count, 0, 0, 0, 0])
                split = dashboard.pane_layout(width)[1]
                reader = ' '.join(' '.join(window.line(y)[split + 2:].split()) for y in range(2, 37))
                self.assertIn(f'Post {expected}_OWN_COMPLETE_END', reader)
                if expected:
                    self.assertNotIn('Post 0_OWN_COMPLETE_END', reader)
                self.assertEqual(source['_queue_unread'], str(5 - read_count))
                self.assertTrue(all(worker.closed and not worker.pending for worker in workers))
                dashboard.clear_content_caches()
                return {'gesture': gesture, 'view':view, 'expected_selected': expected, 'width': width,
                        'extra_page_queries': store.cache_stats()['page_queries'] - stats['page_queries'],
                        'extra_decoded_rows': store.cache_stats()['decoded_rows'] - stats['decoded_rows']}

    def test_keyboard_read_on_leave_reuses_page_and_shows_the_next_own_body(self):
        self.exercise('keyboard')

    def test_sgr_click_read_on_leave_reuses_page_and_shows_the_next_own_body(self):
        self.exercise('click')

    def test_sgr_wheel_read_on_leave_does_not_mark_skipped_posts_read(self):
        self.exercise('wheel')


if __name__ == '__main__':
    unittest.main()
