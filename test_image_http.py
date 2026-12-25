"""Binary image HTTP transport and cancellation; no accounts or live sites.

Real HTTP tests bind only an owned ephemeral loopback server. A test-only child
bootstrap admits that exact fixture origin; the production worker has no
private-address bypass flag. Restricted runners explicitly skip that fixture.
"""
from contextlib import ExitStack
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import socket
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import dashboard
import http_client
import image_http
import image_previews as previews
from test_dashboard import TerminalHarness
from test_http_cache import response
from test_image_previews import png


def packet(url='https://example.com/image.png', user_agent='ImageFixture/1.0'):
    return json.dumps({'url': url, 'user_agent': user_agent}, ensure_ascii=False).encode('utf-8')


def ui_probe_failure_details(root, terminal):
    """Inspect only the probe's own files/process; never hide its failure."""
    details = {'stages': sorted(path.name for path in root.glob('probe-*') if path.suffix != '.log')[:32],
               'terminal_tail': repr(bytes(terminal.output[-1200:]))}
    process = terminal.process
    details['returncode'] = process.poll()
    trace = root/'probe-stacks.log'
    try:
        if (details['returncode'] is None and trace.exists()
                and (root/'probe-trace-ready').exists() and hasattr(signal, 'SIGUSR1')):
            # A still-unreaped owned Popen PID cannot have been recycled.
            process.send_signal(signal.SIGUSR1)
            deadline = time.monotonic()+.2
            while trace.stat().st_size == 0 and time.monotonic() < deadline:
                time.sleep(.005)
        if trace.exists():
            with trace.open('rb') as handle:
                details['stacks'] = handle.read(12*1024).decode('utf-8',errors='replace')
        cleanup = root/'probe-cleanup.log'
        if cleanup.exists():
            with cleanup.open('rb') as handle:
                details['cleanup'] = handle.read(12*1024).decode('utf-8',errors='replace')
    except OSError as error:
        details['diagnostic_error'] = type(error).__name__
    return details


def wait_ui_probe_metrics(root, terminal):
    try:
        terminal.read_until(b'HTTP_UI_METRICS=', timeout=3)
    except AssertionError as error:
        details = ui_probe_failure_details(root,terminal)
        raise AssertionError(f'{error}; owned_probe_diagnostics={json.dumps(details)}') from error


class WorkerRequestTests(unittest.TestCase):
    def invoke(self, request, *, payload=b'\x00\xffPNG\x00'):
        output = io.BytesIO()
        with mock.patch.object(image_http.sys, 'stdin', mock.Mock(buffer=io.BytesIO(request))), \
             mock.patch.object(image_http.sys, 'stdout', mock.Mock(buffer=output)), \
             mock.patch.object(image_http, 'fetch_url', return_value=payload) as fetch:
            image_http.main()
        return output.getvalue(), fetch

    def test_request_and_response_are_binary_without_text_conversion(self):
        output, fetch = self.invoke(packet())
        self.assertEqual(output, b'\x00\xffPNG\x00')
        fetch.assert_called_once_with('https://example.com/image.png', headers={'User-Agent': 'ImageFixture/1.0'})

    def test_worker_reuses_the_actual_shared_fetch_function(self):
        self.assertIs(image_http.fetch_url, http_client.fetch_url)
        self.assertIs(dashboard.SourceNotModified, http_client.SourceNotModified)

    def test_request_size_is_checked_before_fetch(self):
        with mock.patch.object(image_http, 'fetch_url', side_effect=AssertionError('fetch')):
            with mock.patch.object(image_http.sys, 'stdin', mock.Mock(buffer=io.BytesIO(b'x' * (previews.MAX_REQUEST_BYTES + 1)))):
                with self.assertRaisesRegex(ValueError, '16 KiB'):
                    image_http.main()

    def test_schema_and_user_agent_controls_are_rejected_before_fetch(self):
        invalid = [[], None, {}, {'url': 'https://example.com'},
                   {'url': 'https://example.com', 'user_agent': 'test', 'allow_private': True},
                   {'url': 1, 'user_agent': 'test'}, {'url': 'https://example.com', 'user_agent': 1},
                   {'url': 'https://example.com', 'user_agent': 'x' * 1025}]
        invalid.extend({'url': 'https://example.com', 'user_agent': 'bad' + char + 'header'} for char in ('\r', '\n', '\x00'))
        for value in invalid:
            with self.subTest(value=value), \
                 mock.patch.object(image_http.sys, 'stdin', mock.Mock(buffer=io.BytesIO(json.dumps(value).encode()))), \
                 mock.patch.object(image_http, 'fetch_url', side_effect=AssertionError('fetch')):
                with self.assertRaises(ValueError):
                    image_http.main()

    def test_malformed_json_and_invalid_utf8_are_rejected(self):
        for payload in (b'not json', b'\xff', b'{'):
            with self.subTest(payload=payload), \
                 mock.patch.object(image_http.sys, 'stdin', mock.Mock(buffer=io.BytesIO(payload))):
                with self.assertRaises((ValueError, UnicodeError)):
                    image_http.main()


