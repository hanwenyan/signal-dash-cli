"""Cancellable cache-summary setup with owned data and the real controller."""
from collections import deque
from contextlib import ExitStack, closing
import curses
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

import item_cache
from cache_lease import CacheBusy, CacheLease
import cache_jobs
import dashboard
from item_store import BodyStore, item_body
from test_dashboard import GridWindow, TerminalHarness
import ui_writes


SOURCE = {'id': 'owned', 'title': 'Owned fixture', 'type': 'rss', 'url': 'https://fixture.invalid/feed'}
ORIGINAL = 'source_id,item_id,position,data,read,saved,hidden,updated_at'


def rows(count=3):
    return [{'title': f'POST_{index}', 'body': f'OWN_{index}_COMPLETE_END',
             'url': f'https://fixture.invalid/{index}', '_kind': 'feed'} for index in range(count)]


def outdated(connection):
    with connection:
        connection.execute('UPDATE items SET summary=NULL,summary_version=0,queue_version=0')


class RepairCancellationTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        dashboard.cache_items(self.connection, SOURCE['id'], rows(), 30)
        outdated(self.connection)

    def state(self):
        return self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()

    def test_cancelled_entry_does_not_read_or_write_rows(self):
        statements, before = [], self.state()
        def cancel(): raise InterruptedError('owned cancellation')
        self.connection.set_trace_callback(statements.append)
        try:
            with self.assertRaises(InterruptedError):
                dashboard.ensure_item_summaries(self.connection, SOURCE['id'], check=cancel)
        finally:
            self.connection.set_trace_callback(None)
        self.assertFalse(statements)
        self.assertEqual(self.state(), before)

    def test_mid_source_cancel_rolls_back_earlier_derived_updates(self):
        before, changes = self.state(), self.connection.total_changes
        def cancel():
            if self.connection.total_changes > changes:
                raise InterruptedError('owned mid-source cancellation')
        with self.assertRaises(InterruptedError):
            dashboard.ensure_item_summaries(self.connection, SOURCE['id'], check=cancel)
        self.assertEqual(self.state(), before)
        self.assertFalse(self.connection.in_transaction)

    def test_cancel_at_final_checkpoint_prevents_commit_and_retry_completes(self):
        before, calls = self.state(), []
        def cancel():
            calls.append(True)
            if len(calls) == len(rows()) + 2:
                raise InterruptedError('owned pre-commit cancellation')
        with self.assertRaises(InterruptedError):
            dashboard.ensure_item_summaries(self.connection, SOURCE['id'], check=cancel)
        self.assertEqual(self.state(), before)
        dashboard.ensure_item_summaries(self.connection, SOURCE['id'], check=lambda: None)
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items WHERE summary IS NULL').fetchone()[0], 0)
        self.assertEqual(self.connection.execute(f'SELECT {ORIGINAL} FROM items ORDER BY source_id,item_id').fetchall(),
                         [tuple(row[:8]) for row in before])

    def test_warm_repair_keeps_zero_body_reads_and_zero_writes_with_cancellation(self):
        dashboard.ensure_item_summaries(self.connection, SOURCE['id'])
        before, changes, checks = self.state(), self.connection.total_changes, []
        def authorize(action, table, field, *_):
            if table == 'items' and (action == sqlite3.SQLITE_UPDATE or action == sqlite3.SQLITE_READ and field == 'data'):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            dashboard.ensure_item_summaries(self.connection, SOURCE['id'], check=lambda: checks.append(True))
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.connection.total_changes, changes)
        self.assertTrue(checks)


class StartupRepairTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='signal-dash-startup-repair-')
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(dashboard.clear_content_caches)
        self.path = Path(self.directory.name) / 'owned.sqlite3'
        self.owner = threading.get_ident()
        with closing(dashboard.open_cache(self.path)) as connection:
            dashboard.cache_items(connection, SOURCE['id'], rows(), 30)
            dashboard.cache_items(connection, 'other', rows(2), 30)
            with connection:
                connection.execute('UPDATE items SET read=(position=0),saved=(position=1),hidden=(position=2)')
            outdated(connection)
        self.before = self.state()

    def state(self):
        with closing(sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True)) as connection:
            return (connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall(),
                    connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall())

    def launch(self, *, hold=False, sql=False, fail=False, scripted=False, keys=None, inspect=None, sources=None):
        entered, released = threading.Event(), threading.Event()
        actual_repair, actual_worker = dashboard.ensure_item_summaries, dashboard.BackgroundWorker
        writers, workers, repairs, frames = [], [], [], []
        started = time.monotonic()
        commands = deque(keys if keys is not None else [ord('q')])
        test = self

        def repair(connection, identity, **kwargs):
            test.assertNotEqual(threading.get_ident(), test.owner, 'summary repair blocked the input owner')
            repairs.append(identity)
            entered.set()
            if sql:
                connection.execute('WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM n WHERE x<100000000) SELECT SUM(x) FROM n').fetchone()
            if hold:
                while not released.wait(.002): kwargs['check']()
            if fail: raise ValueError('PRIVATE_REPAIR_DIAGNOSTIC')
            return actual_repair(connection, identity, **kwargs)

        def worker(*args, **kwargs):
            value = actual_worker(*args, **kwargs)
            workers.append(value)
            return value

        class Window(GridWindow):
            def timeout(self, *_): pass
            def keypad(self, *_): pass
            def clearok(self, *_): pass
            def refresh(self):
                frames.append('\n'.join(self.line(index) for index in range(self.height)))
            def getch(self):
                test.assertLess(time.monotonic() - started, 4, 'quit waited for an unfinished startup repair')
                if entered.is_set() and (not fail or writers[0].fatal) and commands:
                    return commands.popleft()
                time.sleep(.001)
                return -1

        def wrapper(function, current, connection, status, bodies, queues, checkpoints, sidebar, restart, writes):
            test.assertIs(function, dashboard.run_ui)
            test.assertIsNotNone(writes)
            writers.append(writes)
            if inspect is not None: inspect(writes, current, queues, entered, released)
            if scripted:
                dashboard._run_ui(Window(180, 24), current, connection, status, bodies, queues,
                                  checkpoints, sidebar, restart, writes)
            else:
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    writes.poll()
                    with writes.frame() as frame:
                        if frame.ready:
                            item = list(queues.rows(source_id=SOURCE['id']))[0]
                            test.assertEqual(item_body(item), 'OWN_0_COMPLETE_END')
                            return
                    time.sleep(.001)
                test.fail('complete startup repair never published its first snapshot')

        schedule = mock.Mock()
        schedule.submit_due.return_value = 0
        try:
            with ExitStack() as stack:
                stack.enter_context(mock.patch.object(item_cache, 'ensure_item_summaries', repair))
                for name, value in (('ensure_item_summaries', repair), ('BackgroundWorker', worker),
                                    ('RefreshSchedule', lambda *a, **kw: schedule), ('clear_terminal_graphics', lambda: None),
                                    ('InlineImage', mock.Mock), ('fetch_url', mock.Mock(side_effect=AssertionError('network forbidden'))),
                                    ('load_gmail', mock.Mock(side_effect=AssertionError('mail forbidden')))):
                    stack.enter_context(mock.patch.object(dashboard, name, value))
                stack.enter_context(mock.patch.object(dashboard.curses, 'wrapper', wrapper))
                for name in ('ACS_HLINE', 'ACS_VLINE'):
                    stack.enter_context(mock.patch.object(curses, name, 0, create=True))
                dashboard.run_cached_ui(sources or [dict(SOURCE)], self.path)
        finally:
            released.set()
            for writes in writers: self.assertTrue(writes.close(2))
            for worker_value in workers:
                worker_value.close()
                for thread in worker_value.threads: thread.join(2)
        self.assertTrue(all(writer.writer.stopped.is_set() and writer.writer.connection_closed.is_set() for writer in writers))
        self.assertTrue(all(not thread.is_alive() for value in workers for thread in value.threads))
        with CacheLease(self.path): pass
        return repairs, frames, writers, time.monotonic() - started

    def test_cached_ui_repairs_legacy_summaries_on_the_writer_before_publishing(self):
        repairs, _, writers, _ = self.launch()
        self.assertEqual(repairs, [SOURCE['id']])
        self.assertIsNotNone(writers[0].state)
        after = self.state()
        self.assertEqual([row[:8] for row in after[0]], [row[:8] for row in self.before[0]])
        self.assertEqual(after[1], self.before[1])
        self.assertEqual([row for row in after[0] if row[0] == 'other'], [row for row in self.before[0] if row[0] == 'other'])
        self.assertTrue(all(row[8] is not None for row in after[0] if row[0] == SOURCE['id']))

    def test_quit_cancels_held_repair_even_after_a_buffered_arrow(self):
        repairs, frames, writers, elapsed = self.launch(hold=True, scripted=True, keys=[curses.KEY_RIGHT, ord('q')])
        self.assertEqual(repairs, [SOURCE['id']])
        self.assertLess(elapsed, 1.5)
        self.assertTrue(frames)
        self.assertTrue(any('Updating cached views' in frame for frame in frames))
        self.assertFalse(any('OWN_0_COMPLETE_END' in frame or 'POST_0' in frame for frame in frames))
        self.assertIsNone(writers[0].state)
        self.assertEqual(self.state(), self.before)

    def test_quit_interrupts_sql_on_the_initializing_connection(self):
        _, _, writers, elapsed = self.launch(sql=True, scripted=True)
        self.assertLess(elapsed, 1.5)
        self.assertIsNone(writers[0].state)
        self.assertEqual(self.state(), self.before)

    def test_failed_repair_closes_writer_shows_safe_copy_and_can_retry(self):
        _, frames, writers, _ = self.launch(fail=True, scripted=True)
        self.assertTrue(writers[0].fatal)
        self.assertFalse(any('PRIVATE_REPAIR_DIAGNOSTIC' in frame for frame in frames))
        self.assertTrue(any('Cache writer' in frame for frame in frames))
        self.assertEqual(self.state(), self.before)
        self.launch()
        self.assertEqual([row[:8] for row in self.state()[0]], [row[:8] for row in self.before[0]])

    def test_source_set_is_frozen_and_no_combined_descriptor_is_repaired(self):
        second = {**SOURCE, 'id': 'other', 'title': 'Other fixture'}
        def mutate(writes, current, queues, entered, released):
            self.assertTrue(entered.wait(1))
            second['id'] = 'changed-after-start'
            released.set()
        repairs, _, _, _ = self.launch(hold=True, sources=[dict(SOURCE), second], inspect=mutate)
        self.assertEqual(repairs, ['owned', 'other'])

    def test_private_memory_fallback_keeps_its_synchronous_summary_path(self):
        connection = dashboard.open_cache(':memory:')
        dashboard.cache_items(connection, SOURCE['id'], rows(), 30)
        outdated(connection)
        native = dashboard.ensure_item_summaries
        seen = []
        def repair(*args, **kwargs):
            seen.append(threading.get_ident())
            return native(*args, **kwargs)
        def inspect(function, current, cache, status, bodies, queues, checkpoints, sidebar, restart, writes):
            self.assertIsNone(queues)
            self.assertIsNone(writes)
            actual = next(source for source in current if source['id'] == SOURCE['id'])['_items']
            self.assertEqual(item_body(actual[0]), 'OWN_0_COMPLETE_END')
        try:
            with mock.patch.object(dashboard, 'open_cache', return_value=connection), \
                 mock.patch.object(dashboard, 'ensure_item_summaries', repair), \
                 mock.patch.object(item_cache, 'ensure_item_summaries', repair), \
                 mock.patch.object(dashboard.curses, 'wrapper', inspect), \
                 mock.patch.object(ui_writes, 'Writes', side_effect=AssertionError('writer for private memory cache')):
                dashboard.run_cached_ui([dict(SOURCE)], self.path)
        finally:
            connection.close()
        self.assertEqual(seen, [self.owner])

    def test_query_only_disk_fallback_does_not_start_a_writer(self):
        with closing(dashboard.open_cache(self.path)) as connection:
            dashboard.ensure_item_summaries(connection, SOURCE['id'])
        before = self.state()
        connection = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True)
        connection.execute('PRAGMA query_only=ON')
        def inspect(function, current, cache, status, bodies, queues, checkpoints, sidebar, restart, writes):
            self.assertIsNotNone(queues)
            self.assertIsNone(writes)
            self.assertEqual(item_body(list(queues.rows(source_id=SOURCE['id']))[0]), 'OWN_0_COMPLETE_END')
        try:
            with mock.patch.object(dashboard, 'open_cache', return_value=connection), \
                 mock.patch.object(dashboard.cache_backend, 'Checkpoints', return_value=None), \
                 mock.patch.object(dashboard.curses, 'wrapper', inspect), \
                 mock.patch.object(ui_writes, 'Writes', side_effect=AssertionError('writer for query-only cache')):
                dashboard.run_cached_ui([dict(SOURCE)], self.path)
        finally:
            connection.close()
        self.assertEqual(self.state(), before)

    def test_still_running_prepare_retains_the_lease_after_zero_timeout_close(self):
        entered, released = threading.Event(), threading.Event()
        with closing(dashboard.open_cache(self.path)) as connection, closing(BodyStore(connection)) as bodies, \
             closing(dashboard.make_queue_store(connection, [SOURCE], bodies, repair=False)) as store:
            catalog = cache_jobs.Catalog.freeze([SOURCE], store.settings, dashboard.filter_values)
            helpers = cache_jobs.Helpers(dashboard.commit_source_refresh, dashboard.SourceRefresh,
                                         dashboard.record_source_error, dashboard.load_source_state)
            def prepare(cache, check):
                entered.set()
                if not released.wait(2): raise AssertionError('owned preparation not released')
                check()
            with CacheLease(self.path) as lease:
                writes = ui_writes.Writes(self.path, catalog, helpers, store, [dict(SOURCE)],
                                         cache_jobs.View(False, store.cutoff), pin=lease.pin(), prepare=prepare)
                self.assertTrue(entered.wait(1))
            try:
                self.assertFalse(writes.close(0))
                with self.assertRaises(CacheBusy):
                    with CacheLease(self.path): pass
                self.assertFalse(writes.writer.connection_closed.is_set())
                self.assertIsNone(writes.state)
            finally:
                released.set()
                self.assertTrue(writes.close(2))
            with CacheLease(self.path): pass
        self.assertEqual(self.state(), self.before)

    def test_invalid_prepare_releases_unadmitted_pin_without_starting_a_writer(self):
        with closing(dashboard.open_cache(self.path)) as connection, closing(BodyStore(connection)) as bodies, \
             closing(dashboard.make_queue_store(connection, [SOURCE], bodies, repair=False)) as store:
            catalog = cache_jobs.Catalog.freeze([SOURCE], store.settings, dashboard.filter_values)
            helpers = cache_jobs.Helpers(dashboard.commit_source_refresh, dashboard.SourceRefresh,
                                         dashboard.record_source_error, dashboard.load_source_state)
            pin = mock.Mock()
            with mock.patch.object(ui_writes, 'SerialWrites') as writer:
                with self.assertRaises(ValueError):
                    ui_writes.Writes(self.path, catalog, helpers, store, [dict(SOURCE)],
                                     cache_jobs.View(False, store.cutoff), pin=pin, prepare=object())
            pin.close.assert_called_once_with()
            writer.assert_not_called()


