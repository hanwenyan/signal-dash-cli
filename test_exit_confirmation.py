"""Confirm owned exits after a denied signal without retrying or reaping."""
import os
import select
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import image_previews as previews


class ExitConfirmationTests(unittest.TestCase):
    def helper(self):
        return SimpleNamespace(pid=123, poll=mock.Mock(side_effect=AssertionError('reaping poll')),
                               wait=mock.Mock(side_effect=AssertionError('reaping wait')))

    def test_pending_then_terminal_exit_confirms_without_a_second_signal_or_reaping(self):
        process = self.helper()
        error = PermissionError(1, 'controlled denied signal')
        with mock.patch.object(previews.os, 'killpg', side_effect=error) as kill, \
             mock.patch.object(previews.PreviewProcesses, '_exit_status', side_effect=(None, 0)) as status, \
             mock.patch.object(previews.time, 'monotonic', return_value=0), \
             mock.patch.object(previews.time, 'sleep') as pause:
            previews.PreviewProcesses._stop(process)
        kill.assert_called_once_with(process.pid, signal.SIGKILL)
        self.assertEqual(status.call_count, 2)
        pause.assert_called_once()
        self.assertGreater(pause.call_args.args[0], 0)
        self.assertTrue(process._preview_stop_requested)
        process.poll.assert_not_called()
        process.wait.assert_not_called()

    def test_known_terminal_owner_has_no_confirmation_delay(self):
        for code in (0, 3, -signal.SIGKILL):
            with self.subTest(code=code):
                process = self.helper()
                with mock.patch.object(previews.os, 'killpg', side_effect=PermissionError('denied')) as kill, \
                     mock.patch.object(previews.PreviewProcesses, '_exit_status', return_value=code), \
                     mock.patch.object(previews.time, 'monotonic', side_effect=AssertionError('terminal clock')), \
                     mock.patch.object(previews.time, 'sleep', side_effect=AssertionError('terminal pause')):
                    previews.PreviewProcesses._stop(process)
                kill.assert_called_once()
                self.assertTrue(process._preview_stop_requested)

    def test_still_live_owner_preserves_the_original_denial_at_the_deadline(self):
        process = self.helper()
        error = PermissionError(1, 'controlled live owner denial')
        with mock.patch.object(previews.os, 'killpg', side_effect=error) as kill, \
             mock.patch.object(previews.PreviewProcesses, '_exit_status', return_value=None), \
             mock.patch.object(previews.time, 'monotonic', side_effect=(0, 1)), \
             mock.patch.object(previews.time, 'sleep') as pause:
            with self.assertRaises(PermissionError) as caught:
                previews.PreviewProcesses._stop(process)
        self.assertIs(caught.exception, error)
        kill.assert_called_once()
        pause.assert_not_called()
        self.assertFalse(getattr(process, '_preview_stop_requested', False))

    def test_frozen_clock_cannot_make_confirmation_unbounded_or_busy_spin(self):
        process = self.helper()
        error = PermissionError(1, 'controlled live owner denial')
        with mock.patch.object(previews.os, 'killpg', side_effect=error) as kill, \
             mock.patch.object(previews.PreviewProcesses, '_exit_status', return_value=None) as status, \
             mock.patch.object(previews.time, 'monotonic', return_value=0), \
             mock.patch.object(previews.time, 'sleep') as pause:
            with self.assertRaises(PermissionError) as caught:
                previews.PreviewProcesses._stop(process)
        self.assertIs(caught.exception, error)
        kill.assert_called_once()
        self.assertGreater(pause.call_count, 0)
        self.assertLessEqual(status.call_count, 26)
        self.assertLessEqual(sum(call.args[0] for call in pause.call_args_list), .026)
        self.assertTrue(all(call.args[0] > 0 for call in pause.call_args_list))
        self.assertFalse(getattr(process, '_preview_stop_requested', False))

    def test_last_confirmation_pause_is_clamped_to_the_remaining_budget(self):
        process = self.helper()
        with mock.patch.object(previews.os, 'killpg', side_effect=PermissionError('denied')) as kill, \
             mock.patch.object(previews.PreviewProcesses, '_exit_status', side_effect=(None, 0)), \
             mock.patch.object(previews.time, 'monotonic', side_effect=(0, .0245)), \
             mock.patch.object(previews.time, 'sleep') as pause:
            previews.PreviewProcesses._stop(process)
        kill.assert_called_once()
        pause.assert_called_once()
        self.assertAlmostEqual(pause.call_args.args[0], .0005)

    def test_success_or_missing_group_never_enters_confirmation(self):
        for outcome in (None, ProcessLookupError('gone')):
            with self.subTest(outcome=outcome):
                process = self.helper()
                with mock.patch.object(previews.os, 'killpg', side_effect=outcome) as kill, \
                     mock.patch.object(previews.PreviewProcesses, '_exit_status', side_effect=AssertionError('success peek')), \
                     mock.patch.object(previews.time, 'sleep', side_effect=AssertionError('success pause')):
                    previews.PreviewProcesses._stop(process)
                    previews.PreviewProcesses._stop(process)
                kill.assert_called_once()
                self.assertTrue(process._preview_stop_requested)

    def test_lost_child_ownership_is_not_silently_treated_as_a_confirmed_exit(self):
        process = self.helper()
        with mock.patch.object(previews.os, 'killpg', side_effect=PermissionError('denied')) as kill, \
             mock.patch.object(previews.PreviewProcesses, '_exit_status', side_effect=ChildProcessError('not owned')):
            with self.assertRaises(ChildProcessError):
                previews.PreviewProcesses._stop(process)
        kill.assert_called_once()
        self.assertFalse(getattr(process, '_preview_stop_requested', False))

    def test_close_confirms_a_terminal_transition_but_still_stops_others_and_reports_a_live_denial(self):
        owner = previews.PreviewProcesses()
        helpers = [mock.Mock(pid=value) for value in (123, 456, 789)]
        terminal, successful, live = helpers
        owner._active.update(dict.fromkeys(helpers))
        error = PermissionError(1, 'controlled live owner denial')
        errors = {terminal.pid: PermissionError(1, 'controlled terminal transition'), live.pid: error}
        pending = iter((None, 0))
        def signal_group(pid, signum):
            if pid in errors:
                raise errors[pid]
        def status(process):
            if process is terminal:
                return next(pending)
            self.assertIs(process, live)
            return None
        try:
            with mock.patch.object(previews.os, 'killpg', side_effect=signal_group) as kill, \
                 mock.patch.object(previews.PreviewProcesses, '_exit_status', side_effect=status), \
                 mock.patch.object(previews.time, 'monotonic', side_effect=(0, 0, 0, 1)), \
                 mock.patch.object(previews.time, 'sleep'):
                with self.assertRaises(PermissionError) as caught:
                    owner.close()
            self.assertIs(caught.exception, error)
            self.assertEqual(kill.call_args_list, [mock.call(helper.pid, signal.SIGKILL) for helper in helpers])
            self.assertIs(terminal._preview_stop_requested, True)
            self.assertIs(successful._preview_stop_requested, True)
            self.assertIsNot(getattr(live, '_preview_stop_requested', False), True)
            self.assertEqual(list(owner._active), helpers)
        finally:
            owner._active.clear()
            owner.close()

    @unittest.skipUnless(os.name == 'posix', 'requires an owned POSIX child')
    def test_real_unreaped_owner_survives_a_simulated_delayed_exit_observation(self):
        # The denial and one delayed observation are injected, not a workaround
        # for a real permission failure or a 25 ms machine-speed requirement.
        command = [sys.executable, '-c', 'print("READY",flush=True)']
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, start_new_session=True)
        try:
            self.assertTrue(select.select([process.stdout], [], [], 3)[0])
            self.assertEqual(process.stdout.readline(), b'READY\n')
            native_status = previews.PreviewProcesses._exit_status
            deadline = time.monotonic() + 3
            while native_status(process) is None and time.monotonic() < deadline:
                time.sleep(.001)
            self.assertEqual(native_status(process), 0)
            observations = []
            def delayed_status(owned):
                self.assertIs(owned, process)
                value = None if not observations else native_status(owned)
                observations.append(value)
                return value
            with mock.patch.object(previews.os, 'killpg', side_effect=PermissionError(1, 'controlled simulated denial')) as kill, \
                 mock.patch.object(previews.PreviewProcesses, '_exit_status', side_effect=delayed_status):
                previews.PreviewProcesses._stop(process)
            kill.assert_called_once_with(process.pid, signal.SIGKILL)
            self.assertEqual(observations, [None, 0])
            self.assertIsNone(process.returncode, 'confirmation reaped the PID')
            self.assertEqual(native_status(process), 0)
            self.assertTrue(process._preview_stop_requested)
            self.assertEqual(process.wait(timeout=2), 0)
        finally:
            try:
                process.wait(timeout=2)
            finally:
                process.stdout.close()
                process.stderr.close()


if __name__ == '__main__':
    unittest.main()