class SharedPolicyTests(unittest.TestCase):
    def invoke_shared(self, result):
        output = io.BytesIO()
        opener = mock.Mock()
        opener.open.return_value = result
        with mock.patch.object(image_http.sys, 'stdin', mock.Mock(buffer=io.BytesIO(packet()))), \
             mock.patch.object(image_http.sys, 'stdout', mock.Mock(buffer=output)), \
             mock.patch.object(http_client, 'validate_public_http_url'), \
             mock.patch.object(dashboard.urllib.request, 'build_opener', return_value=opener):
            image_http.main()
        return output.getvalue()

    def test_shared_gzip_reader_preserves_binary_body(self):
        payload = png(120, 80)
        self.assertEqual(self.invoke_shared(response(gzip.compress(payload), Content_Encoding='gzip')), payload)

    def test_declared_oversize_is_rejected_before_reading_body(self):
        result = response(b'body', Content_Length=str(dashboard.MAX_RESPONSE_BYTES + 1))
        result.read = mock.Mock(side_effect=AssertionError('body read'))
        with self.assertRaisesRegex(ValueError, '8 MiB'):
            self.invoke_shared(result)
        result.read.assert_not_called()
        self.assertTrue(result.closed)

    def test_shared_wire_and_decompressed_limits_are_not_weakened(self):
        for result in (response(b'x' * (dashboard.MAX_RESPONSE_BYTES + 1)),
                       response(gzip.compress(b'x' * (dashboard.MAX_RESPONSE_BYTES + 1)), Content_Encoding='gzip')):
            with self.subTest(encoded=result.headers.get('Content-Encoding')), self.assertRaisesRegex(ValueError, '8 MiB'):
                self.invoke_shared(result)
            self.assertTrue(result.closed)

    def test_production_child_rejects_private_addresses_and_file_urls(self):
        owner = previews.PreviewProcesses()
        self.addCleanup(owner.close)
        for url in ('http://127.0.0.1/image', 'http://[::1]/image', 'http://169.254.169.254/image', 'file:///no-file'):
            with self.subTest(url=url):
                result = owner.run(dashboard.image_http_command(), input=packet(url), text=False,
                                   timeout=5, max_stdout_bytes=dashboard.MAX_RESPONSE_BYTES)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, b'')
                self.assertIn(b'ValueError', result.stderr)
        self.assertFalse(owner._active)


