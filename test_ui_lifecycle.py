"""UI resource ownership on caught errors; owned fixtures/PTY, no accounts."""
import json
import os
from pathlib import Path
import signal
import tempfile
import threading
import time
import unittest
import uuid
import weakref
from unittest import mock

import dashboard
from test_dashboard import TerminalHarness
from test_preview_processes import pulse, wait_for_file


@unittest.skipUnless(os.name == 'posix', 'requires POSIX groups and PTY')
class UiLifecycleTests(unittest.TestCase):
    def exercise(self, failure='draw', cleanup_error=False):
        with tempfile.TemporaryDirectory(prefix='signal-dash-ui-lifecycle-') as directory:
            root, nonce = Path(directory), uuid.uuid4().hex
            fixture, heartbeat = root / 'posts.json', root / 'heartbeat.json'
            fixture.write_text(json.dumps([{
                'title': 'Owned lifecycle fixture', 'body': 'LIFECYCLE_UI_READY',
                'image': 'poster:https://fixture.invalid/lifecycle',
            }]))
            expected = 'KeyboardInterrupt' if failure == 'interrupt' else 'RuntimeError'
            bootstrap = (
                'import dashboard,gc,json,sys,time,warnings,weakref\nfrom pathlib import Path\n'
                'warnings.simplefilter("error",ResourceWarning)\n'
                'workers=[]; managers=[]; directories=[]; actor_refs=[]\n'
                'native_worker=dashboard.BackgroundWorker.__init__\n'
                'native_manager=dashboard.PreviewProcesses.__init__\n'
                'native_directory=dashboard.tempfile.TemporaryDirectory\n'
                'def worker(self,*args,**kwargs):\n'
                + ('    if kwargs.get("on_close") is not None:\n        raise RuntimeError("controlled image worker setup failure")\n'
                   if failure == 'startup' else '') +
                '    native_worker(self,*args,**kwargs)\n    workers.append(self)\n    actor_refs.append(weakref.ref(self))\n'
                'def manager(self,*args,**kwargs):\n'
                '    native_manager(self,*args,**kwargs)\n    managers.append(self)\n    actor_refs.append(weakref.ref(self))\n'
                'def directory(*args,**kwargs):\n'
                '    result=native_directory(*args,**kwargs)\n'
                '    if kwargs.get("prefix")=="ghostty-dashboard-":\n        directories.append(result)\n        actor_refs.append(weakref.ref(result))\n'
                '    return result\n'
                'dashboard.BackgroundWorker.__init__=worker\n'
                'dashboard.PreviewProcesses.__init__=manager\n'
                'dashboard.tempfile.TemporaryDirectory=directory\n'
                f'heartbeat=Path({str(heartbeat)!r})\n'
                f'command=[sys.executable,"-c",{pulse(heartbeat, nonce)!r}]\n'
                'dashboard.video_thumbnail_command=lambda *args:command\n'
                'native_draw=dashboard.draw\n'
                'def draw(*args,**kwargs):\n'
                f'    if heartbeat.is_file():\n        raise {expected}("controlled UI failure")\n'
                '    return native_draw(*args,**kwargs)\n'
                'dashboard.draw=draw\n'
            )
            if cleanup_error:
                bootstrap += (
                    'native_close=dashboard.PreviewProcesses.close\n'
                    'def close(self):\n'
                    '    native_close(self)\n'
                    '    if not getattr(self,"test_close_raised",False):\n'
                    '        self.test_close_raised=True\n        raise RuntimeError("controlled cleanup failure")\n'
                    'dashboard.PreviewProcesses.close=close\n'
                )
            bootstrap += (
                'caught=None\n'
                'try:\n    dashboard.main()\n'
                'except BaseException as error:\n    caught=type(error).__name__+": "+str(error)\n'
                'try:\n'
                '    for value in workers:\n        for thread in value.threads:\n            thread.join(.3)\n'
                '    before=heartbeat.read_bytes() if heartbeat.is_file() else None\n'
                '    time.sleep(.08)\n'
                '    after=heartbeat.read_bytes() if heartbeat.is_file() else None\n'
                '    report={"caught":caught,"workers_closed":all(value.closed and not value.pending and not any(thread.is_alive() for thread in value.threads) for value in workers),\n'
                '        "managers_closed":all(value._closed.is_set() and not value._active and not value._jobs for value in managers),\n'
                '        "directories_removed":all(not Path(value.name).exists() for value in directories),\n'
                '        "helper_stopped":before==after,"worker_count":len(workers),"manager_count":len(managers),"directory_count":len(directories)}\n'
                '    print("LIFECYCLE_RESULT="+json.dumps(report),flush=True)\n'
                'finally:\n'
                '    for value in managers:\n        value.close()\n'
                '    for value in workers:\n        value.close()\n'
                '    for value in workers:\n        for thread in value.threads:\n            thread.join(1)\n'
                '    for value in directories:\n        value.cleanup()\n'
                'del value,workers,managers,directories\n'
                'gc.collect()\n'
                'print("LIFECYCLE_RELEASED="+json.dumps(all(reference() is None for reference in actor_refs)),flush=True)\n'
            )
            try:
                with TerminalHarness('--json', str(fixture), '--cache', ':memory:', bootstrap=bootstrap) as terminal:
                    if failure != 'startup':
                        terminal.read_until(b'LIFECYCLE_UI_READY')
                        state = wait_for_file(heartbeat)
                        os.kill(state['pid'], 0)
                        terminal.write(b'\x1b[C')
                    terminal.read_until(b'LIFECYCLE_RESULT=', timeout=4)
                    self.assertEqual(terminal.wait(), 0)
                    self.assertNotIn(b'ResourceWarning', terminal.output)
                    report = json.loads(terminal.output.split(b'LIFECYCLE_RESULT=', 1)[1].splitlines()[0])
                    released = json.loads(terminal.output.split(b'LIFECYCLE_RELEASED=', 1)[1].splitlines()[0])
            finally:
                # Only a nonce-bound helper created by this fixture can be stopped.
                if heartbeat.is_file():
                    state = json.loads(heartbeat.read_text())
                    if state['nonce'] == nonce and time.time_ns() - state['beat'] < 200_000_000:
                        try:
                            os.kill(state['pid'], signal.SIGKILL)
                        except ProcessLookupError:
                            pass
            # One HTTP supervisor per worker plus the inline-image supervisor.
            self.assertEqual(report['manager_count'], report['worker_count']+1)
            self.assertEqual(report['directory_count'], 1)
            self.assertEqual(report['worker_count'], 2 if failure == 'startup' else 3)
            self.assertTrue(report['workers_closed'], report)
            self.assertTrue(report['managers_closed'], report)
            self.assertTrue(report['directories_removed'], report)
            self.assertTrue(report['helper_stopped'], report)
            self.assertTrue(released, 'completed UI owners retained after their caller returned')
            self.assertEqual(report['caught'].split(':', 1)[0], expected)
            return report

    def test_caught_draw_error_closes_workers_before_process_exit(self):
        self.exercise()

    def test_caught_interrupt_closes_workers_before_process_exit(self):
        self.exercise('interrupt')

    def test_partial_image_worker_setup_releases_prior_resources(self):
        self.exercise('startup')

    def test_one_cleanup_error_does_not_skip_other_owners(self):
        self.assertIn('controlled cleanup failure', self.exercise(cleanup_error=True)['caught'])


