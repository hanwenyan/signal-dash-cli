"""Image staging must finish before interpreter finalizers, not via test joins."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

import dashboard
from test_dashboard import TerminalHarness
from test_preview_processes import pulse, wait_for_file


class WorkerLifetimeTests(unittest.TestCase):
    def test_background_workers_remain_daemon_by_default(self):
        worker = dashboard.BackgroundWorker(concurrency=2)
        try:
            self.assertTrue(all(thread.daemon for thread in worker.threads))
        finally:
            worker.close()
            for thread in worker.threads:
                thread.join(1)
                self.assertFalse(thread.is_alive())

    def test_explicit_owned_lifetime_keeps_close_nonblocking_and_cleanup_last(self):
        entered, release, cleaned, queued = (threading.Event() for _ in range(4))
        def job():
            entered.set()
            release.wait(3)
        worker = dashboard.BackgroundWorker(concurrency=2, on_close=cleaned.set, daemon=False)
        try:
            self.assertTrue(all(not thread.daemon for thread in worker.threads))
            worker.submit(('image', 'active'), job)
            self.assertTrue(entered.wait(1))
            # Occupy both threads so the third request is definitely queued.
            worker.submit(('image', 'second'), job)
            deadline = time.monotonic() + 1
            while worker.requests.qsize() and time.monotonic() < deadline:
                time.sleep(.001)
            self.assertEqual(worker.requests.qsize(), 0)
            worker.submit(('image', 'queued'), queued.set)
            started = time.monotonic()
            worker.close()
            self.assertLess(time.monotonic()-started, .2)
            self.assertFalse(cleaned.is_set())
            self.assertFalse(release.is_set())
            self.assertFalse(worker.submit(('image', 'late'), queued.set))
            release.set()
            self.assertTrue(cleaned.wait(1))
            self.assertFalse(queued.is_set())
            self.assertEqual(worker.pending, set())
            self.assertEqual(worker.poll(), [])
        finally:
            worker.close()
            release.set()
            for thread in worker.threads:
                thread.join(1)
                self.assertFalse(thread.is_alive())

    def test_partial_owned_worker_start_failure_releases_cleanup_exactly_once(self):
        original_start = threading.Thread.start
        for started, fail_after_start in ((0, False), (1, False), (1, True), (2, True)):
            with self.subTest(started=started, fail_after_start=fail_after_start):
                threads, owners = [], []
                cleaned = mock.Mock()
                def start(thread):
                    threads.append(thread)
                    owners.append(thread._target.__self__)
                    if len(threads) > started:
                        if fail_after_start:
                            original_start(thread)
                        raise RuntimeError('owned thread startup failed')
                    return original_start(thread)
                try:
                    with mock.patch.object(threading.Thread, 'start', start):
                        with self.assertRaisesRegex(RuntimeError, 'owned thread startup failed'):
                            dashboard.BackgroundWorker(concurrency=3, on_close=cleaned, daemon=False)
                    for thread in threads:
                        if thread.ident is not None:
                            thread.join(1)
                        self.assertFalse(thread.daemon)
                        self.assertFalse(thread.is_alive())
                    cleaned.assert_called_once_with()
                    self.assertTrue(all(owner.closed for owner in owners))
                finally:
                    for owner in owners:
                        owner.close()
                    for thread in threads:
                        if thread.ident is not None:
                            thread.join(1)


@unittest.skipUnless(os.name == 'posix', 'requires owned POSIX helper and curses PTY')
class InterpreterImageExitTests(unittest.TestCase):
    def exercise(self, failure=False, cleanup_hold=.075):
        with tempfile.TemporaryDirectory(prefix='signal-dash-image-exit-test-') as directory:
            root = Path(directory)
            fixture, heartbeat = root/'posts.json', root/'heartbeat.json'
            fixture.write_text(json.dumps([{'title':'Owned staged image', 'body':'STAGED_IMAGE_UI_READY',
                                           'image':'poster:https://fixture.invalid/shutdown'}]))
            helper = pulse(heartbeat, 'image-exit-owned-fixture')
            bootstrap = f'''
import atexit,json,sys,tempfile,threading,time
from pathlib import Path
import dashboard
release,stage_unwound=threading.Event(),threading.Event()
roots,workers=[],[]
original_directory=dashboard.tempfile.TemporaryDirectory
original_init=dashboard.BackgroundWorker.__init__
class Directory(original_directory):
    def __init__(self,*args,**kwargs):
        self.staged=str(kwargs.get('dir','')) in roots
        super().__init__(*args,**kwargs)
        if kwargs.get('prefix')=='ghostty-dashboard-':
            roots.append(self.name)
    def __exit__(self,*args):
        if self.staged:
            if not release.wait(3):
                raise AssertionError('main caller never returned')
            # Only the worker is delayed. Old daemon ownership reaches atexit
            # before this deterministic cleanup window can complete.
            time.sleep({cleanup_hold!r})
        try:
            return super().__exit__(*args)
        finally:
            if self.staged:
                stage_unwound.set()
def initialize(self,*args,**kwargs):
    original_init(self,*args,**kwargs)
    workers.append(self)
dashboard.tempfile.TemporaryDirectory=Directory
dashboard.BackgroundWorker.__init__=initialize
dashboard.video_thumbnail_command=lambda *args:[sys.executable,'-c',{helper!r}]
draw=dashboard.draw
def controlled_draw(*args,**kwargs):
    if {failure!r} and Path({str(heartbeat)!r}).is_file():
        raise RuntimeError('controlled staged-image UI failure')
    return draw(*args,**kwargs)
dashboard.draw=controlled_draw
caught=''
try:
    dashboard.main()
except RuntimeError as error:
    caught=str(error)
finally:
    def report():
        image=[worker for worker in workers if worker._on_close is not None]
        print('IMAGE_EXIT_FINAL='+json.dumps({{
            'image_workers':len(image),
            'image_non_daemon':all(not thread.daemon for worker in image for thread in worker.threads),
            'image_finished':all(worker.closed and not worker.pending and not any(thread.is_alive() for thread in worker.threads) for worker in image),
            'staging_unwound':stage_unwound.is_set(),
            'roots_removed':bool(roots) and all(not Path(path).exists() for path in roots),
            'caught':caught}}),flush=True)
    atexit.register(report)
    release.set()
# Deliberately no joins, post-main sleeps or explicit directory cleanup here.
'''
            with TerminalHarness('--json',str(fixture),'--cache',':memory:',bootstrap=bootstrap) as terminal:
                terminal.read_until(b'STAGED_IMAGE_UI_READY')
                wait_for_file(heartbeat)
                started = time.perf_counter()
                terminal.write(b'\x1b[C' if failure else b'q')
                terminal.read_until(b'IMAGE_EXIT_FINAL=', timeout=3)
                self.assertEqual(terminal.wait(), 0)
                elapsed = time.perf_counter()-started
                report = json.loads(terminal.output.split(b'IMAGE_EXIT_FINAL=',1)[1].splitlines()[0])
                self.assertNotIn(b'ResourceWarning', terminal.output)
                self.assertNotIn(b'Traceback', terminal.output)
            before = heartbeat.read_bytes()
            time.sleep(.06)
            self.assertEqual(heartbeat.read_bytes(), before, 'owned cancelled helper survived interpreter exit')
            self.assertEqual(report['image_workers'], 1)
            self.assertTrue(report['image_non_daemon'], report)
            self.assertTrue(report['image_finished'], report)
            self.assertTrue(report['staging_unwound'], report)
            self.assertTrue(report['roots_removed'], report)
            self.assertEqual(report['caught'], 'controlled staged-image UI failure' if failure else '')
            self.assertLess(elapsed, 1, 'owned cancellation waited for the image helper deadline')
            return {**report, 'quit_or_error_to_process_exit_ms':round(elapsed*1000,3),
                    'injected_worker_cleanup_hold_ms':round(cleanup_hold*1000,3)}

    def test_quit_finishes_staging_before_interpreter_finalizers_without_test_joins(self):
        self.exercise()

    def test_caught_ui_error_finishes_staging_before_interpreter_finalizers_without_test_joins(self):
        self.exercise(failure=True)


if __name__ == '__main__':
    unittest.main()