class BinaryProcessTests(unittest.TestCase):
    def test_stdin_eof_binary_roundtrip_closes_all_pipes_and_reaps(self):
        owner, children = previews.PreviewProcesses(), []
        self.addCleanup(owner.close)
        original = subprocess.Popen
        def spawn(*args, **kwargs):
            process = original(*args, **kwargs)
            children.append(process)
            return process
        payload = b'\x00\xff\xfe' + 'unicode request'.encode() + b'\x00' * 3000
        with mock.patch.object(previews.subprocess, 'Popen', side_effect=spawn):
            result = owner.run([sys.executable, '-c', 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())'],
                               input=payload, text=False, timeout=3)
        self.assertEqual((result.returncode, result.stdout), (0, payload))
        self.assertEqual(children[0].returncode, 0)
        self.assertTrue(all(stream.closed for stream in (children[0].stdin, children[0].stdout, children[0].stderr)))
        self.assertFalse(owner._active)

    def test_empty_stdin_delivers_eof(self):
        owner = previews.PreviewProcesses()
        self.addCleanup(owner.close)
        result = owner.run([sys.executable, '-c', 'import sys; assert sys.stdin.buffer.read()==b""; print("EOF")'],
                           input=b'', timeout=3)
        self.assertEqual(result.stdout, 'EOF\n')

    def test_invalid_input_or_stdout_budget_cannot_spawn(self):
        owner = previews.PreviewProcesses()
        self.addCleanup(owner.close)
        cases = [{'input': 'text'}, {'input': bytearray(b'data')}, {'input': b'x' * (previews.MAX_REQUEST_BYTES + 1)}]
        cases.extend({'max_stdout_bytes': value} for value in (0, -1, True, 1.5, previews.MAX_SOURCE_BYTES + 1))
        with mock.patch.object(previews.subprocess, 'Popen', side_effect=AssertionError('spawn')):
            for kwargs in cases:
                with self.subTest(kwargs={key: type(value).__name__ for key, value in kwargs.items()}), self.assertRaises(ValueError):
                    owner.run(['unused'], timeout=1, **kwargs)

    def test_image_stdout_budget_accepts_binary_larger_than_metadata_limit(self):
        owner = previews.PreviewProcesses()
        self.addCleanup(owner.close)
        count = previews.MAX_METADATA_BYTES + 123
        result = owner.run([sys.executable, '-c', f'import sys; sys.stdout.buffer.write(b"\\x00\\xff"*{count//2}+b"x")'],
                           text=False, timeout=3, max_stdout_bytes=previews.MAX_SOURCE_BYTES)
        self.assertEqual(len(result.stdout), count)
        self.assertEqual(result.stdout[:2], b'\x00\xff')

    def test_image_stdout_budget_rejects_overflow_and_stops_child(self):
        owner = previews.PreviewProcesses()
        self.addCleanup(owner.close)
        with self.assertRaisesRegex(ValueError, 'byte limit'):
            owner.run([sys.executable, '-c', f'import sys,time; sys.stdout.buffer.write(b"x"*{previews.MAX_SOURCE_BYTES+1}); time.sleep(10)'],
                      text=False, timeout=3, max_stdout_bytes=previews.MAX_SOURCE_BYTES)
        self.assertFalse(owner._active)

    def test_nonreading_stdin_can_be_cancelled_without_waiting_for_child(self):
        owner, entered, errors = previews.PreviewProcesses(), threading.Event(), []
        self.addCleanup(owner.close)
        original = subprocess.Popen
        def spawn(*args, **kwargs):
            process = original(*args, **kwargs)
            entered.set()
            return process
        def execute():
            try:
                owner.run([sys.executable, '-c', 'import time; time.sleep(10)'],
                          input=b'x' * previews.MAX_REQUEST_BYTES, timeout=8)
            except BaseException as error:
                errors.append(error)
        thread = threading.Thread(target=execute)
        with mock.patch.object(previews.subprocess, 'Popen', side_effect=spawn):
            try:
                thread.start()
                self.assertTrue(entered.wait(2))
                started = time.monotonic()
                owner.close()
                self.assertLess(time.monotonic() - started, .2)
                thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertIsInstance(errors[0], previews.PreviewCancelled)
                self.assertFalse(owner._active)
            finally:
                owner.close()
                thread.join(2)