class TerminalRestorationTests(unittest.TestCase):
    def test_failed_terminal_restoration_still_clears_caches_and_body_store(self):
        for failed in ('mouse', 'graphics'):
            with self.subTest(failed=failed):
                body_store = mock.Mock()
                mouse = mock.Mock(side_effect=[None, OSError('controlled restoration failure')]
                                  if failed == 'mouse' else None)
                graphics = mock.Mock(side_effect=OSError('controlled restoration failure')
                                     if failed == 'graphics' else None)
                with mock.patch.object(dashboard, 'set_terminal_mouse', mouse), \
                     mock.patch.object(dashboard, 'clear_terminal_graphics', graphics), \
                     mock.patch.object(dashboard, 'clear_content_caches') as caches, \
                     mock.patch.object(dashboard, '_run_ui', side_effect=RuntimeError('controlled UI failure')):
                    with self.assertRaisesRegex(OSError, 'controlled restoration failure'):
                        dashboard.run_ui(mock.Mock(), [], mock.Mock(), '', body_store)
                    self.assertEqual(mouse.call_args_list, [mock.call(True), mock.call(False)])
                    graphics.assert_called_once_with()
                    caches.assert_called_once_with()
                    body_store.close.assert_called_once_with()


class WorkerStartupTests(unittest.TestCase):
    def test_failed_thread_start_stops_started_threads_and_releases_cleanup(self):
        native_start = threading.Thread.start
        cases = [(count, after) for count in (0, 1, 2) for after in (False, True)]
        for started_count, fail_after_start in cases:
            with self.subTest(started_count=started_count, fail_after_start=fail_after_start):
                threads, owners = [], []
                cleaned = mock.Mock()

                def start(thread):
                    threads.append(thread)
                    owners.append(weakref.ref(thread._target.__self__))
                    if len(threads) > started_count:
                        if fail_after_start:
                            native_start(thread)
                        raise RuntimeError('controlled thread start failure')
                    return native_start(thread)

                try:
                    with mock.patch.object(threading.Thread, 'start', start):
                        with self.assertRaisesRegex(RuntimeError, 'controlled thread start failure'):
                            dashboard.BackgroundWorker(concurrency=3, on_close=cleaned)
                    for thread in threads:
                        if thread.ident is not None:
                            thread.join(.3)
                        self.assertFalse(thread.is_alive(), 'partially created worker kept waiting for requests')
                    owner = owners[0]()
                    if owner is not None:
                        self.assertTrue(owner.closed)
                    cleaned.assert_called_once_with()
                finally:
                    if owners and owners[0]() is not None:
                        owners[0]().close()
                    for thread in threads:
                        if thread.ident is not None:
                            thread.join(1)


if __name__ == '__main__':
    unittest.main()
