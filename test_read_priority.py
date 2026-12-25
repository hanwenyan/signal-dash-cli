"""Foreground read cooperation must be bounded, owned and exception-safe."""
from contextlib import closing
from dataclasses import replace
import gc
import sqlite3
import threading
import unittest
from unittest import mock
import weakref

import dashboard
import queue_handoff
import read_priority
import reader_work
import source_transport
import test_queue_handoff as frame_fixtures
import test_ui_writes as controller_fixtures


class PriorityContracts(unittest.TestCase):
    def tearDown(self):
        self.assertTrue(read_priority._idle.is_set())
        self.assertEqual(read_priority._active, 0)

    def worker(self, function):
        errors = []
        def call():
            try:
                function()
            except BaseException as error:
                errors.append(error)
        thread = threading.Thread(target=call)
        thread.start()
        thread.join(2)
        self.assertFalse(thread.is_alive(), 'owned checkpoint did not return')
        if errors:
            raise errors[0]

    def test_idle_worker_never_waits(self):
        with mock.patch.object(read_priority._idle, 'wait', side_effect=AssertionError('idle wait')):
            self.worker(read_priority.checkpoint)

    def test_short_reader_bursts_do_not_visit_priority_or_add_per_line_waits(self):
        job = reader_work.BodyJob(width=40, body='OWN_END')
        with mock.patch.object(reader_work.time, 'monotonic', return_value=0), \
             mock.patch.object(read_priority, 'checkpoint', side_effect=AssertionError('short burst guard')):
            check = reader_work._ReaderCheck(job)
            for _ in range(100):
                check()

    def test_closed_turns_are_not_retained_by_global_coordination(self):
        for _ in range(1000):
            turn = read_priority.Turn()
            turn.close()
        reference = weakref.ref(turn)
        del turn
        gc.collect()
        self.assertIsNone(reference())
        self.assertEqual(read_priority._active, 0)

    def test_read_owner_never_waits_for_its_own_turn(self):
        with closing(read_priority.Turn()), mock.patch.object(read_priority._idle, 'wait',
                side_effect=AssertionError('UI waited')):
            read_priority.checkpoint()

    def test_busy_worker_performs_one_bounded_wait_then_progresses(self):
        with closing(read_priority.Turn()), mock.patch.object(read_priority._idle, 'wait', return_value=False) as wait:
            self.worker(read_priority.checkpoint)
        wait.assert_called_once_with(.002)

    def test_held_frame_does_not_require_release_for_worker_progress(self):
        progressed = threading.Event()
        with closing(read_priority.Turn()):
            self.worker(lambda: (read_priority.checkpoint(), progressed.set()))
            self.assertTrue(progressed.is_set())
            self.assertFalse(read_priority._idle.is_set())

    def test_nested_turns_and_repeated_close_do_not_release_an_active_reader(self):
        with closing(read_priority.Turn()) as first:
            second = read_priority.Turn()
            second.close()
            second.close()
            self.assertEqual(read_priority._active, 1)
            self.assertFalse(read_priority._idle.is_set())
            first.close()
            self.assertTrue(read_priority._idle.is_set())

    def test_turn_cannot_be_closed_from_a_worker(self):
        with closing(read_priority.Turn()) as turn:
            def wrong_owner():
                with self.assertRaisesRegex(RuntimeError, 'thread owner'):
                    turn.close()
            self.worker(wrong_owner)
            self.assertFalse(turn.closed)
            self.assertFalse(read_priority._idle.is_set())

    def test_readers_on_two_threads_share_the_active_count(self):
        entered, release = threading.Event(), threading.Event()
        errors = []
        def other():
            try:
                with closing(read_priority.Turn()):
                    entered.set()
                    if not release.wait(2):
                        raise AssertionError('owned test release missing')
            except BaseException as error:
                errors.append(error)
        thread = threading.Thread(target=other)
        with closing(read_priority.Turn()) as first:
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                first.close()
                self.assertEqual(read_priority._active, 1)
                self.assertFalse(read_priority._idle.is_set())
            finally:
                release.set()
                thread.join(2)
                self.assertFalse(thread.is_alive())
        self.assertFalse(errors)

    def test_reader_cancellation_is_checked_after_a_priority_wait(self):
        job = reader_work.BodyJob(width=40, body='OWN_END')
        check = reader_work._ReaderCheck(job)
        with mock.patch.object(read_priority, 'checkpoint', side_effect=job.cancelled.set), \
             mock.patch.object(reader_work.time, 'monotonic', return_value=float('inf')), \
             mock.patch.object(reader_work.time, 'sleep', side_effect=AssertionError('sleep after cancel')):
            with self.assertRaises(reader_work.ReaderCancelled):
                check()

    def test_source_parser_cancellation_is_checked_after_a_priority_wait(self):
        transport = source_transport.SourceTransport()
        try:
            with transport.activate(), mock.patch.object(dashboard.time, 'monotonic', side_effect=(0, 100)):
                check = dashboard.source_parse_check()
                with mock.patch.object(read_priority, 'checkpoint', side_effect=transport.close):
                    with self.assertRaises(source_transport.SourceCancelled):
                        check()
        finally:
            transport.close()

    def test_source_snapshot_cooperation_keeps_all_complete_rows(self):
        items = [{'title':str(index), 'url':'https://fixture.invalid/'+str(index),
                  'body':'OWN_'+str(index)+'_COMPLETE_END'} for index in range(3)]
        with mock.patch.object(read_priority, 'checkpoint', side_effect=AssertionError('sync wait')):
            expected = dashboard.prepare_cache_items('a', items)
        with mock.patch.object(read_priority, 'checkpoint') as checkpoint, \
             mock.patch.object(dashboard.time, 'monotonic', side_effect=(0,100,100,100)), \
             mock.patch.object(dashboard.time, 'sleep'):
            current = dashboard.prepare_cache_items('a', items, cooperative=True)
        self.assertEqual(current, expected)
        self.assertEqual(checkpoint.call_count, 1)


