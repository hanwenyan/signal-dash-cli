"""Selection must not wait for process creation or abandon child ownership."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import image_previews as previews


@unittest.skipUnless(os.name == 'posix', 'requires owned POSIX process helpers')
class PreviewLaunchTests(unittest.TestCase):
    def test_navigation_and_job_admission_do_not_wait_for_a_withheld_launch(self):
        manager = previews.PreviewProcesses()
        manager.keep({'old'})
        entered, release, navigated = (threading.Event() for _ in range(3))
        errors, tokens, admitted = [], [], []

        def spawn(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise AssertionError('test launch was never released')
            raise OSError('controlled launch failure; no child created')

        def prepare(url, directory, job):
            tokens.append(job)
            return job(['not-launched'], timeout=1)

        def execute():
            try:
                manager.prepare('old', prepare, 'url', Path('/unused'))
            except BaseException as error:
                errors.append(error)

        def navigate():
            try:
                manager.keep({'new'})
                # A new worker can acquire/release its token while the old
                # process constructor is withheld. No new process is needed.
                admitted.append(manager.prepare('new', lambda *args: 'current', 'url', Path('/unused')))
                manager.keep({'old'})
                navigated.set()
            except BaseException as error:
                errors.append(error)

        worker, selector = threading.Thread(target=execute), threading.Thread(target=navigate)
        try:
            with mock.patch.object(previews.subprocess, 'Popen', side_effect=spawn) as launch:
                worker.start()
                self.assertTrue(entered.wait(1), 'worker never entered process creation')
                selector.start()
                self.assertTrue(navigated.wait(.2), 'selection waited for process creation')
                self.assertFalse(release.is_set())
                self.assertTrue(tokens[0].cancelled.is_set(), 'returning to an identity revived its old job')
                self.assertEqual(admitted, ['current'])
                launch.assert_called_once()
                release.set()
                worker.join(2)
                selector.join(2)
            self.assertEqual([type(error) for error in errors], [OSError])
            self.assertFalse(manager._active)
            self.assertFalse(manager._jobs)
            fresh = manager.prepare('old', lambda url, directory, job: job, 'url', Path('/unused'))
            self.assertIsNot(fresh, tokens[0])
            fresh.check()
        finally:
            release.set()
            worker.join(2)
            if selector.ident is not None:
                selector.join(2)
            manager.close()
        self.assertFalse(worker.is_alive() or selector.is_alive())

    def test_close_keeps_ownership_until_an_in_progress_launch_returns(self):
        manager = previews.PreviewProcesses()
        entered, release, closing, closed = (threading.Event() for _ in range(4))
        errors = []

        def spawn(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise AssertionError('test launch was never released')
            raise OSError('controlled launch failure; no child created')

        def execute():
            try:
                manager.run(['not-launched'], timeout=1)
            except BaseException as error:
                errors.append(error)

        def close():
            closing.set()
            manager.close()
            closed.set()

        worker, closer = threading.Thread(target=execute), threading.Thread(target=close)
        try:
            with mock.patch.object(previews.subprocess, 'Popen', side_effect=spawn) as launch:
                worker.start()
                self.assertTrue(entered.wait(1))
                closer.start()
                self.assertTrue(closing.wait(1))
                self.assertTrue(manager._closed.wait(.2), 'close did not publish cancellation before waiting')
                self.assertFalse(closed.is_set(), 'close abandoned an in-progress process constructor')
                with self.assertRaises(previews.PreviewCancelled):
                    manager.run(['not-launched-again'], timeout=1)
                launch.assert_called_once()
                release.set()
                worker.join(2)
                closer.join(2)
            self.assertTrue(closed.is_set())
            self.assertEqual([type(error) for error in errors], [OSError])
            self.assertFalse(manager._active)
        finally:
            release.set()
            worker.join(2)
            if closer.ident is not None:
                closer.join(2)
            manager.close()
        self.assertFalse(worker.is_alive() or closer.is_alive())

    def test_cancelled_real_launch_is_reaped_without_sending_the_request(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-launch-') as directory:
            manager = previews.PreviewProcesses()
            manager.keep({'old'})
            root = Path(directory)
            received = root / 'request-received'
            code = ('import sys\nfrom pathlib import Path\n'
                    'payload=sys.stdin.buffer.read()\n'
                    f'if payload: Path({str(received)!r}).write_bytes(payload)\n')
            entered, release, navigated = (threading.Event() for _ in range(3))
            errors, children = [], []
            native = subprocess.Popen

            def spawn(*args, **kwargs):
                process = native(*args, **kwargs)
                children.append(process)
                entered.set()
                release.wait(3)
                return process

            def execute():
                try:
                    manager.prepare('old', lambda url, path, job: job(
                        [sys.executable, '-c', code], input=b'owned-test-request', timeout=4),
                        'url', root)
                except BaseException as error:
                    errors.append(error)

            def navigate():
                manager.keep({'new'})
                navigated.set()

            worker, selector = threading.Thread(target=execute), threading.Thread(target=navigate)
            try:
                with mock.patch.object(previews.subprocess, 'Popen', side_effect=spawn):
                    worker.start()
                    self.assertTrue(entered.wait(1))
                    selector.start()
                    self.assertTrue(navigated.wait(.2), 'navigation waited for the withheld child handle')
                    self.assertFalse(received.exists())
                    self.assertIsNone(children[0].poll())
                    release.set()
                    worker.join(2)
                    selector.join(2)
                self.assertEqual([type(error) for error in errors], [previews.PreviewCancelled])
                self.assertFalse(received.exists(), 'obsolete helper received its request')
                self.assertIsNotNone(children[0].returncode)
                self.assertTrue(all(stream.closed for stream in
                                    (children[0].stdin, children[0].stdout, children[0].stderr)))
                self.assertFalse(manager._active)
                self.assertFalse(manager._jobs)
            finally:
                release.set()
                worker.join(2)
                if selector.ident is not None:
                    selector.join(2)
                manager.close()
            self.assertFalse(worker.is_alive() or selector.is_alive())

    def test_close_accounts_for_a_real_child_whose_handle_has_not_returned(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-launch-close-') as directory:
            manager = previews.PreviewProcesses()
            received = Path(directory) / 'request-received'
            code = ('import sys\nfrom pathlib import Path\n'
                    'payload=sys.stdin.buffer.read()\n'
                    f'if payload: Path({str(received)!r}).write_bytes(payload)\n')
            entered, release, closed = (threading.Event() for _ in range(3))
            errors, children = [], []
            native = subprocess.Popen

            def spawn(*args, **kwargs):
                process = native(*args, **kwargs)
                children.append(process)
                entered.set()
                release.wait(3)
                return process

            def execute():
                try:
                    manager.run([sys.executable, '-c', code], input=b'owned-test-request', timeout=4)
                except BaseException as error:
                    errors.append(error)

            def close():
                manager.close()
                closed.set()

            worker, closer = threading.Thread(target=execute), threading.Thread(target=close)
            try:
                with mock.patch.object(previews.subprocess, 'Popen', side_effect=spawn) as launch:
                    worker.start()
                    self.assertTrue(entered.wait(1))
                    closer.start()
                    self.assertTrue(manager._closed.wait(.2))
                    self.assertFalse(closed.is_set(), 'close abandoned the withheld child handle')
                    self.assertIsNone(children[0].poll())
                    release.set()
                    worker.join(2)
                    closer.join(2)
                    launch.assert_called_once()
                self.assertTrue(closed.is_set())
                self.assertEqual([type(error) for error in errors], [previews.PreviewCancelled])
                self.assertFalse(received.exists(), 'closed manager sent a new request')
                self.assertIsNotNone(children[0].returncode)
                self.assertTrue(all(stream.closed for stream in
                                    (children[0].stdin, children[0].stdout, children[0].stderr)))
                self.assertFalse(manager._active)
            finally:
                release.set()
                worker.join(2)
                if closer.ident is not None:
                    closer.join(2)
                manager.close()
            self.assertFalse(worker.is_alive() or closer.is_alive())

    def test_expired_launch_does_not_send_a_late_request(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-launch-expired-') as directory:
            manager = previews.PreviewProcesses()
            received = Path(directory) / 'request-received'
            code = ('import sys\nfrom pathlib import Path\n'
                    'payload=sys.stdin.buffer.read()\n'
                    f'if payload: Path({str(received)!r}).write_bytes(payload)\n')
            clock, children = [0.0], []
            native = subprocess.Popen

            def spawn(*args, **kwargs):
                process = native(*args, **kwargs)
                children.append(process)
                clock[0] = 2.0
                return process

            try:
                with mock.patch.object(previews.subprocess, 'Popen', side_effect=spawn), \
                     mock.patch.object(previews.time, 'monotonic', side_effect=lambda: clock[0]):
                    with self.assertRaises(subprocess.TimeoutExpired):
                        manager.run([sys.executable, '-c', code], input=b'owned-test-request', timeout=1)
                self.assertFalse(received.exists(), 'expired helper received its request')
                self.assertIsNotNone(children[0].returncode)
                self.assertTrue(all(stream.closed for stream in
                                    (children[0].stdin, children[0].stdout, children[0].stderr)))
                self.assertFalse(manager._active)
            finally:
                manager.close()