class ParentImageTransportTests(unittest.TestCase):
    def test_request_is_stdin_not_command_arguments(self):
        owner = previews.PreviewProcesses()
        self.addCleanup(owner.close)
        url = 'https://example.com/image?private_signature=fixture-not-a-secret'
        with mock.patch.object(dashboard, 'http_user_agent', return_value='ImageFixture/1.0'), \
             mock.patch.object(owner, 'run', return_value=subprocess.CompletedProcess([], 0, b'\xff\x00', b'')) as run:
            self.assertEqual(dashboard.fetch_image_bytes(url, owner), b'\xff\x00')
        command = run.call_args.args[0]
        self.assertEqual(command, dashboard.image_http_command())
        self.assertTrue(all(url not in argument for argument in command))
        self.assertEqual(json.loads(run.call_args.kwargs['input']), {'url': url, 'user_agent': 'ImageFixture/1.0'})
        self.assertEqual(run.call_args.kwargs['max_stdout_bytes'], dashboard.MAX_RESPONSE_BYTES)
        self.assertFalse(run.call_args.kwargs['text'])

    def test_direct_non_ui_fetch_keeps_existing_fetcher(self):
        with mock.patch.object(dashboard, 'fetch_url', return_value=b'body') as fetch:
            self.assertEqual(dashboard.fetch_image_bytes('https://example.com/image'), b'body')
        fetch.assert_called_once_with('https://example.com/image')

    def test_child_failure_is_not_image_data(self):
        owner = previews.PreviewProcesses()
        self.addCleanup(owner.close)
        with mock.patch.object(owner, 'run', return_value=subprocess.CompletedProcess([], 1, b'', b'ValueError: fixture failure')):
            with self.assertRaisesRegex(RuntimeError, 'fixture failure'):
                dashboard.fetch_image_bytes('https://example.com/image', owner)

    def test_cancelled_response_cannot_be_published(self):
        owner = previews.PreviewProcesses()
        owner.keep({'old'})
        self.addCleanup(owner.close)
        def run(*args, **kwargs):
            owner.keep({'new'})
            return subprocess.CompletedProcess([], 0, b'body', b'')
        with mock.patch.object(owner, 'run', side_effect=run):
            with self.assertRaises(previews.PreviewCancelled):
                owner.prepare('old', lambda url, directory, job: dashboard.fetch_image_bytes(url, job),
                              'https://example.com/image', Path('/unused'))
        self.assertFalse(owner._jobs)


class OwnedHTTPFixture:
    """One owned origin; slow bodies stay withheld until release or disconnect."""
    def __init__(self):
        self.payload = png(160, 90)
        self.started = [threading.Event(), threading.Event()]
        self.disconnected = [threading.Event(), threading.Event()]
        self.release = threading.Event()
        self.handler_threads = []
        self.requests = []
        self.user_agents = []
        self.release_timer = None
        self.response_etag = ''
        self.lock = threading.Lock()
        fixture = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                with fixture.lock:
                    fixture.handler_threads.append(threading.current_thread())
                    fixture.requests.append(self.path)
                    fixture.user_agents.append(self.headers.get('User-Agent'))
                try:
                    if self.path == '/redirect-private':
                        self.send_response(302)
                        self.send_header('Location', 'http://169.254.169.254/not-requested')
                        self.end_headers()
                        return
                    if self.path == '/declared-oversize':
                        self.send_response(200)
                        self.send_header('Content-Length', str(dashboard.MAX_RESPONSE_BYTES + 1))
                        self.end_headers()
                        return
                    if fixture.response_etag and self.headers.get('If-None-Match') == fixture.response_etag:
                        self.send_response(304)
                        self.send_header('ETag', fixture.response_etag)
                        self.end_headers()
                        return
                    data = gzip.compress(fixture.payload) if self.path == '/gzip' else fixture.payload
                    self.send_response(200)
                    if fixture.response_etag:
                        self.send_header('ETag', fixture.response_etag)
                    self.send_header('Content-Length', str(len(data)))
                    if self.path == '/gzip':
                        self.send_header('Content-Encoding', 'gzip')
                    self.end_headers()
                    if self.path.startswith('/slow/'):
                        index = int(self.path.rsplit('/', 1)[-1])
                        self.wfile.write(data[:8])
                        self.wfile.flush()
                        fixture.started[index].set()
                        self.connection.settimeout(.05)
                        deadline = time.monotonic() + 12
                        while not fixture.release.is_set() and time.monotonic() < deadline:
                            try:
                                if self.connection.recv(1, socket.MSG_PEEK) == b'':
                                    fixture.disconnected[index].set()
                                    return
                            except socket.timeout:
                                pass
                        self.wfile.write(data[8:])
                    else:
                        self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    if self.path.startswith('/slow/'):
                        fixture.disconnected[int(self.path.rsplit('/', 1)[-1])].set()
        try:
            self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        except PermissionError as error:
            raise unittest.SkipTest('restricted runner denies owned loopback fixture bind') from error
        self.server.daemon_threads = True
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .03})

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        if self.release_timer:
            self.release_timer.cancel()
            self.release_timer.join(2)
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        for thread in self.handler_threads:
            thread.join(2)
        assert not self.thread.is_alive() and not any(thread.is_alive() for thread in self.handler_threads)

    def release_after(self, seconds):
        self.release_timer = threading.Timer(seconds, self.release.set)
        self.release_timer.start()

    def helper_command(self):
        # Only this owned origin is admitted; all other URLs retain the actual
        # shared public-address guard. Production image_http.py has no bypass.
        code = (
            'import http_client,image_http,urllib.parse\n'
            'original=http_client.validate_public_http_url\n'
            f'origin={self.origin!r}\n'
            'def validate(url):\n'
            '    parsed=urllib.parse.urlsplit(url)\n'
            '    if parsed.scheme+"://"+parsed.netloc==origin:\n        return\n'
            '    return original(url)\n'
            'http_client.validate_public_http_url=validate\n'
            'try:\n    image_http.main()\n'
            'except Exception as error:\n    import sys; print(type(error).__name__+": "+str(error),file=sys.stderr); sys.exit(1)\n'
        )
        return [sys.executable, '-c', code]


