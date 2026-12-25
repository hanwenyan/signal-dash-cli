"""Both filter modes come from the same immutable, committed count packet."""
from contextlib import ExitStack, closing
import curses
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

import cache_jobs
from cache_lease import CacheLease
import dashboard
import flag_writes
from item_store import BodyStore
import queue_handoff
import queue_store
import test_cache_jobs as fixtures
import ui_writes
from test_dashboard import GridWindow


def post(title, body=None):
    return {'title': title, 'url': 'https://fixture.invalid/'+title,
            'body': body or 'OWN_'+title+'_COMPLETE_END'}


class ViewFixture(unittest.TestCase):
    journal = 'WAL'

    def setUp(self):
        self.stack = self.enterContext(ExitStack())
        directory = self.stack.enter_context(tempfile.TemporaryDirectory(prefix='signal-dash-view-reads-'))
        self.path = Path(directory)/'owned.sqlite3'
        self.lease = self.stack.enter_context(CacheLease(self.path))
        self.connection = self.stack.enter_context(closing(dashboard.open_cache(self.path)))
        self.assertEqual(self.connection.execute('PRAGMA journal_mode='+self.journal).fetchone()[0], self.journal.lower())
        self.sources = [{'id': 'a', 'title': 'Owned', 'type': 'rss',
                         'exclude_title_terms': '["noise"]'},
                        {'id': 'b', 'title': 'Other', 'type': 'rss'}]
        dashboard.cache_items(self.connection, 'a', [post('First'), post('noise')], 30)
        dashboard.cache_items(self.connection, 'b', [post(f'Other-{index}') for index in range(10)], 30)
        self.bodies = self.stack.enter_context(closing(BodyStore(self.connection)))
        self.store = self.stack.enter_context(closing(dashboard.make_queue_store(self.connection, self.sources, self.bodies)))
        self.catalog = cache_jobs.Catalog.freeze(self.sources, self.store.settings, dashboard.filter_values)
        self.started, self.release = threading.Event(), threading.Event()
        self.hold = False

        def commit(connection, source, update):
            changed = dashboard.commit_source_refresh(connection, source, update)
            if self.hold:
                self.started.set()
                if not self.release.wait(3):
                    raise AssertionError('owned refresh fixture was not released')
            return changed

        helpers = cache_jobs.Helpers(commit, dashboard.SourceRefresh, dashboard.record_source_error,
                                     dashboard.load_source_state)
        self.writes = ui_writes.Writes(self.path, self.catalog, helpers, self.store, self.sources,
                                      cache_jobs.View(False, 0), pin=self.lease.pin())
        self.addCleanup(dashboard.clear_content_caches)
        self.stack.callback(self.close)
        self.drain()
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready)
            self.assertEqual(len(self.store.rows(source_id='a')), 1)

    def close(self):
        self.release.set()
        self.assertTrue(self.writes.close(2))

    def drain(self):
        events = []
        deadline = time.monotonic()+2
        while self.writes.pending and time.monotonic() < deadline:
            events.extend(self.writes.poll())
            if self.writes.pending:
                self.writes.wait(.002)
        self.assertFalse(self.writes.pending, 'owned writes did not settle')
        return events

    def refresh_held(self):
        self.hold = True
        update = dashboard.SourceRefresh(dashboard.prepare_cache_items('a', [
            post('First', 'NEW_FIRST_COMPLETE_END'), post('noise'), post('Third')]))
        self.assertTrue(self.writes.submit(cache_jobs.Refresh.freeze('a', update), user=False))
        self.assertTrue(self.started.wait(1))

    def ready_view(self, include_filtered, deadline=.35):
        self.writes.want(include_filtered, 0)
        until = time.monotonic()+deadline
        while time.monotonic() < until:
            self.writes.poll()
            with self.writes.frame() as frame:
                if frame.ready:
                    rows = self.store.rows(source_id='a')
                    return [(row['title'], dashboard.item_body(row)) for row in rows]
            self.assertFalse(self.connection.in_transaction)
            self.writes.wait(.002)
        self.fail('view change waited behind an uncommitted background refresh')