class StartupRepairTerminalTests(unittest.TestCase):
    def test_real_terminal_accepts_arrow_then_quit_during_initial_repair(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-repair-terminal-') as directory:
            path = Path(directory)
            cache, config = path / 'owned.sqlite3', path / 'owned.toml'
            config.write_text('[[sources]]\nid="owned"\ntitle="Owned fixture"\ntype="rss"\nurl="https://fixture.invalid/feed"\nrefresh_minutes=360\n')
            with closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, SOURCE['id'], rows(), 30)
                outdated(connection)
                before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            bootstrap = (
                'import dashboard,item_cache,threading,time,json,ui_writes\n'
                'writers=[]\n'
                'native=ui_writes.Writes\n'
                'def writer(*args,**kwargs):\n'
                '    value=native(*args,**kwargs)\n    writers.append(value)\n    return value\n'
                'def repair(connection,identity,*,check):\n'
                '    deadline=time.monotonic()+5\n'
                '    while time.monotonic()<deadline:\n        check()\n        time.sleep(.002)\n'
                '    raise RuntimeError("owned terminal repair was not cancelled")\n'
                'ui_writes.Writes=writer\n'
                'dashboard.ensure_item_summaries=item_cache.ensure_item_summaries=repair\n'
                'dashboard.RefreshSchedule.submit_due=lambda *args:0\n'
                'dashboard.main()\n'
                'print("REPAIR_TERMINAL_EXIT="+json.dumps([not value.writer.thread.is_alive() and '
                'value.writer.connection_closed.is_set() and value.state is None for value in writers]),flush=True)\n'
            )
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Updating cached views')
                started = time.monotonic()
                terminal.write(b'\x1b[Cq')
                terminal.read_until(b'REPAIR_TERMINAL_EXIT=', timeout=2)
                self.assertEqual(terminal.wait(), 0)
                self.assertLess(time.monotonic() - started, 1.5)
                self.assertNotIn(b'ResourceWarning', terminal.output)
                report = terminal.output.split(b'REPAIR_TERMINAL_EXIT=', 1)[1].splitlines()[0]
                self.assertEqual(json.loads(report), [True])
            with closing(sqlite3.connect(cache)) as connection:
                self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)
            with CacheLease(cache): pass


if __name__ == '__main__':
    unittest.main()
