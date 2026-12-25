import gc
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import uuid
import weakref

import dashboard
import image_previews as previews
from test_dashboard import TerminalHarness
from test_image_previews import png


def pulse(path, nonce):
    return (
        'import json,os,time; from pathlib import Path\n'
        f'path=Path({str(path)!r}); scratch=path.with_suffix(".writing")\n'
        'deadline=time.monotonic()+10\n'
        'while time.monotonic()<deadline:\n'
        f'    scratch.write_text(json.dumps({{"pid":os.getpid(),"nonce":{nonce!r},"beat":time.time_ns()}}))\n'
        '    scratch.replace(path)\n    time.sleep(.02)\n'
    )


def wait_for_file(path):
    deadline = time.monotonic() + 3
    while not path.is_file() and time.monotonic() < deadline:
        time.sleep(.01)
    if not path.is_file():
        raise AssertionError('local test child did not start')
    return json.loads(path.read_text())


@unittest.skipUnless(os.name == 'posix', 'requires POSIX pipe selectors/process groups')
class ManagedImageProcessTests(unittest.TestCase):
    def test_success_drains_stdout_stderr_and_reaps_the_owned_child(self):
        manager, children = previews.PreviewProcesses(), []
        native = subprocess.Popen
        def spawn(*args, **kwargs):
            process = native(*args, **kwargs)
            children.append(process)
            return process
        with mock.patch.object(previews.subprocess, 'Popen', side_effect=spawn):
            result = manager.run([sys.executable, '-c', 'import sys; print("metadata"); print("warning",file=sys.stderr)'], timeout=3)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, 'metadata\n', 'warning\n'))
        self.assertFalse(manager._active)
        self.assertEqual(children[0].poll(), 0)
        self.assertTrue(children[0].stdout.closed and children[0].stderr.closed)
        manager.close()

    def test_discarded_stdout_and_binary_mode_have_standard_results(self):
        manager = previews.PreviewProcesses()
        try:
            result = manager.run([sys.executable, '-c', 'print("discard")'], stdout=subprocess.DEVNULL, timeout=3)
            self.assertIsNone(result.stdout)
            result = manager.run([sys.executable, '-c', 'print("bytes")'], text=False, timeout=3)
            self.assertEqual(result.stdout, b'bytes\n')
        finally:
            manager.close()

    def test_nonzero_exit_and_check_mode_leave_no_children(self):
        manager = previews.PreviewProcesses()
        command = [sys.executable, '-c', 'import sys; print("failed",file=sys.stderr); sys.exit(3)']
        try:
            result = manager.run(command, timeout=3)
            self.assertEqual((result.returncode, result.stderr), (3, 'failed\n'))
            with self.assertRaises(subprocess.CalledProcessError) as error:
                manager.run(command, timeout=3, check=True)
            self.assertEqual(error.exception.returncode, 3)
            self.assertFalse(manager._active)
        finally:
            manager.close()

    def test_stdout_and_stderr_budgets_stop_real_noisy_helpers(self):
        for descriptor, limit in ((1, previews.MAX_METADATA_BYTES), (2, previews.MAX_PROCESS_STDERR_BYTES)):
            with self.subTest(descriptor=descriptor):
                manager = previews.PreviewProcesses()
                started = time.monotonic()
                try:
                    with self.assertRaisesRegex(ValueError, 'byte limit'):
                        manager.run([sys.executable, '-c', f'import os,time; os.write({descriptor},b"x"*{limit + 65536}); time.sleep(10)'], timeout=3)
                    self.assertLess(time.monotonic() - started, 2)
                    self.assertFalse(manager._active)
                finally:
                    manager.close()

    def test_timeout_kills_and_reaps_a_real_stalled_helper(self):
        manager = previews.PreviewProcesses()
        started = time.monotonic()
        try:
            with self.assertRaises(subprocess.TimeoutExpired):
                manager.run([sys.executable, '-c', 'import time; time.sleep(10)'], timeout=.2)
            self.assertLess(time.monotonic() - started, 2)
            self.assertFalse(manager._active)
        finally:
            manager.close()

    def test_close_cancels_two_active_helpers_without_waiting_on_the_ui(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, errors = previews.PreviewProcesses(), []
            paths = [Path(directory) / f'{index}.json' for index in range(2)]
            def execute(path):
                try:
                    manager.run([sys.executable, '-c', pulse(path, str(path))], timeout=8)
                except BaseException as error:
                    errors.append(error)
            threads = [threading.Thread(target=execute, args=(path,)) for path in paths]
            try:
                for thread in threads:
                    thread.start()
                for path in paths:
                    state = wait_for_file(path)
                    os.kill(state['pid'], 0)
                started = time.monotonic()
                manager.close()
                self.assertLess(time.monotonic() - started, .2)
                for thread in threads:
                    thread.join(2)
                    self.assertFalse(thread.is_alive())
                self.assertEqual(len(errors), 2)
                self.assertTrue(all(isinstance(error, previews.PreviewCancelled) for error in errors))
                self.assertFalse(manager._active)
                for path in paths:
                    with self.assertRaises(ProcessLookupError):
                        os.kill(json.loads(path.read_text())['pid'], 0)
            finally:
                manager.close()
                for thread in threads:
                    thread.join(2)

    def test_timeout_stops_descendant_even_if_parent_has_already_exited(self):
        with tempfile.TemporaryDirectory() as directory:
            path, nonce = Path(directory) / 'child.json', uuid.uuid4().hex
            code = f'import subprocess,sys,os; child=subprocess.Popen([sys.executable,"-c",{pulse(path, nonce)!r}]); os._exit(0)'
            manager, errors = previews.PreviewProcesses(), []
            def execute():
                try:
                    manager.run([sys.executable, '-c', code], timeout=.6)
                except BaseException as error:
                    errors.append(error)
            thread = threading.Thread(target=execute)
            try:
                thread.start()
                before = wait_for_file(path)
                os.kill(before['pid'], 0)
                time.sleep(.06)
                self.assertGreater(json.loads(path.read_text())['beat'], before['beat'])
                thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertEqual(len(errors), 1)
                self.assertIsInstance(errors[0], subprocess.TimeoutExpired)
                after = json.loads(path.read_text())
                time.sleep(.08)
                self.assertEqual(json.loads(path.read_text()), after)
                self.assertFalse(manager._active)
            finally:
                manager.close()
                thread.join(2)

    def test_closed_manager_and_invalid_timeouts_never_spawn(self):
        manager = previews.PreviewProcesses()
        with mock.patch.object(previews.subprocess, 'Popen', side_effect=AssertionError('spawned')):
            for timeout in (None, -1, 0, float('nan'), float('inf')):
                with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                    manager.run(['ignored'], timeout=timeout)
            manager.close()
            manager.close()
            with self.assertRaises(previews.PreviewCancelled):
                manager.run(['ignored'], timeout=1)

    def test_finished_requests_do_not_retain_process_objects(self):
        manager, references = previews.PreviewProcesses(), []
        native = subprocess.Popen
        def spawn(*args, **kwargs):
            process = native(*args, **kwargs)
            references.append(weakref.ref(process))
            return process
        try:
            with mock.patch.object(previews.subprocess, 'Popen', side_effect=spawn):
                for _ in range(8):
                    manager.run([sys.executable, '-c', 'print("done")'], timeout=3)
            gc.collect()
            self.assertTrue(all(reference() is None for reference in references))
            self.assertFalse(manager._active)
        finally:
            manager.close()

    def test_finished_helper_pid_is_not_reaped_until_its_group_is_stopped(self):
        manager, statuses = previews.PreviewProcesses(), []
        original_stop = manager._stop
        def stop(process):
            status = previews.child_status.peek(process.pid)
            self.assertIsNotNone(status)
            self.assertIsNone(process.returncode)
            statuses.append(status)
            original_stop(process)
        try:
            with mock.patch.object(manager, '_stop', side_effect=stop):
                result = manager.run([sys.executable, '-c', 'import sys; sys.exit(3)'], timeout=3)
            self.assertEqual(result.returncode, 3)
            self.assertEqual(statuses, [3])
            self.assertFalse(manager._active)
        finally:
            manager.close()

    def test_signal_denial_is_ignored_only_for_an_exited_owned_helper(self):
        process = mock.Mock(pid=123)
        with mock.patch.object(previews.os, 'killpg', side_effect=PermissionError('denied')), \
             mock.patch.object(previews.PreviewProcesses, '_exit_status', return_value=0):
            previews.PreviewProcesses._stop(process)
        with mock.patch.object(previews.os, 'killpg', side_effect=PermissionError('denied')), \
             mock.patch.object(previews.PreviewProcesses, '_exit_status', return_value=None):
            with self.assertRaises(PermissionError):
                previews.PreviewProcesses._stop(mock.Mock(pid=456))


class PosterMetadataTests(unittest.TestCase):
    def test_preferred_thumbnail_is_used_not_video_url(self):
        packet = {'thumbnail': 'https://example.com/preferred.jpg', 'url': 'https://example.com/video.mp4',
                  'thumbnails': [{'url': 'https://example.com/other.jpg'}]}
        self.assertEqual(previews.thumbnail_url(json.dumps(packet)), packet['thumbnail'])

    def test_missing_preferred_thumbnail_uses_last_valid_supplied_poster(self):
        packet = {'thumbnails': [{'url': 'https://example.com/low.jpg'}, {'url': 'https://example.com/high.jpg'}]}
        self.assertEqual(previews.thumbnail_url(json.dumps(packet)), 'https://example.com/high.jpg')

    def test_non_http_and_credential_urls_cannot_be_selected(self):
        for url in ('file:///private/image', 'data:image/png,x', 'ftp://example.com/x',
                    'https://user:password@example.com/x', 'https://example.com/\nimage', '//example.com/x'):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, 'unavailable'):
                previews.thumbnail_url(json.dumps({'thumbnail': url}))

    def test_invalid_and_playlist_metadata_cannot_fetch_a_poster(self):
        for packet in ('not json', '[]', '{}', 'null', '{"entries":[]}',
                       '{"_type":"playlist","thumbnail":"https://example.com/x"}',
                       '{"_type":"multi_video","thumbnail":"https://example.com/x"}'):
            with self.subTest(packet=packet), self.assertRaises(ValueError):
                previews.thumbnail_url(packet)

    def test_metadata_byte_limit_and_url_length_are_enforced(self):
        for packet in (' ' * (previews.MAX_METADATA_BYTES + 1), json.dumps({'thumbnail': 'https://example.com/' + 'x' * 8200}), None):
            with self.subTest(size=len(packet) if packet else 0), self.assertRaises(ValueError):
                previews.thumbnail_url(packet)

    def test_only_one_bounded_poster_fetch_occurs_and_failure_cleans_staging(self):
        with tempfile.TemporaryDirectory() as directory:
            metadata = subprocess.CompletedProcess([], 0, stdout='{"thumbnail":"https://example.com/poster.jpg"}', stderr='')
            with mock.patch.object(dashboard.subprocess, 'run', return_value=metadata), \
                 mock.patch.object(dashboard, 'fetch_url', side_effect=ValueError('response exceeds 8 MiB')) as fetch:
                with self.assertRaisesRegex(ValueError, '8 MiB'):
                    dashboard.materialize_video_thumbnail('https://fixture.invalid/video', Path(directory))
            fetch.assert_called_once_with('https://example.com/poster.jpg')
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_real_poster_http_reader_rejects_declared_or_streamed_oversize(self):
        for declared in (False, True):
            with self.subTest(declared=declared), tempfile.TemporaryDirectory() as directory:
                class Response:
                    headers = {'Content-Length': str(dashboard.MAX_RESPONSE_BYTES + 1)} if declared else {}
                    reads = []
                    def __enter__(self): return self
                    def __exit__(self, *args): pass
                    def read(self, maximum):
                        self.reads.append(maximum)
                        return b'x' * maximum
                response = Response()
                metadata = subprocess.CompletedProcess([], 0, stdout='{"thumbnail":"https://example.com/poster.jpg"}', stderr='')
                opener = mock.Mock()
                opener.open.return_value = response
                with mock.patch.object(dashboard.subprocess, 'run', return_value=metadata), \
                     mock.patch.object(dashboard, 'validate_public_http_url'), \
                     mock.patch.object(dashboard.urllib.request, 'build_opener', return_value=opener):
                    with self.assertRaisesRegex(ValueError, '8 MiB'):
                        dashboard.materialize_video_thumbnail('https://fixture.invalid/video', Path(directory))
                self.assertEqual(response.reads, [] if declared else [dashboard.MAX_RESPONSE_BYTES + 1])
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_private_poster_destination_is_rejected_by_the_actual_fetch_path(self):
        with tempfile.TemporaryDirectory() as directory:
            metadata = subprocess.CompletedProcess([], 0, stdout='{"thumbnail":"http://127.0.0.1/private"}', stderr='')
            with mock.patch.object(dashboard.subprocess, 'run', return_value=metadata), \
                 mock.patch.object(dashboard.urllib.request, 'build_opener', side_effect=AssertionError('network opened')):
                with self.assertRaisesRegex(ValueError, 'non-public'):
                    dashboard.materialize_video_thumbnail('https://fixture.invalid/video', Path(directory))
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_closing_after_metadata_prevents_a_new_network_fetch(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = previews.PreviewProcesses()
            def metadata(*args, **kwargs):
                manager.close()
                return subprocess.CompletedProcess([], 0, stdout='{"thumbnail":"https://example.com/poster.jpg"}', stderr='')
            with mock.patch.object(manager, 'run', side_effect=metadata), \
                 mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('new fetch')):
                with self.assertRaises(previews.PreviewCancelled):
                    dashboard.materialize_video_thumbnail('https://fixture.invalid/video', Path(directory), manager)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_closing_during_fetch_prevents_conversion_and_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = previews.PreviewProcesses()
            def fetch(*args):
                manager.close()
                return png(20, 30)
            with mock.patch.object(dashboard, 'fetch_image_bytes', side_effect=fetch), \
                 mock.patch.object(dashboard, 'prepare_preview', side_effect=AssertionError('converter')):
                with self.assertRaises(previews.PreviewCancelled):
                    dashboard.materialize_image('https://example.com/image.png', Path(directory), manager)
            self.assertEqual(list(Path(directory).iterdir()), [])


