"""Auto-read plus a ready refresh must not reload the outgoing Unread page."""
from collections import deque
import contextlib
import curses
import hashlib
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import dashboard
import test_queue_selection as selection_fixtures
from item_store import BodyStore
from test_dashboard import GridWindow


class NavigationRefreshTests(unittest.TestCase):
    def exercise(self, action='j', *, cache_pages=8, unchanged=False, extra_sources=0, release_notes=False):
        state = {'release': False, 'flagged': False, 'committed': False, 'readable': False,
                 'before_commit_keys': 0, 'after_commit_keys': 0, 'frames': []}
        workers = []
        allowed_ids = {'owned'}
        source = {'id': 'owned', 'title': 'Owned', 'type': 'rss', 'url': 'https://fixture.invalid/feed'}
        def post(index, version=0):
            value = {'title': f'Post {index}', 'url': f'https://fixture.invalid/{index}',
                     'published': '2026-10-11T00:00:00Z',
                     'body': f'OWN_POST_{index}_V{version}_COMPLETE_END', '_kind': 'feed'}
            if release_notes:
                value.update(_kind='release-note', _announcement_id='note-' + str(index),
                             _note_digest=hashlib.sha256(value['body'].encode()).hexdigest())
            return value
        update = dashboard.SourceRefresh(dashboard.prepare_cache_items('owned', [
            {'title': 'New arrival', 'url': 'https://fixture.invalid/new', 'published': '2026-10-11T00:01:00Z',
             'body': 'OWN_NEW_ARRIVAL_END', '_kind': 'feed'}, *[post(index, 1) for index in range(130)]]))
        if unchanged:
            update = dashboard.SourceRefresh(None)

        class ReadyRefreshWorker:
            def __init__(self, *args, on_close=None, max_pending=3, **kwargs):
                self.closed, self.pending, self.threads = False, set(), []
                self.max_pending, self.on_close = max_pending, on_close
            def submit(self, key, function, *args, **kwargs):
                if self.closed or key in self.pending or len(self.pending) >= self.max_pending:
                    return False
                if key[0] != 'refresh' or key[1] not in allowed_ids:
                    raise AssertionError('unexpected fixture source job')
                self.pending.add(key)
                return True
            def poll(self, limit=None):
                if not state['release'] or not self.pending:
                    return []
                keys = sorted(self.pending, key=lambda key: (key[1] != 'owned', key[1]))
                if limit is not None:
                    keys = keys[:limit]
                self.pending.difference_update(keys)
                return [dashboard.WorkResult(key, update if key[1] == 'owned' else dashboard.SourceRefresh(None), '')
                        for key in keys]
            def close(self):
                if not self.closed:
                    self.closed = True
                    self.pending.clear()
                    if self.on_close:
                        self.on_close()

        real_worker = dashboard.BackgroundWorker
        def worker_factory(*args, **kwargs):
            worker = ReadyRefreshWorker(*args, **kwargs) if not workers else real_worker(*args, **kwargs)
            workers.append(worker)
            return worker

        class PulseWindow(GridWindow):
            def __init__(self):
                super().__init__(180, 40)
                x = dashboard.pane_layout(180)[0] + 4
                commands = {
                    'j': [[ord('j')]],
                    'click': [[*map(ord, f'\x1b[<0;{x};5M')]],
                    'wheel': [[*map(ord, f'\x1b[<65;{x};3M\x1b[<0;{x};5M')]],
                    'back': [ord('G'), [ord('k')]],
                    'late-hide': [[ord('j')], [ord('x')]],
                }
                self.commands = deque([curses.KEY_RIGHT, *commands[action]])
                self.packet = deque()
                self.deadline = time.monotonic() + 5
                self.input_clock = None
            def timeout(self, value): pass
            def keypad(self, value): pass
            def clearok(self, value): pass
            def refresh(self): pass
            def getch(self):
                if time.monotonic() >= self.deadline:
                    raise AssertionError('controlled navigation/read preparation did not settle')
                if not state['readable']:
                    time.sleep(.002)
                    return -1
                if self.packet:
                    key = self.packet.popleft()
                    if not self.packet and not self.commands:
                        state['release'] = True
                        self.input_clock = time.perf_counter(), time.thread_time()
                    return key
                if self.commands:
                    command = self.commands.popleft()
                    if isinstance(command, int):
                        return command  # Warm the final page before testing backward navigation.
                    self.packet.extend(command)
                    return self.getch()
                if state['committed']:
                    state['turn_wall_ms'] = (time.perf_counter() - self.input_clock[0]) * 1000
                    state['turn_cpu_ms'] = (time.thread_time() - self.input_clock[1]) * 1000
                    return ord('q')
                return -1

        with tempfile.TemporaryDirectory() as directory, \
             contextlib.closing(dashboard.open_cache(Path(directory) / 'cache.sqlite3')) as connection, \
             contextlib.closing(BodyStore(connection)) as bodies, \
             contextlib.ExitStack() as stack:
            dashboard.cache_items(connection, 'owned', [post(index) for index in range(130)], 30)
            sources = [source]
            if release_notes:
                allowed_ids.add('peer')
                peer = {'id': 'peer', 'title': 'Peer', 'type': 'rss', 'url': 'https://fixture.invalid/peer'}
                dashboard.cache_items(connection, 'peer', [{**post(1), 'title': 'Unchanged peer'}], 30)
                sources.append(peer)
            for number in range(extra_sources):
                identity = f'extra-{number}'
                allowed_ids.add(identity)
                extra = {'id': identity, 'title': identity, 'type': 'rss',
                         'url': 'https://fixture.invalid/' + identity}
                count = (15000 - 130) // extra_sources + int(number < (15000 - 130) % extra_sources)
                dashboard.cache_items(connection, identity, [
                    {'title': f'Extra {number} {index}', 'url': f'https://fixture.invalid/extra/{number}/{index}',
                     'published': '2026-10-11T00:00:00Z', 'body': f'OWN_EXTRA_{number}_{index}_END', '_kind': 'feed'}
                    for index in range(count)], 30)
                sources.append(extra)
            with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
                store.max_pages = cache_pages
                source['_items'], source['_display_items'] = store.rows(source_id='owned', raw=True), store.rows(source_id='owned')
                virtual = sorted(dashboard.VIRTUAL_VIEWS, key=lambda pair: pair[0] != 'unread')
                sources[:0] = [{'id': '__'+view+'__', 'title': title, 'type': 'combined', 'view': view,
                                '_items': store.rows(view=view) if view != 'health' else []} for view, title in virtual]
                original_flag, original_commit = dashboard.set_item_flag, dashboard.commit_source_refresh
                original_keys, original_draw = store._page_keys, dashboard.draw
                def flag(*args, **kwargs):
                    result = original_flag(*args, **kwargs)
                    if args[3:] == ('read', True) and result:
                        state['flagged'] = True
                    return result
                def commit(*args, **kwargs):
                    result = original_commit(*args, **kwargs)
                    state['committed'] |= args[1]['id'] == 'owned'
                    return result
                def keys(query, *args, **kwargs):
                    if query.view == 'unread' and state['release'] and state['flagged']:
                        state['after_commit_keys' if state['committed'] else 'before_commit_keys'] += 1
                    return original_keys(query, *args, **kwargs)
                def draw(*args, **kwargs):
                    result = original_draw(*args, **kwargs)
                    state['readable'] = args[13].readable
                    if state['readable'] and args[3]:
                        current = args[3][args[4]]
                        state['frames'].append((current['title'], '\n'.join(line for line, _ in args[13].lines)))
                    return result
                for name, value in (('BackgroundWorker', worker_factory), ('set_item_flag', flag),
                                    ('commit_source_refresh', commit), ('draw', draw)):
                    stack.enter_context(mock.patch.object(dashboard, name, value))
                stack.enter_context(mock.patch.object(store, '_page_keys', keys))
                stack.enter_context(mock.patch.object(dashboard, 'InlineImage'))
                stack.enter_context(mock.patch.object(dashboard, 'clear_terminal_graphics'))
                stack.enter_context(mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')))
                for name in ('ACS_HLINE', 'ACS_VLINE'):
                    stack.enter_context(mock.patch.object(curses, name, 0, create=True))
                try:
                    dashboard._run_ui(PulseWindow(), sources, connection, 'Owned navigation refresh', bodies, store)
                finally:
                    for worker in workers:
                        worker.close()
                        for thread in worker.threads:
                            thread.join(2)
                    dashboard.clear_content_caches()
                self.assertTrue(all(worker.closed and not worker.pending and
                                    not any(thread.is_alive() for thread in worker.threads) for worker in workers))
                self.assertTrue(state['flagged'] and state['committed'],
                                (state['flagged'], state['committed'], [row[0] for row in state['frames']]))
                target = 128 if action == 'back' else 3 if action == 'wheel' else 2 if action == 'late-hide' else 1
                self.assertEqual(state['frames'][-1][0], f'Post {target}')
                version = 0 if unchanged else 1
                self.assertIn(f'OWN_POST_{target}_V{version}_COMPLETE_END', state['frames'][-1][1])
                if not unchanged:
                    self.assertNotIn(f'OWN_POST_{target}_V0_COMPLETE_END', state['frames'][-1][1])
                self.assertEqual(store.counts(), store._count_values())
                if unchanged and cache_pages:
                    self.assertEqual(state['after_commit_keys'], 0)
                elif action != 'wheel':
                    self.assertGreater(state['after_commit_keys'], 0)
                self.assertFalse(source.get('_error'))
                self.assertEqual(connection.execute("SELECT read FROM items WHERE json_extract(data,'$.title')=?",
                                                    (f'Post {target}',)).fetchone(), (0,))
                if release_notes:
                    self.assertEqual(connection.execute("SELECT read FROM items WHERE json_extract(data,'$.title')='Post 0'").fetchone(),
                                     (0,))  # The edited API note must reopen, not disappear as already read.
        return state

    def test_keyboard_auto_read_and_ready_refresh_do_not_reload_before_commit(self):
        state = self.exercise()
        self.assertEqual(state['before_commit_keys'], 0)

    def test_mouse_click_keeps_the_clicked_post_without_precommit_reload(self):
        self.assertEqual(self.exercise('click')['before_commit_keys'], 0)

    def test_mouse_wheel_keeps_the_requested_post_without_precommit_reload(self):
        self.assertEqual(self.exercise('wheel')['before_commit_keys'], 0)

    def test_backward_navigation_preserves_destination_after_a_new_front_post(self):
        self.assertEqual(self.exercise('back')['before_commit_keys'], 0)

    def test_disabled_page_cache_keeps_existing_fresh_selection_fallback(self):
        self.assertGreater(self.exercise(cache_pages=0)['before_commit_keys'], 0)

    def test_bookmark_does_not_survive_a_no_refresh_turn_and_later_hide(self):
        self.assertGreater(self.exercise('late-hide')['before_commit_keys'], 0)

    def test_unchanged_refresh_keeps_the_requested_own_body_without_precommit_reload(self):
        self.assertEqual(self.exercise(unchanged=True)['before_commit_keys'], 0)

    def test_edited_api_note_follows_its_new_revision_not_an_unchanged_old_peer(self):
        self.assertEqual(self.exercise(release_notes=True)['before_commit_keys'], 0)


class CachedItemTests(unittest.TestCase):
    setUp = selection_fixtures.QueueSelectionTests.setUp

    def no_sql(self, *args):
        return dashboard.sqlite3.SQLITE_DENY

    def test_cold_and_invalid_positions_never_query_or_load_a_page(self):
        rows = self.store.rows(view='unread')
        self.store.counts()
        self.connection.set_authorizer(self.no_sql)
        try:
            with mock.patch.object(self.store, 'page', side_effect=AssertionError('cold peek loaded a page')):
                for index in (0, 64, 999999, -1, True, False, None, 1.5, '1'):
                    self.assertIsNone(rows.cached_item(index))
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_warm_peek_returns_the_exact_member_without_sql_counts_or_body_reads(self):
        for mode in (False, True):
            self.store.set_include_filtered(mode)
            for rows in (self.store.rows(view='unread'), self.store.rows(view='today'),
                         self.store.rows(source_id='a'), self.store.rows(source_id='a', raw=True)):
                index = len(rows) // 2
                expected = rows[index]
                self.connection.set_authorizer(self.no_sql)
                try:
                    with mock.patch.object(self.store, 'page', side_effect=AssertionError('peek loaded a page')), \
                         mock.patch.object(self.store, 'counts', side_effect=AssertionError('peek recounted badges')):
                        self.assertIs(rows.cached_item(index), expected)
                        self.assertIsNone(rows.cached_item(999999))
                finally:
                    self.connection.set_authorizer(None)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_unacknowledged_writes_invalidate_old_metadata_without_a_query(self):
        rows = self.store.rows(view='unread')
        old = rows[0]
        with self.connection:
            self.connection.execute('UPDATE items SET hidden=1 WHERE source_id=? AND item_id=?',
                                    (old['_source_id'], old['_item_id']))
        self.connection.set_authorizer(self.no_sql)
        try:
            self.assertIsNone(rows.cached_item(0))
        finally:
            self.connection.set_authorizer(None)
        self.assertFalse(self.store._pages)

    def test_mode_clock_and_close_cannot_expose_stale_cached_rows(self):
        rows = self.store.rows(view='today')
        rows[0]
        self.store.set_include_filtered(True)
        self.assertIsNone(rows.cached_item(0))
        rows[0]
        self.store.tick(self.now + 48 * 3600)
        self.assertIsNone(rows.cached_item(0))
        self.store.close()
        with self.assertRaises(RuntimeError):
            rows.cached_item(0)


if __name__ == '__main__':
    unittest.main()