class ConcurrentViewTests(ViewFixture):
    def test_filter_view_is_ready_before_the_running_background_refresh_commits(self):
        mark = self.writes.state.queue.mark
        self.refresh_held()
        self.assertEqual(self.ready_view(True), [
            ('First', 'OWN_First_COMPLETE_END'), ('noise', 'OWN_noise_COMPLETE_END')])
        self.assertFalse(self.release.is_set())
        self.assertEqual(self.writes.state.queue.mark, mark)
        self.assertTrue(self.writes.source_pending('a'))
        self.assertFalse(self.writes.user_pending)
        self.assertFalse(self.connection.in_transaction)
        self.release.set()
        events = self.drain()
        self.assertTrue(any(event.accepted and event.effect.kind == 'refresh' for event in events))
        self.assertEqual(self.ready_view(True), [
            ('First', 'NEW_FIRST_COMPLETE_END'), ('noise', 'OWN_noise_COMPLETE_END'),
            ('Third', 'OWN_Third_COMPLETE_END')])

    def test_mode_switch_does_not_queue_an_observation_or_query_counts(self):
        original_mark = self.writes.state.queue.mark
        with mock.patch.object(queue_store, 'count_values', side_effect=AssertionError('foreground recount')):
            for mode in (True, False, True, False):
                self.writes.want(mode, 0)
                self.assertFalse(self.writes.pending)
                self.assertIsNone(self.writes._observe)
                with self.writes.frame() as frame:
                    self.assertTrue(frame.ready)
                    self.assertEqual(len(self.store.rows(source_id='a')), 2 if mode else 1)
                self.assertEqual(self.writes.state.queue.mark, original_mark)

    def test_pending_save_is_not_acknowledged_by_a_local_mode_switch(self):
        with self.writes.frame():
            item = self.store.rows(source_id='a')[0]
            command = flag_writes.freeze('a', item, 'saved', True, dashboard.item_id)
        self.refresh_held()
        self.assertTrue(self.writes.submit(command))
        self.assertEqual(len(self.ready_view(True)), 2)
        self.assertTrue(self.writes.user_pending)
        self.assertEqual(item['_saved'], '0')
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone()[0], 0)
        self.release.set()
        events = self.drain()
        self.assertEqual(sum(event.accepted and event.effect.kind == 'flag' for event in events), 1)
        self.ready_view(True)
        with self.writes.frame():
            self.assertEqual(self.store.rows(source_id='a')[0]['_saved'], '1')