@unittest.skipUnless(os.name == 'posix', 'requires POSIX PTY/process groups')
class ImageQuitIntegrationTests(unittest.TestCase):
    def exercise_exit(self, crash=False):
        with tempfile.TemporaryDirectory() as directory:
            root, nonce = Path(directory), uuid.uuid4().hex
            fixture, heartbeat = root / 'posts.json', root / 'heartbeat.json'
            fixture.write_text(json.dumps([{'title': 'Stalled poster', 'body': 'CHILD_EXIT_READY',
                                           'image': 'poster:https://fixture.invalid/video'}]))
            bootstrap = (
                'import dashboard,sys\n'
                f'command=[sys.executable,"-c",{pulse(heartbeat, nonce)!r}]\n'
                'dashboard.video_thumbnail_command=lambda *args: command\n'
            )
            if crash:
                bootstrap += (
                    'original_draw=dashboard.draw\n'
                    'def draw(*args,**kwargs):\n'
                    f'    if __import__("pathlib").Path({str(heartbeat)!r}).is_file():\n'
                    '        raise RuntimeError("controlled UI failure")\n'
                    '    return original_draw(*args,**kwargs)\n'
                    'dashboard.draw=draw\n'
                )
            bootstrap += 'dashboard.main()\n'
            try:
                with TerminalHarness('--json', str(fixture), '--cache', ':memory:', bootstrap=bootstrap) as terminal:
                    terminal.read_until(b'CHILD_EXIT_READY')
                    state = wait_for_file(heartbeat)
                    os.kill(state['pid'], 0)
                    terminal.write(b'\x1b[C' if crash else b'q')
                    self.assertEqual(terminal.wait(), 1 if crash else 0)
                    after = json.loads(heartbeat.read_text())
                    time.sleep(.08)
                    self.assertEqual(json.loads(heartbeat.read_text()), after)
                    self.assertNotIn(b'ResourceWarning', terminal.output)
            finally:
                if heartbeat.is_file():
                    state = json.loads(heartbeat.read_text())
                    if state['nonce'] == nonce and time.time_ns() - state['beat'] < 200_000_000:
                        try:
                            os.kill(state['pid'], signal.SIGKILL)
                        except ProcessLookupError:
                            pass

    def test_quit_stops_the_actual_thumbnail_child_instead_of_orphaning_it(self):
        self.exercise_exit()

    def test_uncaught_ui_error_still_stops_the_active_thumbnail_child(self):
        self.exercise_exit(crash=True)


if __name__ == '__main__':
    unittest.main()