def http_ui_probe(*, navigation='arrows', quit_during_read=False, blocking_baseline=False):
    """Actual HTTP, sips and curses/PTY, never native Ghostty or live sites."""
    with OwnedHTTPFixture() as fixture, tempfile.TemporaryDirectory(prefix='signal-dash-http-ui-') as directory:
        root = Path(directory)
        urls = [fixture.origin + ('/slow/' + str(index) if index < 2 else '/current/' + str(index)) for index in range(12)]
        items = [{'title': f'HTTP Post {index:03}', 'body': f'HTTP_BODY_{index:03}', 'image': url}
                 for index, url in enumerate(urls)]
        source = root / 'posts.json'
        source.write_text(json.dumps(items))
        bootstrap = (
            'import atexit,dashboard,faulthandler,json,os,signal,sys\nfrom pathlib import Path\n'
            'from test_cleanup_diagnostics import CleanupTrace\n'
            f'root=Path({str(root)!r})\n'
            'dashboard.PreviewProcesses._stop=staticmethod(CleanupTrace(root,dashboard.PreviewProcesses._stop))\n'
            'def mark(name): (root/("probe-"+name)).touch()\n'
            'if hasattr(signal,"SIGUSR1"):\n'
            '    trace_fd=os.open(root/"probe-stacks.log",os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)\n'
            '    faulthandler.register(signal.SIGUSR1,file=trace_fd,all_threads=True)\n'
            '    mark("trace-ready")\n'
            '    def close_trace():\n        faulthandler.unregister(signal.SIGUSR1)\n        os.close(trace_fd)\n'
            '    atexit.register(close_trace)\n'
            f'command={fixture.helper_command()!r}\n'
            'dashboard.image_http_command=lambda: command\n'
            'stats={"image_errors":0,"pending":0,"active":0}; workers=[]; shown=set()\n'
            'original_init,original_draw,original_show=dashboard.BackgroundWorker.__init__,dashboard.draw,dashboard.InlineImage.show\n'
            'def init(self,*args,**kwargs):\n    original_init(self,*args,**kwargs); workers.append(self)\n'
            'def draw(*args,**kwargs):\n'
            '    state=vars(sys._getframe(1).f_locals["self"])\n'
            '    stats["image_errors"]=max(stats["image_errors"],len(state["image_errors"]))\n'
            '    stats["pending"]=max(stats["pending"],len(state["image_worker"].pending))\n'
            '    stats["active"]=max(stats["active"],len(state["image_processes"]._active))\n'
            '    return original_draw(*args,**kwargs)\n'
            f'target=dashboard.hashlib.sha256({urls[9]!r}.encode()).hexdigest()+".png"\n'
            'def show(self,path,pane):\n'
            '    result=original_show(self,path,pane)\n'
            '    if Path(path).name==target and target not in shown:\n'
            '        shown.add(target); print("HTTP_SELECTED_IMAGE_READY",flush=True)\n'
            '    return result\n'
            'original_read=dashboard.InputReader.read\n'
            'def read(self,*args,**kwargs):\n'
            '    value=original_read(self,*args,**kwargs)\n'
            '    if value==ord("q"): mark("q-received")\n'
            '    return value\n'
            'dashboard.InputReader.read=read\n'
            'dashboard.BackgroundWorker.__init__,dashboard.draw,dashboard.InlineImage.show=init,draw,show\n'
            'dashboard.main()\n'
            'mark("ui-returned")\n'
            'for index,worker in enumerate(workers):\n'
            '    for number,thread in enumerate(worker.threads):\n'
            '        mark(f"join-{index}-{number}-started")\n'
            '        thread.join(2)\n'
            '        mark(f"join-{index}-{number}-"+("alive" if thread.is_alive() else "done"))\n'
            'stats["workers_closed"]=all(worker.closed and not worker.pending and not any(thread.is_alive() for thread in worker.threads) for worker in workers)\n'
            'mark("metrics-ready")\n'
            'print("HTTP_UI_METRICS="+json.dumps(stats),flush=True)\n'
        )
        if blocking_baseline:
            baseline = (
                'dashboard.source_transport.current=lambda:None  # preceding direct-HTTP baseline\n'
                'original_validate=dashboard.validate_public_http_url\n'
                f'origin={fixture.origin!r}\n'
                'def validate(url):\n'
                '    parsed=dashboard.urllib.parse.urlsplit(url)\n'
                '    if parsed.scheme+"://"+parsed.netloc==origin:\n        return\n'
                '    return original_validate(url)\n'
                'dashboard.validate_public_http_url=validate\n'
                'dashboard.fetch_image_bytes=lambda url,run=None: dashboard.fetch_url(url)\n'
            )
            bootstrap = bootstrap.replace('dashboard.main()\n', baseline + 'dashboard.main()\n')
        with TerminalHarness('--json', str(source), '--cache', ':memory:', bootstrap=bootstrap) as terminal:
            terminal.read_until(b'HTTP_BODY_000')
            if not all(event.wait(3) for event in fixture.started):
                raise AssertionError('two actual image HTTP reads did not start')
            if blocking_baseline:
                fixture.release_after(1.5)
            if quit_during_read:
                started = time.monotonic()
                terminal.write(b'q')
                wait_ui_probe_metrics(root,terminal)
                elapsed = (time.monotonic() - started) * 1000
                body_ms = image_ms = None
            else:
                terminal.select_source('json')
                started = time.monotonic()
                moves = b'\x1b[B' * 9 if navigation == 'arrows' else b'\x1b[<65;45;10M' * 3 + b'\x1b[<0;45;12M'
                terminal.write(b'\t' + moves)
                terminal.read_until(b'HTTP_BODY_009')
                body_ms = (time.monotonic() - started) * 1000
                terminal.read_until(b'HTTP_SELECTED_IMAGE_READY', timeout=3)
                image_ms = (time.monotonic() - started) * 1000
                quit_started = time.monotonic()
                terminal.write(b'q')
                wait_ui_probe_metrics(root,terminal)
                elapsed = (time.monotonic() - quit_started) * 1000
            if terminal.wait() != 0:
                raise AssertionError('HTTP fixture UI failed')
            if not blocking_baseline and not all(event.wait(1) for event in fixture.disconnected):
                raise AssertionError('stale HTTP clients stayed connected')
            stats = json.loads(terminal.output.split(b'HTTP_UI_METRICS=', 1)[1].splitlines()[0])
            cleanup = root/'probe-cleanup.log'
            cleanup_details = ''
            if cleanup.exists():
                with cleanup.open('rb') as handle:
                    cleanup_details = handle.read(12*1024).decode('utf-8',errors='replace')
            if not blocking_baseline:
                assert not fixture.release.is_set(), 'selected work waited for old response bodies'
            return {'navigation': navigation, 'quit_during_read': quit_during_read,
                    'blocking_baseline': blocking_baseline,
                    'selected_body_ms': round(body_ms, 2) if body_ms is not None else None,
                    'selected_image_command_ms': round(image_ms, 2) if image_ms is not None else None,
                    'quit_ms': round(elapsed, 2) if elapsed is not None else None,
                    'old_clients_disconnected': all(event.is_set() for event in fixture.disconnected),
                    'old_bodies_released': fixture.release.is_set(),
                    'resource_warning': b'ResourceWarning' in terminal.output, **stats,
                    'cleanup_diagnostics': cleanup_details,
                    'shutdown_stages': sorted(path.name for path in root.glob('probe-*') if path.suffix != '.log'),
                    'scope': 'Owned localhost stalled bodies, actual worker/sips/PTY. Image-command timing, not native pixels, public network, TLS or video FPS.'}