class ControllerViewTests(ViewFixture):
    def exercise(self, width):
        for source in self.sources:
            source['_items'] = self.store.rows(source_id=source['id'], raw=True)
            source['_display_items'] = self.store.rows(source_id=source['id'])
        physical = self.sources[0]
        dashboard.add_combined_views(self.sources, self.store)
        self.sources[:] = [physical, *(source for source in self.sources if source is not physical)]
        workers, captured = [], []
        phase = [0]
        ready = [False]
        original_draw, original_worker = dashboard.draw, dashboard.BackgroundWorker
        case = self
        deadline = time.monotonic()+3

        class Window(GridWindow):
            def timeout(window, value): pass
            def keypad(window, value): pass
            def clearok(window, value): pass
            def refresh(window):
                case.assertFalse(case.connection.in_transaction)
            def getch(window):
                case.assertFalse(case.connection.in_transaction)
                if time.monotonic() > deadline:
                    raise AssertionError('owned filter controller did not finish')
                if phase[0] == 0 and ready[0]:
                    phase[0] = 1
                    case.refresh_held()
                    return ord('f')
                if phase[0] == 1 and captured:
                    phase[0] = 2
                    return curses.KEY_RIGHT
                if phase[0] == 2 and len(captured) > 1:
                    phase[0] = 3
                    case.release.set()
                    return ord('q')
                time.sleep(.001)
                return -1

        def draw(*args, **kwargs):
            value = original_draw(*args, **kwargs)
            ready[0] = args[13].readable
            if phase[0] < 3 and args[12] and len(args[3]) == 2 and ready[0]:
                frame = tuple(''.join(character for character, _ in row) for row in args[0].cells)
                self.assertIn('OWN_First_COMPLETE_END', '\n'.join(frame))
                self.assertNotIn('NEW_FIRST_COMPLETE_END', '\n'.join(frame))
                self.assertFalse(self.release.is_set())
                if not captured or args[7] == 'items':
                    captured.append((args[7], frame))
            return value

        def worker(*args, **kwargs):
            owner = original_worker(*args, **kwargs)
            workers.append(owner)
            return owner

        schedule = dashboard.RefreshSchedule(self.sources, fetch=dashboard.refresh_write_source)
        schedule.submit_due = lambda *_: 0
        with ExitStack() as stack:
            for name, value in (('draw', draw), ('BackgroundWorker', worker),
                                ('RefreshSchedule', lambda *_args, **_kwargs: schedule),
                                ('set_terminal_mouse', lambda *_: None), ('clear_terminal_graphics', lambda: None),
                                ('fetch_url', mock.Mock(side_effect=AssertionError('network forbidden')))):
                stack.enter_context(mock.patch.object(dashboard, name, value))
            for name in ('ACS_HLINE', 'ACS_VLINE'):
                stack.enter_context(mock.patch.object(curses, name, 0, create=True))
            try:
                dashboard._run_ui(Window(width, 24), self.sources, self.connection, 'Owned view fixture',
                                  self.bodies, self.store, writes=self.writes)
            finally:
                self.release.set()
                self.assertTrue(self.writes.close(2))
                for owner in workers:
                    owner.close()
                    for thread in owner.threads: thread.join(1)
        self.assertEqual([focus for focus, _ in captured], ['sources', 'items'])
        self.assertTrue(all(owner.closed and not any(thread.is_alive() for thread in owner.threads) for owner in workers))
        self.captured = captured

    def test_filter_and_right_arrow_work_before_refresh_commit_at_180_columns(self):
        self.exercise(180)

    def test_filter_and_right_arrow_work_before_refresh_commit_at_96_columns(self):
        self.exercise(96)




class RollbackFilterTests(ConcurrentViewTests):
    journal = 'DELETE'


