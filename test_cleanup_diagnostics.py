"""Bounded owned-helper observations; never retry or suppress signal denials."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import image_previews


class CleanupTrace:
    """Wrap only the probe's stop function; retain no process, argv or payload."""
    def __init__(self, root, stop):
        self.path = Path(root)/'probe-cleanup.log'
        self.stop = stop
        self.remaining = 4
        self.lock = threading.Lock()

    @staticmethod
    def snapshot(process):
        row = {'returncode': process.returncode}
        for name, inspect in (('status', image_previews.PreviewProcesses._exit_status),
                              ('group', lambda owned: os.getpgid(owned.pid))):
            try:
                row[name] = inspect(process)
            except OSError as error:
                row[name] = {'error': type(error).__name__, 'errno': error.errno}
        return row

    def __call__(self, process):
        try:
            return self.stop(process)
        except PermissionError:
            with self.lock:
                admitted = self.remaining > 0
                self.remaining -= int(admitted)
            if admitted:
                # Observe only after a failure, never add work to a successful
                # signal path. The original exception is always re-raised.
                try:
                    command = getattr(process, 'args', None)
                    executable = Path(command[0]).name if isinstance(command, (list, tuple)) and command and isinstance(command[0], str) else ''
                    helper = executable if executable in {'python3', 'python3.12', 'python3.14', 'sips', 'ffmpeg', 'yt-dlp'} else 'other'
                    state = {'pid': process.pid, 'helper': helper, 'thread': threading.current_thread().name[:128],
                             'caller': sys._getframe(1).f_code.co_name[:128], 'observations': []}
                    started = time.monotonic()
                    for delay in (0, .005, .020):
                        if delay:
                            time.sleep(delay)
                        row = self.snapshot(process)
                        row['after_ms'] = round((time.monotonic()-started)*1000, 3)
                        state['observations'].append(row)
                    payload = (json.dumps(state, separators=(',', ':'))+'\n').encode()
                    with self.lock:
                        descriptor = os.open(self.path, os.O_WRONLY|os.O_CREAT|os.O_APPEND, 0o600)
                        try:
                            os.write(descriptor, payload[:3000])
                        finally:
                            os.close(descriptor)
                except Exception:
                    pass  # Diagnostics must not replace the real stop failure.
            raise


class CleanupDiagnosticsTests(unittest.TestCase):
    def test_success_does_not_inspect_or_create_a_log(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-stop-success-') as directory:
            stop = mock.Mock(return_value='stopped')
            trace = CleanupTrace(directory, stop)
            process = SimpleNamespace(pid=123, returncode=None)
            with mock.patch.object(trace, 'snapshot', side_effect=AssertionError('success inspected')):
                self.assertEqual(trace(process), 'stopped')
            stop.assert_called_once_with(process)
            self.assertFalse(trace.path.exists())
            self.assertEqual(trace.remaining, 4)

    def test_a_pending_then_exited_owner_is_recorded_but_denial_still_fails(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-stop-observation-') as directory:
            error = PermissionError(1, 'owned denied')
            stop = mock.Mock(side_effect=error)
            trace = CleanupTrace(directory, stop)
            process = SimpleNamespace(pid=123, returncode=None, args='DO_NOT_LOG_ARGS')
            with mock.patch.object(image_previews.PreviewProcesses, '_exit_status', side_effect=[None, 0, 0]), \
                 mock.patch.object(os, 'getpgid', return_value=123), \
                 mock.patch.object(time, 'sleep'):
                with self.assertRaises(PermissionError) as caught:
                    trace(process)
            self.assertIs(caught.exception, error)
            stop.assert_called_once_with(process)
            payload = trace.path.read_text()
            self.assertNotIn('DO_NOT_LOG_ARGS', payload)
            row = json.loads(payload)
            self.assertEqual([sample['status'] for sample in row['observations']], [None, 0, 0])
            self.assertTrue(all(sample['returncode'] is None for sample in row['observations']))
            self.assertEqual(trace.path.stat().st_mode & 0o777, 0o600)

    def test_failed_observation_does_not_replace_the_signal_error(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-stop-observation-error-') as directory:
            error = PermissionError(1, 'owned denied')
            trace = CleanupTrace(directory, mock.Mock(side_effect=error))
            for failed in (OSError('owned inspection failed'), ValueError('invalid observation')):
                with self.subTest(error=type(failed).__name__), mock.patch.object(trace, 'snapshot', side_effect=failed):
                    with self.assertRaises(PermissionError) as caught:
                        trace(SimpleNamespace(pid=123, returncode=None))
                self.assertIs(caught.exception, error)

    def test_log_and_observation_count_are_bounded(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-stop-bound-') as directory:
            trace = CleanupTrace(directory, mock.Mock(side_effect=PermissionError(1, 'owned denied')))
            process = SimpleNamespace(pid=123, returncode=None)
            with mock.patch.object(trace, 'snapshot', return_value={'returncode':None,'status':None,'group':123}) as inspect, \
                 mock.patch.object(time, 'sleep'):
                for _ in range(10):
                    with self.assertRaises(PermissionError):
                        trace(process)
            self.assertEqual(inspect.call_count, 12)
            self.assertEqual(len(trace.path.read_text().splitlines()), 4)
            self.assertLessEqual(trace.path.stat().st_size, 12000)
            self.assertEqual(trace.remaining, 0)
