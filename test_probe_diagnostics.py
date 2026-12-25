"""Probe failures retain their deadline and collect bounded owned diagnostics."""
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from test_image_http import ui_probe_failure_details, wait_ui_probe_metrics


class ProbeDiagnosticsTests(unittest.TestCase):
    def test_missing_metrics_still_fails_at_the_same_deadline_with_stage_and_output_evidence(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-probe-failure-') as directory:
            root = Path(directory)
            (root/'probe-q-received').touch()
            process = mock.Mock()
            process.poll.return_value = 0
            terminal = SimpleNamespace(process=process,output=b'OWNED_FINAL_OUTPUT',
                                       read_until=mock.Mock(side_effect=AssertionError('missing completion marker')))
            with self.assertRaisesRegex(AssertionError,'missing completion marker.*owned_probe_diagnostics') as caught:
                wait_ui_probe_metrics(root,terminal)
            terminal.read_until.assert_called_once_with(b'HTTP_UI_METRICS=',timeout=3)
            self.assertIn('probe-q-received',str(caught.exception))
            self.assertIn('OWNED_FINAL_OUTPUT',str(caught.exception))
            self.assertIn('"returncode": 0',str(caught.exception))
            process.send_signal.assert_not_called()

    def test_diagnostics_cap_stack_and_output_data_and_never_signal_an_exited_child(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-probe-bounds-') as directory:
            root = Path(directory)
            (root/'probe-stacks.log').write_bytes(b'S'*(64*1024))
            (root/'probe-cleanup.log').write_bytes(b'C'*(64*1024))
            process = mock.Mock()
            process.poll.return_value = 2
            terminal = SimpleNamespace(process=process,output=b'T'*5000)
            details = ui_probe_failure_details(root,terminal)
            self.assertEqual(len(details['stacks']),12*1024)
            self.assertEqual(len(details['cleanup']),12*1024)
            self.assertEqual(details['terminal_tail'],repr(b'T'*1200))
            self.assertEqual(details['returncode'],2)
            process.send_signal.assert_not_called()

    def test_live_child_without_registered_handler_evidence_is_not_signaled(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-probe-unready-') as directory:
            root = Path(directory)
            (root/'probe-stacks.log').touch()
            process = mock.Mock()
            process.poll.return_value = None
            details = ui_probe_failure_details(root,SimpleNamespace(process=process,output=b''))
            self.assertIsNone(details['returncode'])
            self.assertEqual(details['stacks'],'')
            process.send_signal.assert_not_called()

    def test_successful_metrics_wait_does_not_collect_failure_diagnostics(self):
        terminal = SimpleNamespace(read_until=mock.Mock(return_value=None))
        with mock.patch('test_image_http.ui_probe_failure_details',side_effect=AssertionError('unexpected diagnostics')):
            wait_ui_probe_metrics(Path('/unused-owned-fixture'),terminal)
        terminal.read_until.assert_called_once_with(b'HTTP_UI_METRICS=',timeout=3)

    @unittest.skipUnless(hasattr(signal,'SIGUSR1'),'requires owned POSIX signal diagnostics')
    def test_live_owned_process_can_dump_its_actual_blocked_stack(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-probe-stack-') as directory:
            root = Path(directory)
            code = ("import faulthandler,signal,sys\n"
                    "from pathlib import Path\n"
                    f"handle=open({str(root/'probe-stacks.log')!r},'w')\n"
                    "faulthandler.register(signal.SIGUSR1,file=handle,all_threads=True)\n"
                    f"Path({str(root/'probe-trace-ready')!r}).touch()\n"
                    "def owned_wait():\n    print('READY',flush=True)\n    sys.stdin.buffer.read(1)\n"
                    "try:\n    owned_wait()\n"
                    "finally:\n    faulthandler.unregister(signal.SIGUSR1)\n    handle.close()\n")
            with subprocess.Popen([sys.executable,'-c',code],stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE) as process:
                try:
                    self.assertTrue(select.select([process.stdout],[],[],2)[0], 'owned child did not start')
                    self.assertEqual(process.stdout.readline(),b'READY\n')
                    details = ui_probe_failure_details(root,SimpleNamespace(process=process,output=b''))
                    self.assertIsNone(details['returncode'])
                    self.assertIn('owned_wait',details['stacks'])
                    self.assertIsNone(process.poll(), 'diagnostics terminated the child')
                finally:
                    try:
                        process.communicate(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate()