class RealImageHTTPTests(unittest.TestCase):
    def test_real_http_binary_and_gzip_responses_keep_the_requested_agent(self):
        with OwnedHTTPFixture() as fixture:
            owner = previews.PreviewProcesses()
            try:
                with mock.patch.object(dashboard, 'image_http_command', side_effect=fixture.helper_command), \
                     mock.patch.object(dashboard, 'http_user_agent', return_value='ImageFixture/1.0'):
                    self.assertEqual(dashboard.fetch_image_bytes(fixture.origin + '/current', owner), fixture.payload)
                    self.assertEqual(dashboard.fetch_image_bytes(fixture.origin + '/gzip', owner), fixture.payload)
                self.assertEqual(fixture.user_agents, ['ImageFixture/1.0', 'ImageFixture/1.0'])
                self.assertFalse(owner._active)
            finally:
                owner.close()

    def test_real_redirect_cannot_reach_a_private_nonfixture_address(self):
        with OwnedHTTPFixture() as fixture:
            owner = previews.PreviewProcesses()
            try:
                with mock.patch.object(dashboard, 'image_http_command', side_effect=fixture.helper_command):
                    with self.assertRaisesRegex(RuntimeError, 'non-public'):
                        dashboard.fetch_image_bytes(fixture.origin + '/redirect-private', owner)
                self.assertEqual(fixture.requests, ['/redirect-private'])
                self.assertFalse(owner._active)
            finally:
                owner.close()

    def test_real_oversize_header_fails_without_a_large_body(self):
        with OwnedHTTPFixture() as fixture:
            owner = previews.PreviewProcesses()
            try:
                with mock.patch.object(dashboard, 'image_http_command', side_effect=fixture.helper_command):
                    with self.assertRaisesRegex(RuntimeError, '8 MiB'):
                        dashboard.fetch_image_bytes(fixture.origin + '/declared-oversize', owner)
                self.assertFalse(owner._active)
            finally:
                owner.close()

    def test_supersession_interrupts_real_reads_and_current_image_finishes_before_release(self):
        with OwnedHTTPFixture() as fixture, tempfile.TemporaryDirectory(prefix='signal-dash-http-test-') as directory:
            owner, errors = previews.PreviewProcesses(), []
            owner.keep({'old-0', 'old-1'})
            def prepare(index):
                try:
                    owner.prepare('old-' + str(index), dashboard.materialize_image, fixture.origin + '/slow/' + str(index), Path(directory))
                except BaseException as error:
                    errors.append(error)
            threads = [threading.Thread(target=prepare, args=(index,)) for index in range(2)]
            with mock.patch.object(dashboard, 'image_http_command', side_effect=fixture.helper_command):
                try:
                    for thread in threads:
                        thread.start()
                    self.assertTrue(all(event.wait(3) for event in fixture.started))
                    started = time.monotonic()
                    owner.keep({'current'})
                    self.assertLess(time.monotonic() - started, .2)
                    for thread in threads:
                        thread.join(2)
                        self.assertFalse(thread.is_alive())
                    self.assertEqual(len(errors), 2)
                    self.assertTrue(all(isinstance(error, previews.PreviewCancelled) for error in errors))
                    self.assertTrue(all(event.wait(1) for event in fixture.disconnected))
                    self.assertFalse(fixture.release.is_set())
                    current = owner.prepare('current', dashboard.materialize_image, fixture.origin + '/current', Path(directory))
                    self.assertEqual(previews.png_dimensions(current), (160, 90))
                    self.assertEqual(len(list(Path(directory).iterdir())), 1)
                    self.assertFalse(owner._active or owner._jobs)
                finally:
                    owner.close()
                    for thread in threads:
                        thread.join(2)

    def test_close_does_not_wait_on_a_real_stalled_http_body(self):
        with OwnedHTTPFixture() as fixture:
            owner, errors = previews.PreviewProcesses(), []
            def read():
                try:
                    dashboard.fetch_image_bytes(fixture.origin + '/slow/0', owner)
                except BaseException as error:
                    errors.append(error)
            thread = threading.Thread(target=read)
            with mock.patch.object(dashboard, 'image_http_command', side_effect=fixture.helper_command):
                try:
                    thread.start()
                    self.assertTrue(fixture.started[0].wait(3))
                    started = time.monotonic()
                    owner.close()
                    self.assertLess(time.monotonic() - started, .2)
                    thread.join(2)
                    self.assertFalse(thread.is_alive())
                    self.assertIsInstance(errors[0], previews.PreviewCancelled)
                    self.assertTrue(fixture.disconnected[0].wait(1))
                    self.assertFalse(owner._active)
                finally:
                    owner.close()
                    thread.join(2)

    def test_deadline_stops_a_real_http_body_read_before_socket_timeout(self):
        with OwnedHTTPFixture() as fixture:
            owner = previews.PreviewProcesses()
            try:
                started = time.monotonic()
                with self.assertRaises(subprocess.TimeoutExpired):
                    owner.run(fixture.helper_command(), input=packet(fixture.origin + '/slow/0'),
                              text=False, timeout=2, max_stdout_bytes=dashboard.MAX_RESPONSE_BYTES)
                self.assertTrue(fixture.started[0].is_set())
                self.assertTrue(fixture.disconnected[0].wait(1))
                self.assertLess(time.monotonic() - started, 3)
                self.assertFalse(owner._active)
            finally:
                owner.close()

    def assert_ui_probe(self, **kwargs):
        result = http_ui_probe(**kwargs)
        self.assertFalse(result['cleanup_diagnostics'], 'owned helper signal denial: '+result['cleanup_diagnostics'])
        self.assertTrue(result['workers_closed'])
        self.assertTrue(result['old_clients_disconnected'])
        self.assertFalse(result['old_bodies_released'] or result['resource_warning'])
        self.assertEqual(result['image_errors'], 0)
        self.assertLessEqual(result['pending'], 3)
        self.assertLessEqual(result['active'], 2)
        for stage in ('probe-q-received','probe-ui-returned','probe-metrics-ready'):
            self.assertIn(stage,result['shutdown_stages'])
        return result

    def test_raw_arrows_prioritize_current_image_while_old_http_bodies_are_withheld(self):
        self.assert_ui_probe(navigation='arrows')

    def test_raw_wheel_prioritizes_current_image_while_old_http_bodies_are_withheld(self):
        self.assert_ui_probe(navigation='wheel')

    def test_q_closes_both_http_clients_and_image_workers_without_body_release(self):
        self.assertLess(self.assert_ui_probe(quit_during_read=True)['quit_ms'], 2000)


if __name__ == '__main__':
    unittest.main()