class FramePriorityContracts(unittest.TestCase):
    setUp = frame_fixtures.QueueHandoffTests.setUp
    capture = frame_fixtures.QueueHandoffTests.capture

    def tearDown(self):
        self.assertTrue(read_priority._idle.is_set())
        self.assertEqual(read_priority._active, 0)

    def test_valid_frame_holds_priority_only_until_it_closes(self):
        with self.frames.frame(self.capture(), self.scope) as ready:
            self.assertTrue(ready)
            self.assertFalse(read_priority._idle.is_set())
            row = self.store.rows(source_id='a')[0]
            self.assertEqual(row['title'], 'Boundary')
        self.assertFalse(self.connection.in_transaction)
        self.assertTrue(read_priority._idle.is_set())

    def test_frame_body_error_releases_priority_and_the_read_transaction(self):
        with self.assertRaisesRegex(ValueError, 'owned failure'):
            with self.frames.frame(self.capture(), self.scope) as ready:
                self.assertTrue(ready)
                raise ValueError('owned failure')
        self.assertFalse(self.connection.in_transaction)

    def test_policy_rejection_never_opens_a_priority_turn(self):
        snapshot = self.capture()
        with mock.patch.object(read_priority, 'Turn', side_effect=AssertionError('invalid frame')):
            with self.frames.frame(snapshot, replace(self.scope, include_filtered=True)) as ready:
                self.assertFalse(ready)

    def test_epoch_mismatch_releases_priority_without_loading_any_rows(self):
        snapshot = self.capture()
        with mock.patch.object(queue_handoff, 'read_mark', return_value=replace(snapshot.mark, revision=1)), \
             mock.patch.object(self.store, 'page', side_effect=AssertionError('stale page')):
            with self.frames.frame(snapshot, self.scope) as ready:
                self.assertFalse(ready)
        self.assertFalse(self.connection.in_transaction)

    def test_begin_failure_releases_priority(self):
        snapshot = self.capture()
        def deny_begin(action, first, *_):
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_TRANSACTION and first == 'BEGIN' else sqlite3.SQLITE_OK
        self.connection.set_authorizer(deny_begin)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                with self.frames.frame(snapshot, self.scope):
                    self.fail('unauthorized BEGIN succeeded')
        finally:
            self.connection.set_authorizer(None)

    def test_rollback_failure_still_releases_priority(self):
        snapshot = self.capture()
        def deny_rollback(action, first, *_):
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_TRANSACTION and first == 'ROLLBACK' else sqlite3.SQLITE_OK
        self.connection.set_authorizer(deny_rollback)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                with self.frames.frame(snapshot, self.scope) as ready:
                    self.assertTrue(ready)
        finally:
            self.connection.set_authorizer(None)
            self.connection.rollback()


class ControllerPriorityContracts(unittest.TestCase):
    exercise = controller_fixtures.UIWriteTests.exercise

    def test_arrow_navigation_and_save_release_priority_before_input(self):
        keys = []
        def key_hook(writes, key):
            self.assertTrue(read_priority._idle.is_set(), 'UI kept priority while reading a key')
            keys.append(key)
        self.exercise(key_hook=key_hook)
        self.assertTrue(keys)
        self.assertTrue(read_priority._idle.is_set())


if __name__ == '__main__':
    unittest.main()
