"""One owned-group signal failure must not skip the other owned helpers."""
import os
import select
import subprocess
import sys
import unittest
from unittest import mock

from image_previews import PreviewCancelled, PreviewJob, PreviewProcesses


class PreviewCleanupTests(unittest.TestCase):
    def test_close_attempts_all_owned_helpers_before_reraising_a_signal_error(self):
        owner = PreviewProcesses()
        helpers = [object() for _ in range(3)]
        owner._active.update(dict.fromkeys(helpers))
        jobs = [PreviewJob(owner, str(index)) for index in range(2)]
        owner._jobs.update(jobs)
        error = PermissionError(1, 'controlled owned-group denial')
        try:
            with mock.patch.object(owner, '_stop', side_effect=[error, None, None]) as stop:
                with self.assertRaises(PermissionError) as caught:
                    owner.close()
            self.assertIs(caught.exception, error)
            self.assertEqual(stop.call_args_list, [mock.call(helper) for helper in helpers])
            self.assertTrue(owner._closed.is_set())
            self.assertTrue(all(job.cancelled.is_set() for job in jobs))
            self.assertEqual(list(owner._active), helpers, 'stop must not reap or unregister the worker owners')
        finally:
            owner._active.clear()  # Only fake handles in this fixture.
            owner.close()

    def test_multiple_signal_errors_do_not_replace_the_first_or_skip_later_helpers(self):
        owner = PreviewProcesses()
        helpers = [object() for _ in range(3)]
        owner._active.update(dict.fromkeys(helpers))
        first, second = PermissionError(1, 'first owned denial'), OSError(22, 'second owned failure')
        try:
            with mock.patch.object(owner, '_stop', side_effect=[first, second, None]) as stop:
                with self.assertRaises(PermissionError) as caught:
                    owner.close()
            self.assertIs(caught.exception, first)
            self.assertEqual(stop.call_args_list, [mock.call(helper) for helper in helpers])
        finally:
            owner._active.clear()
            owner.close()

    def test_a_failed_close_keeps_handles_owned_and_allows_a_later_close(self):
        owner = PreviewProcesses()
        helpers = [object(), object()]
        owner._active.update(dict.fromkeys(helpers))
        error = PermissionError(1, 'controlled owned-group denial')
        try:
            with mock.patch.object(owner, '_stop', side_effect=[error, None, None, None]) as stop:
                with self.assertRaises(PermissionError):
                    owner.close()
                self.assertEqual(list(owner._active), helpers)
                with mock.patch('image_previews.subprocess.Popen', side_effect=AssertionError('new child')):
                    with self.assertRaises(PreviewCancelled):
                        owner.run(['not-launched'], timeout=1)
                owner.close()
            self.assertEqual(stop.call_args_list, [mock.call(helper) for helper in helpers]*2)
        finally:
            owner._active.clear()
            owner.close()

    @unittest.skipUnless(os.name == 'posix', 'requires owned POSIX helpers')
    def test_a_controlled_first_denial_does_not_skip_stopping_the_real_second_helper(self):
        owner = PreviewProcesses()
        fake = object()
        error = PermissionError(1, 'controlled first helper denial; no real signal blocked')
        native_stop = owner._stop
        with subprocess.Popen([sys.executable, '-c', 'import time; print("READY",flush=True); time.sleep(10)'],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              start_new_session=True) as process:
            owner._active.update({fake: None, process: None})
            stopped = []

            def stop(helper):
                if helper is fake:
                    raise error
                stopped.append(helper)
                return native_stop(helper)

            try:
                self.assertTrue(select.select([process.stdout], [], [], 2)[0])
                self.assertEqual(process.stdout.readline(), b'READY\n')
                with mock.patch.object(owner, '_stop', side_effect=stop):
                    with self.assertRaises(PermissionError) as caught:
                        owner.close()
                self.assertIs(caught.exception, error)
                self.assertEqual(stopped, [process], 'live second helper was skipped')
                self.assertIsNone(process.returncode, 'close reaped the owned PID')
                self.assertIs(getattr(process, '_preview_stop_requested', False), True)
            finally:
                # Preserve the manager's stop/unregister/reap order, even when
                # demonstrating the old short-circuiting implementation.
                with owner._process_lock:
                    native_stop(process)
                    owner._active.clear()
                process.wait(timeout=2)
                owner.close()
            self.assertIsNotNone(process.returncode)
