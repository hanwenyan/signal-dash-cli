"""Exercise refresh badge reuse/fallback through the actual input/draw loop."""
from collections import deque
import contextlib
import curses
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore
from test_dashboard import GridWindow


class RefreshCountInputTests(unittest.TestCase):
    def exercise(self, failure='', unchanged=False, *, captures=None, width=180, same_membership=False,
                 warm_toggle_modes=False):
        workers, queries, processed = [], [], []
        sources = [{'id': f'feed-{number}', 'title': f'Feed {number}', 'type': 'rss',
                    'url': f'https://fixture.invalid/{number}/feed'} for number in range(5)]
        updates = {source['id']: dashboard.SourceRefresh(
            None if unchanged else dashboard.prepare_cache_items(source['id'], [
                {'title': f'Fresh {source["id"]}', 'body': f'OWN_NEW_{source["id"]}_COMPLETE_END',
                 'url': f'https://fixture.invalid/{source["id"]}/fresh', 'published': '2026-10-11T00:00:00Z'}]))
                   for source in sources}
        if same_membership:
            updates = {source['id']: dashboard.SourceRefresh(dashboard.prepare_cache_items(source['id'], [
                {'title':f'Old {source["id"]} {number}', 'body':f'OWN_NEW_{source["id"]}_{number}_END',
                 'url':f'https://fixture.invalid/{source["id"]}/{number}', 'published':'2026-10-11T00:00:00Z'}
                for number in range(20)])) for source in sources}

        class ReadyWorker:
            def __init__(self, concurrency=1, on_close=None, max_pending=None, *, daemon=True):
                self.pending, self.ready, self.closed = set(), deque(), False
                self.max_pending, self.on_close, self.polls = max_pending, on_close, 0
                self.threads = []
                workers.append(self)
            def submit(self, key, function, *values, **options):
                if self.closed or key in self.pending or len(self.pending) >= self.max_pending:
                    return False
                self.pending.add(key)
                self.ready.append(dashboard.WorkResult(key, updates[key[1]], ''))
                return True
            def poll(self, limit=None):
                self.polls += 1
                if self.polls == 1:
                    return []  # Render/count the last-good archive before updates arrive.
                result = []
                while self.ready and (limit is None or len(result) < limit):
                    row = self.ready.popleft()
                    self.pending.remove(row.key)
                    result.append(row)
                return result
            def close(self):
                if not self.closed:
                    self.closed = True
                    self.pending.clear()
                    self.ready.clear()
                    if self.on_close:
                        self.on_close()

        class PulseWindow(GridWindow):
            def __init__(self):
                super().__init__(width, 40)
                self.keys = 0
            def timeout(self, value): pass
            def keypad(self, value): pass
            def clearok(self, value): pass
            def refresh(self):
                if captures is not None:
                    captures.append([row.copy() for row in self.cells])
            def getch(self):
                self.keys += 1
                if self.keys > 30:
                    raise AssertionError('Refresh progress stalled during controlled input')
                return ord('q') if len(processed) == 5 else ord('f') if warm_toggle_modes else curses.KEY_RESIZE

        with tempfile.TemporaryDirectory() as directory, \
                contextlib.closing(dashboard.open_cache(Path(directory) / 'fixture.sqlite3')) as connection, \
                contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(dashboard.time, 'time', return_value=1791676800))
            stack.enter_context(mock.patch.object(dashboard.time, 'monotonic', return_value=100))
            for source in sources:
                dashboard.cache_items(connection, source['id'], [
                    {'title': f'Old {source["id"]} {number}', 'body': f'OWN_OLD_{source["id"]}_{number}_END',
                     'url': f'https://fixture.invalid/{source["id"]}/{number}', 'published': '2026-10-11T00:00:00Z'}
                    for number in range(20)], 30)
                dashboard.load_source_state(connection, source)
            with contextlib.closing(BodyStore(connection)) as bodies, \
                    contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
                original_count = store._count_values
                def count(restriction='', arguments=()):
                    queries.append(restriction)
                    targeted = len([query for query in queries if 'i.rowid IN' in query])
                    if ((failure == 'before' and targeted == 1) or
                            (failure == 'after' and targeted == 2)) and 'i.rowid IN' in restriction:
                        raise sqlite3.OperationalError('PRIVATE_COUNT_DETAILS')
                    return original_count(restriction, arguments)
                stack.enter_context(mock.patch.object(store, '_count_values', side_effect=count))
                if warm_toggle_modes:
                    for mode in (False,True,False):
                        store.set_include_filtered(mode)
                        store.counts()
                original_commit = dashboard.commit_source_refresh
                def commit(connection, source, update):
                    changed = original_commit(connection, source, update)
                    processed.append(source['id'])
                    return changed
                stack.enter_context(mock.patch.object(dashboard, 'commit_source_refresh', side_effect=commit))
                stack.enter_context(mock.patch.object(dashboard, 'BackgroundWorker', ReadyWorker))
                stack.enter_context(mock.patch.object(dashboard, 'InlineImage'))
                stack.enter_context(mock.patch.object(dashboard, 'clear_terminal_graphics'))
                stack.enter_context(mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')))
                stack.enter_context(mock.patch.object(curses, 'ACS_HLINE', 0, create=True))
                stack.enter_context(mock.patch.object(curses, 'ACS_VLINE', 0, create=True))
                for source in sources:
                    source['_items'] = store.rows(source_id=source['id'], raw=True)
                    source['_display_items'] = store.rows(source_id=source['id'])
                sources[:0] = [{'id': f'__{view}__', 'title': title, 'type': 'combined', 'view': view,
                                '_items': store.rows(view=view) if view != 'health' else []}
                               for view, title in dashboard.VIRTUAL_VIEWS]
                dashboard._run_ui(PulseWindow(), sources, connection, 'Controlled badge refresh', bodies, store)
                self.assertEqual(store.counts(), original_count())
                self.assertFalse(any(source.get('_error') for source in sources))
                self.assertEqual(processed, [f'feed-{number}' for number in range(5)])
                self.assertEqual(len(workers), 3)
                self.assertTrue(all(worker.closed for worker in workers))
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone(),
                                 (100 if unchanged or same_membership else 105,))
                for source in sources[len(dashboard.VIRTUAL_VIEWS):]:
                    own = store.rows(source_id=source['id'])[0]
                    self.assertEqual(dashboard.item_body(own),
                                     f'OWN_OLD_{source["id"]}_0_END' if unchanged else
                                     f'OWN_NEW_{source["id"]}_0_END' if same_membership else
                                     f'OWN_NEW_{source["id"]}_COMPLETE_END')
                dashboard.clear_content_caches()
        return queries

    def test_ready_refreshes_reuse_badges_during_keyboard_input_and_keep_own_bodies(self):
        queries = self.exercise()
        self.assertEqual(queries.count(''), 1)
        self.assertEqual(len([query for query in queries if 'i.rowid IN' in query]), 10)

    def test_failed_before_count_falls_back_without_rejecting_source_update(self):
        queries = self.exercise('before')
        self.assertEqual(queries.count(''), 2)

    def test_failed_after_count_falls_back_without_misreporting_committed_source(self):
        queries = self.exercise('after')
        self.assertEqual(queries.count(''), 2)

    def test_unchanged_sources_keep_warm_counts_without_targeted_recounts(self):
        queries = self.exercise(unchanged=True)
        self.assertEqual(queries, [''])

    def test_body_updates_keep_warm_badges_but_render_new_content_during_input(self):
        for width in (96,180):
            with self.subTest(width=width):
                captures = []
                queries = self.exercise(width=width,captures=captures,same_membership=True)
                self.assertEqual(queries,[''])
                frames = ['\n'.join(''.join(char for char,_ in row) for row in frame) for frame in captures]
                self.assertIn('OWN_OLD_feed-0_0_END',frames[0])
                self.assertIn('OWN_NEW_feed-0_0_END',frames[-1])
                self.assertNotIn('OWN_OLD_feed-0_0_END',frames[-1])


if __name__ == '__main__':
    unittest.main()