class SnapshotPairTests(unittest.TestCase):
    def fixture(self):
        case = fixtures.CacheJobTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def assert_modes(self, case, snapshot):
        for mode in (False, True):
            wanted = queue_handoff.Scope(snapshot.scope.settings, mode, snapshot.scope.cutoff)
            selected = snapshot.for_scope(wanted)
            self.assertIsNotNone(selected)
            self.assertEqual(selected.mark, snapshot.mark)
            self.assertEqual(selected.count_values(), queue_store.count_values(case.connection,
                wanted.settings, wanted.cutoff, include_filtered=mode))
            self.assertEqual(selected.boundary, queue_handoff._next_boundary(case.connection, wanted))

    def test_both_modes_match_full_oracles_across_flag_deltas_and_duplicate_peers(self):
        case = self.fixture()
        shared = 'https://fixture.invalid/shared'
        dashboard.cache_items(case.connection, 'a', [fixtures.post('Filtered', url=shared, author='configured'),
                                                    fixtures.post('Independent')], 30)
        dashboard.cache_items(case.connection, 'b', [fixtures.post('Company raises $2B', url=shared)], 30)
        target = dashboard.cached_items(case.connection, 'a')[0]
        writer = case.writer()
        self.assert_modes(case, case.run_job(writer, 'initial', None).state.queue)
        for number, (flag, value) in enumerate((('saved', True), ('read', True), ('hidden', True),
                                                ('hidden', False), ('saved', False), ('read', False))):
            command = flag_writes.freeze('a', target, flag, value, dashboard.item_id)
            result = case.run_job(writer, number, command)
            self.assertTrue(result.value.applied.value)
            self.assert_modes(case, result.state.queue)

    def test_source_proof_metadata_changes_and_author_preferences_keep_both_modes_correct(self):
        case = self.fixture()
        writer = case.writer()
        self.assert_modes(case, case.run_job(writer, 'initial', None).state.queue)
        rows = dashboard.cached_items(case.connection, 'a')
        for number, incoming in enumerate((
                [{**row, 'body': 'NEW_OWN_COMPLETE_END'} for row in rows],
                [fixtures.post('Added'), fixtures.post('Changed', author='configured')])):
            result = case.run_job(writer, number, case.command('a', incoming))
            self.assert_modes(case, result.state.queue)
        result = case.run_job(writer, 'mute', cache_jobs.Author('a', 'person', True))
        self.assert_modes(case, result.state.queue)

    def test_paired_query_and_forecast_bind_quoted_groups_and_never_read_originals(self):
        case = self.fixture()
        settings = (replace(case.settings[0], group="topic'?", titles=('First',)), *case.settings[1:])
        def authorize(action, table, column, *_):
            return (sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items'
                    and column in {'data', 'summary'} else sqlite3.SQLITE_OK)
        case.connection.set_authorizer(authorize)
        try:
            for mode in (False, True):
                first, second = queue_store.count_values(case.connection, settings, 0, include_filtered=mode, both=True)
                self.assertEqual(first, queue_store.count_values(case.connection, settings, 0, include_filtered=mode))
                self.assertEqual(second, queue_store.count_values(case.connection, settings, 0, include_filtered=not mode))
                scope = queue_handoff.Scope(settings, mode, 0)
                pair = queue_handoff._next_boundary(case.connection, scope, both=True)
                self.assertEqual(pair, (queue_handoff._next_boundary(case.connection, scope),
                    queue_handoff._next_boundary(case.connection, replace(scope, include_filtered=not mode))))
        finally:
            case.connection.set_authorizer(None)

    def test_alternate_expiry_backward_clock_and_policy_change_never_reuse_stale_counts(self):
        mark = queue_handoff.Mark('a'*32, 0, 0, 0)
        scope = queue_handoff.Scope((), False, 0)
        empty = ((), ())
        packet = queue_handoff.Snapshot(mark, scope, empty, queue_handoff.Boundary(10, False),
            alternate_counts=empty, alternate_boundary=queue_handoff.Boundary(5, True))
        self.assertIsNotNone(packet.for_scope(replace(scope, include_filtered=True, cutoff=5)))
        self.assertIsNone(packet.for_scope(replace(scope, include_filtered=True, cutoff=6)))
        self.assertIsNone(packet.for_scope(replace(scope, include_filtered=True, cutoff=-1)))
        self.assertIsNotNone(packet.for_scope(replace(scope, cutoff=6)))
        policy = queue_store.SourcePolicy('other', 0, False, False, (), (), ())
        self.assertIsNone(packet.for_scope(replace(scope, settings=(policy,), include_filtered=True)))
        with self.assertRaises(FrozenInstanceError): packet.alternate_counts = None
        with self.assertRaises(ValueError): replace(packet, alternate_counts=[])
        with self.assertRaises(ValueError): replace(packet, alternate_counts=None)
        self.assertIsNone(replace(packet, alternate_counts=None, alternate_boundary=None).for_scope(
            replace(scope, include_filtered=True)))

    def test_paired_forecasts_preserve_native_fractional_timestamp_precision(self):
        case = self.fixture()
        published = '2026-10-16T00:00:00.123456Z'
        dashboard.cache_items(case.connection, 'b', [fixtures.post('Fractional', published=published)], 30)
        scope = queue_handoff.Scope(case.settings, False, 0)
        expected = queue_handoff._next_boundary(case.connection, scope)
        self.assertEqual(expected.cutoff, dashboard.timestamp_seconds(published))
        self.assertEqual(queue_handoff._next_boundary(case.connection, scope, both=True), (expected, expected))


if __name__ == '__main__':
    unittest.main()
