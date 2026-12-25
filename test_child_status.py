"""Non-reaping status contracts, Darwin ABI and owned process integration."""

import ctypes
import errno
import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import child_status
import image_previews as previews


class ChildStatusTests(unittest.TestCase):
    def tearDown(self):
        child_status._darwin_function.cache_clear()

    def test_native_api_is_preferred_and_uses_nonblocking_nonreaping_flags(self):
        info = SimpleNamespace(si_pid=123, si_code=os.CLD_EXITED, si_status=7)
        native = mock.Mock(return_value=info)
        with mock.patch.object(child_status.os, 'waitid', native, create=True), \
             mock.patch.object(child_status, '_darwin_function', side_effect=AssertionError('native path loaded library')):
            self.assertEqual(child_status.peek(123), 7)
        native.assert_called_once_with(os.P_PID, 123, os.WEXITED | os.WNOHANG | os.WNOWAIT)

    def test_native_pending_and_signalled_children_preserve_the_popen_exit_code_contract(self):
        for info, expected in ((None, None),
                               (SimpleNamespace(si_pid=0), None),
                               (SimpleNamespace(si_pid=123, si_code=os.CLD_KILLED, si_status=signal.SIGTERM), -signal.SIGTERM)):
            with self.subTest(info=info), mock.patch.object(child_status.os, 'waitid', return_value=info, create=True):
                self.assertEqual(child_status.peek(123), expected)

    def test_invalid_pid_cannot_select_all_children_or_wrap_in_native_argument_conversion(self):
        for pid in (0, -1, True, 2**31, '123', None):
            with self.subTest(pid=pid), mock.patch.object(child_status, 'ensure_available', side_effect=AssertionError('API reached')):
                with self.assertRaises(ValueError):
                    child_status.peek(pid)

    def test_a_different_reported_pid_is_rejected(self):
        info = SimpleNamespace(si_pid=124, si_code=os.CLD_EXITED, si_status=0)
        with mock.patch.object(child_status.os, 'waitid', return_value=info, create=True):
            with self.assertRaisesRegex(RuntimeError, 'different PID'):
                child_status.peek(123)

    def test_darwin_structure_matches_the_independently_compiled_sdk_layout(self):
        self.assertEqual(ctypes.sizeof(child_status._DarwinSiginfo), 104)
        self.assertEqual(ctypes.alignment(child_status._DarwinSiginfo), 8)
        self.assertEqual((child_status._DarwinSiginfo.pid.offset, child_status._DarwinSiginfo.code.offset,
                          child_status._DarwinSiginfo.status.offset), (12, 8, 20))

    def test_missing_native_api_on_an_unsupported_platform_fails_before_a_helper_is_spawned(self):
        with mock.patch.object(child_status.os, 'waitid', None, create=True), \
             mock.patch.object(child_status.sys, 'platform', 'unsupported'), \
             mock.patch.object(previews.subprocess, 'Popen', side_effect=AssertionError('helper spawned')):
            with self.assertRaisesRegex(RuntimeError, 'non-reaping'):
                previews.PreviewProcesses().run(['unused'], timeout=1)

    def test_darwin_library_failure_is_readable_and_does_not_fall_back_to_reaping(self):
        with mock.patch.object(child_status.sys, 'platform', 'darwin'), \
             mock.patch.object(child_status.ctypes, 'CDLL', side_effect=OSError('controlled load error')):
            with self.assertRaisesRegex(RuntimeError, 'API unavailable'):
                child_status._darwin_function()

    def test_darwin_function_uses_typed_arguments_and_one_cached_library_binding(self):
        function = mock.Mock()
        library = SimpleNamespace(waitid=function)
        with mock.patch.object(child_status.sys, 'platform', 'darwin'), \
             mock.patch.object(child_status.ctypes, 'CDLL', return_value=library) as load:
            self.assertIs(child_status._darwin_function(), function)
            self.assertIs(child_status._darwin_function(), function)
        load.assert_called_once_with('/usr/lib/libSystem.B.dylib', use_errno=True)
        self.assertEqual(function.argtypes, [ctypes.c_int, ctypes.c_uint,
                         ctypes.POINTER(child_status._DarwinSiginfo), ctypes.c_int])
        self.assertIs(function.restype, ctypes.c_int)

    def test_darwin_wnohang_starts_with_zeroed_siginfo_and_returns_pending(self):
        def function(kind, pid, pointer, options):
            info = ctypes.cast(pointer, ctypes.POINTER(child_status._DarwinSiginfo)).contents
            self.assertEqual((info.pid, info.code, info.status), (0, 0, 0))
            return 0
        with mock.patch.object(child_status, '_darwin_function', return_value=function):
            self.assertIsNone(child_status._darwin_peek(123, 37))

    def test_darwin_fallback_decodes_the_same_exit_and_signal_status(self):
        for code, status, expected in ((os.CLD_EXITED, 7, 7), (os.CLD_KILLED, signal.SIGTERM, -signal.SIGTERM)):
            def function(kind, pid, pointer, options):
                info = ctypes.cast(pointer, ctypes.POINTER(child_status._DarwinSiginfo)).contents
                info.pid, info.code, info.status = pid, code, status
                self.assertEqual(options, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                return 0
            with self.subTest(code=code), mock.patch.object(child_status.os, 'waitid', None, create=True), \
                 mock.patch.object(child_status, '_darwin_function', return_value=function):
                self.assertEqual(child_status.peek(123), expected)

    def test_darwin_interruptions_retry_with_a_fresh_info_buffer(self):
        calls = []
        def function(kind, pid, pointer, options):
            calls.append(pid)
            if len(calls) == 1:
                ctypes.set_errno(errno.EINTR)
                return -1
            info = ctypes.cast(pointer, ctypes.POINTER(child_status._DarwinSiginfo)).contents
            info.pid, info.code, info.status = pid, os.CLD_EXITED, 7
            return 0
        with mock.patch.object(child_status, '_darwin_function', return_value=function):
            self.assertEqual(child_status._darwin_peek(123, 37).status, 7)
        self.assertEqual(calls, [123, 123])

    def test_repeated_interruptions_are_bounded_and_other_errors_keep_their_type(self):
        for error, exception, count in ((errno.EINTR, InterruptedError, 3), (errno.ECHILD, ChildProcessError, 1),
                                        (errno.EACCES, PermissionError, 1)):
            function = mock.Mock(side_effect=lambda *args: ctypes.set_errno(error) or -1)
            with self.subTest(error=error), mock.patch.object(child_status, '_darwin_function', return_value=function):
                with self.assertRaises(exception):
                    child_status._darwin_peek(123, 37)
                self.assertEqual(function.call_count, count)


@unittest.skipUnless(sys.platform == 'darwin', 'Darwin native binding integration')
class DarwinChildStatusTests(unittest.TestCase):
    def ready(self, process):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            status = child_status.peek(process.pid)
            if status is not None:
                return status
            time.sleep(.005)
        self.fail('owned child did not finish')

    def finish(self, process):
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)

    def test_fast_children_can_be_peeked_repeatedly_after_exit_without_being_reaped(self):
        with mock.patch.object(child_status.os, 'waitid', None, create=True):
            for value in (0, 7):
                with self.subTest(value=value):
                    process = subprocess.Popen([sys.executable, '-c', f'raise SystemExit({value})'],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        start_new_session=True)
                    try:
                        self.assertEqual(self.ready(process), value)
                        for _ in range(3):
                            self.assertEqual(child_status.peek(process.pid), value)
                        self.assertIsNone(process.returncode)
                    finally:
                        self.finish(process)
                    self.assertEqual(process.returncode, value)
                    with self.assertRaises(ChildProcessError):
                        child_status.peek(process.pid)

    def test_live_child_is_pending_and_signal_death_is_not_reported_as_success(self):
        with mock.patch.object(child_status.os, 'waitid', None, create=True):
            process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
            try:
                self.assertIsNone(child_status.peek(process.pid))
                process.send_signal(signal.SIGTERM)
                self.assertEqual(self.ready(process), -signal.SIGTERM)
                self.assertIsNone(process.returncode)
            finally:
                self.finish(process)
            self.assertEqual(process.returncode, -signal.SIGTERM)

    def test_actual_manager_fallback_stops_group_before_reaping_and_releases_every_owner(self):
        manager = previews.PreviewProcesses()
        original_stop = manager._stop
        statuses = []
        def stop(process):
            self.assertIsNone(process.returncode)
            statuses.append(child_status.peek(process.pid))
            original_stop(process)
        try:
            with mock.patch.object(child_status.os, 'waitid', None, create=True), \
                 mock.patch.object(manager, '_stop', side_effect=stop):
                result = manager.run([sys.executable, '-c', 'print("owned-output"); raise SystemExit(7)'], timeout=3)
            self.assertEqual((result.returncode, result.stdout), (7, 'owned-output\n'))
            self.assertEqual(statuses, [7])
            self.assertFalse(manager._active)
        finally:
            manager.close()


if __name__ == '__main__':
    unittest.main()
