"""Generated protocol fixtures and owned-loopback source cancellation only."""
import base64
import contextlib
import io
import json
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from pathlib import Path
import unittest
from unittest import mock
import urllib.error

import dashboard
import http_client
import source_http_worker as child
import source_transport
from test_image_http import OwnedHTTPFixture

URL = 'https://example.com/feed'
META = {'reusable':'1', 'etag':'"fixture"', 'last_modified':'', 'invalid_validator':''}


def request(**changes):
    value = {'url':URL, 'headers':{}, 'data':None, 'max_bytes':1024,
             'allow_redirects':True, 'user_agent':'Owned fixture', 'want_metadata':True}
    value.update(changes)
    return json.dumps(value).encode()


def result(status='ok', *, body=b'OWNED_BINARY\x00\xff', metadata=None, code=None, error_type=None):
    value = {'status':status, 'metadata':META if metadata is None else metadata}
    if code is not None:
        value['code'] = code
    if error_type is not None:
        value['error_type'] = error_type
    return subprocess.CompletedProcess([], 0 if status in {'ok','not_modified'} else 1,
                                       body, json.dumps(value).encode())


class WorkerProtocolTests(unittest.TestCase):
    def invoke(self, payload, fetch):
        stdout, stderr = io.BytesIO(), io.BytesIO()
        streams = SimpleNamespace(stdin=SimpleNamespace(buffer=io.BytesIO(payload)),
                                  stdout=SimpleNamespace(buffer=stdout), stderr=SimpleNamespace(buffer=stderr))
        with mock.patch.object(child,'sys',streams), mock.patch.object(child.http_client,'fetch_url',side_effect=fetch) as call:
            code = child.main()
        return code, stdout.getvalue(), json.loads(stderr.getvalue()), call

    def test_full_binary_body_metadata_headers_and_post_data_use_shared_transport(self):
        def fetch(url, **options):
            self.assertEqual(url,URL)
            self.assertEqual(options['data'],b'fixture=owned')
            self.assertEqual(options['headers'],{'Cache-Control':'no-cache'})
            self.assertFalse(options['allow_redirects'])
            self.assertEqual(options['_user_agent'],'Owned fixture')
            options['response_metadata'].update(META)
            return b'BINARY\x00\xff'
        payload = request(data=base64.b64encode(b'fixture=owned').decode(),
                          headers={'Cache-Control':'no-cache'}, allow_redirects=False)
        code, body, status, call = self.invoke(payload,fetch)
        self.assertEqual((code,body,status),(0,b'BINARY\x00\xff',{'status':'ok','metadata':META}))
        call.assert_called_once()

    def test_304_has_no_body_and_carries_only_safe_metadata(self):
        def fetch(url, **options):
            options['response_metadata'].update(META)
            raise http_client.SourceNotModified
        code, body, status, call = self.invoke(request(),fetch)
        self.assertEqual((code,body,status),(0,b'',{'status':'not_modified','metadata':META}))

    def test_http_failure_keeps_the_code_without_echoing_url_or_error_body(self):
        error = urllib.error.HTTPError(URL,404,'FIXTURE_PRIVATE_ERROR',{},None)
        try:
            code, body, status, call = self.invoke(request(),error)
            self.assertEqual((code,body,status),(1,b'',{'status':'http_error','metadata':{},'code':404}))
            self.assertNotIn('FIXTURE_PRIVATE_ERROR',str(status))
            self.assertNotIn(URL,str(status))
        finally:
            error.close()

    def test_other_failures_expose_only_the_exception_class(self):
        code, body, status, call = self.invoke(request(),ValueError('FIXTURE_SECRET_SENTINEL'))
        self.assertEqual((code,body,status),(1,b'',{'status':'error','metadata':{},'error_type':'ValueError'}))
        self.assertNotIn('FIXTURE_SECRET_SENTINEL',str(status))

    def test_direct_and_url_wrapped_timeouts_keep_their_type_without_error_text(self):
        for error in (TimeoutError('PRIVATE_TIMEOUT'), urllib.error.URLError(TimeoutError('PRIVATE_TIMEOUT'))):
            with self.subTest(kind=type(error).__name__):
                code,body,status,_ = self.invoke(request(),error)
                self.assertEqual((code,body,status),(1,b'',{'status':'error','metadata':{},'error_type':'TimeoutError'}))
                self.assertNotIn('PRIVATE_TIMEOUT',str(status))

    def test_without_metadata_keeps_unconditional_fetch_semantics(self):
        def fetch(url, **options):
            self.assertIsNone(options['response_metadata'])
            return b'OWNED'
        code, body, status, call = self.invoke(request(want_metadata=False,user_agent=''),fetch)
        self.assertEqual((code,body,status),(0,b'OWNED',{'status':'ok','metadata':{}}))

    def test_bad_request_fields_controls_and_budgets_fail_before_fetch(self):
        cases = [request(extra_field=True), request(_validator='fixture'), request(max_bytes=True),
                 request(max_bytes=0), request(max_bytes=http_client.MAX_RESPONSE_BYTES+1),
                 request(allow_redirects=1), request(want_metadata=1), request(url=URL+'\nprivate'),
                 request(headers={'User-Agent':'injected\r\nvalue'}), request(headers={'Bad:Key':'value'}),
                 request(user_agent='injected\nvalue'), request(data='not base64!'),
                 b'[]', b'{', b'X'*(child.MAX_REQUEST_BYTES+1)]
        for payload in cases:
            with self.subTest(payload_length=len(payload)):
                code, body, status, call = self.invoke(payload,b'unreachable')
                self.assertEqual((code,body,status['status']),(1,b'','error'))
                call.assert_not_called()

    def test_child_has_no_ui_config_or_database_imports(self):
        command = [sys.executable,'-W','error::ResourceWarning','-c',
                   'import source_http_worker,sys,json; print(json.dumps([x for x in ("dashboard","curses","sqlite3","source_transport","image_previews") if x in sys.modules]))']
        completed = subprocess.run(command,capture_output=True,text=True,timeout=5,check=True)
        self.assertEqual(json.loads(completed.stdout),[])
        self.assertEqual(completed.stderr,'')


class ParentProtocolTests(unittest.TestCase):
    def tearDown(self):
        self.assertIsNone(source_transport.current())

    def test_body_metadata_and_request_are_binary_and_secrets_stay_out_of_argv(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner, \
             mock.patch.object(owner.processes,'run',return_value=result()) as run:
            metadata = {}
            body = owner.fetch(URL,headers={'User-Agent':'FIXTURE_CONTACT'},data=b'FIXTURE_DATA',response_metadata=metadata)
        self.assertEqual(body,b'OWNED_BINARY\x00\xff')
        self.assertEqual(metadata,META)
        command = run.call_args.args[0]
        self.assertNotIn(URL,' '.join(command))
        self.assertNotIn('FIXTURE_CONTACT',' '.join(command))
        self.assertNotIn('FIXTURE_DATA',' '.join(command))
        encoded = run.call_args.kwargs['input']
        self.assertIsInstance(encoded,bytes)
        self.assertEqual(json.loads(encoded)['headers'],{'User-Agent':'FIXTURE_CONTACT'})
        self.assertEqual(run.call_args.kwargs['max_stdout_bytes'],http_client.MAX_RESPONSE_BYTES)
        self.assertFalse(run.call_args.kwargs['text'])

    def test_matching_304_maps_to_the_shared_exception_without_a_payload(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner, \
             mock.patch.object(owner.processes,'run',return_value=result('not_modified',body=b'')):
            metadata = {}
            with self.assertRaises(http_client.SourceNotModified):
                owner.fetch(URL,response_metadata=metadata)
            self.assertEqual(metadata,META)
            with self.assertRaisesRegex(ValueError,'unexpected source HTTP 304'):
                owner.fetch(URL)

    def test_http_failure_preserves_404_fallback_type_and_closes_its_error_handle(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner, \
             mock.patch.object(owner.processes,'run',return_value=result('http_error',body=b'',metadata={},code=404)):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                owner.fetch(URL)
            self.assertEqual(caught.exception.code,404)
            self.assertTrue(caught.exception.closed)

    def test_deadline_and_cancellation_do_not_publish_response_metadata(self):
        for error, expected in ((subprocess.TimeoutExpired([],20),TimeoutError),
                                (source_transport.PreviewCancelled('fixture'),source_transport.SourceCancelled)):
            with self.subTest(error=type(error)), contextlib.closing(source_transport.SourceTransport()) as owner, \
                 mock.patch.object(owner.processes,'run',side_effect=error):
                metadata = {'keep':'existing'}
                with self.assertRaises(expected):
                    owner.fetch(URL,response_metadata=metadata)
                self.assertEqual(metadata,{'keep':'existing'})

    def test_child_kernel_expiry_is_a_timeout_not_a_malformed_response(self):
        expired = subprocess.CompletedProcess([], -signal.SIGALRM, b'', b'')
        with contextlib.closing(source_transport.SourceTransport()) as owner, \
             mock.patch.object(owner.processes,'run',return_value=expired):
            metadata = {}
            with self.assertRaises(TimeoutError):
                owner.fetch(URL,response_metadata=metadata)
            self.assertEqual(metadata,{})

    def test_error_frames_are_sanitized_and_do_not_publish_metadata(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner, \
             mock.patch.object(owner.processes,'run',return_value=result('error',body=b'',metadata={},error_type='ValueError')):
            metadata = {}
            with self.assertRaisesRegex(RuntimeError,'ValueError'):
                owner.fetch(URL,response_metadata=metadata)
            self.assertEqual(metadata,{})

    def test_typed_child_timeout_is_not_flattened_into_a_generic_runtime_error(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner, \
             mock.patch.object(owner.processes,'run',return_value=result('error',body=b'',metadata={},error_type='TimeoutError')):
            metadata={}
            with self.assertRaises(TimeoutError):
                owner.fetch(URL,response_metadata=metadata)
            self.assertEqual(metadata,{})

    def test_malformed_status_return_codes_extra_fields_or_partial_bodies_are_rejected(self):
        values = [subprocess.CompletedProcess([],0,b'body',b'not JSON'),
                  subprocess.CompletedProcess([],0,b'body',b'[]'),
                  subprocess.CompletedProcess([],0,b'body',b'X'*(source_transport.MAX_STATUS_BYTES+1)),
                  result('not_modified',body=b'partial'),
                  result('http_error',body=b'',metadata={},code=True),
                  result('error',body=b'',metadata={},error_type='FIXTURE_SECRET extra words'),
                  result(metadata={'etag':'"missing other fields"'}),
                  result(metadata={}),
                  result(metadata={**META,'etag':'"bad\nvalue"'}),
                  result(metadata={**META,'private':'fixture'})]
        bad_code = result()
        bad_code.returncode = 1
        values.append(bad_code)
        bool_code = result('http_error',body=b'',metadata={},code=404)
        bool_code.returncode = True
        values.append(bool_code)
        for value in values:
            with self.subTest(stderr_length=len(value.stderr)), contextlib.closing(source_transport.SourceTransport()) as owner, \
                 mock.patch.object(owner.processes,'run',return_value=value):
                metadata = {}
                with self.assertRaises(ValueError):
                    owner.fetch(URL,response_metadata=metadata)
                self.assertEqual(metadata,{})

    def test_oversize_stdin_and_nonbyte_data_never_spawn(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner, mock.patch.object(owner.processes,'run') as run:
            for options in ({'headers':{'Oversize':'X'*20000}}, {'data':'not bytes'}):
                with self.assertRaises(ValueError):
                    owner.fetch(URL,**options)
            run.assert_not_called()

    def test_oversize_raw_fields_are_rejected_before_encoding_or_spawning(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner, \
             mock.patch.object(owner.processes,'run') as run, \
             mock.patch.object(source_transport.base64,'b64encode') as encode, \
             mock.patch.object(source_transport.json,'dumps') as serialize:
            for options in ({'data':b'X'*(source_transport.MAX_REQUEST_BYTES+1)},
                            {'headers':{'Oversize':'X'*5000}}, {'url':URL+'X'*9000},
                            {'user_agent':'X'*5000}):
                url = options.pop('url',URL)
                with self.assertRaises(ValueError):
                    owner.fetch(url,**options)
            encode.assert_not_called()
            serialize.assert_not_called()
            run.assert_not_called()

    def test_contexts_nest_and_reset_after_failure_without_cross_thread_state(self):
        with contextlib.closing(source_transport.SourceTransport()) as first, \
             contextlib.closing(source_transport.SourceTransport()) as second:
            with first.activate():
                self.assertIs(source_transport.current(),first)
                with self.assertRaises(ValueError), second.activate():
                    self.assertIs(source_transport.current(),second)
                    raise ValueError('fixture')
                self.assertIs(source_transport.current(),first)
                seen = []
                thread = threading.Thread(target=lambda: seen.append(source_transport.current()))
                thread.start()
                thread.join(2)
                self.assertEqual(seen,[None])

    def test_deadline_values_are_finite_positive_and_bounded(self):
        for value in (0,-1,21,121,float('nan'),float('inf'),'20'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                source_transport.SourceTransport(timeout=value)

    def test_facade_routes_only_worker_context_to_the_owned_transport(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner, \
             mock.patch.object(owner,'fetch',return_value=b'owned') as fetch, \
             mock.patch.object(dashboard.http_client,'fetch_url',return_value=b'sync') as direct:
            self.assertEqual(dashboard.fetch_url(URL),b'sync')
            with owner.activate():
                self.assertEqual(dashboard.fetch_url(URL),b'owned')
            direct.assert_called_once()
            fetch.assert_called_once()


class ConnectedRequestClock:
    """Start only this test's owner deadline once HTTP is established.

    Helper/process/HTTP clocks remain real. Startup has a separate bounded
    readiness guard; another test exercises refresh_once's real startup budget.
    """
    def __init__(self, ready, *, clock=time.monotonic, setup_seconds=5):
        self.ready, self.clock, self.setup_seconds = ready, clock, setup_seconds
        self.base = clock()
        self.connected_at = None

    def monotonic(self):
        now = self.clock()
        if self.connected_at is None:
            if self.ready.is_set():
                self.connected_at = now
            elif now - self.base >= self.setup_seconds:
                raise AssertionError('owned HTTP fixture did not become ready before setup deadline')
            return self.base
        return self.base + now - self.connected_at

    def __getattr__(self, name):
        return getattr(time, name)


class ConnectedRequestClockTests(unittest.TestCase):
    def test_setup_is_frozen_then_connected_time_advances_by_real_elapsed_time(self):
        now, ready = [100.0], threading.Event()
        clock = ConnectedRequestClock(ready, clock=lambda: now[0], setup_seconds=5)
        self.assertEqual(clock.monotonic(), 100)
        now[0] = 102
        self.assertEqual(clock.monotonic(), 100)
        ready.set()
        self.assertEqual(clock.monotonic(), 100)
        now[0] = 102.5
        self.assertEqual(clock.monotonic(), 100.5)
        now[0] = 104
        self.assertEqual(clock.monotonic(), 102)

    def test_setup_cannot_wait_indefinitely_for_a_broken_fixture(self):
        now = [100.0]
        clock = ConnectedRequestClock(threading.Event(), clock=lambda: now[0], setup_seconds=5)
        now[0] = 104.999
        self.assertEqual(clock.monotonic(), 100)
        now[0] = 105
        with self.assertRaisesRegex(AssertionError, 'setup deadline'):
            clock.monotonic()

    def test_proxy_is_module_local_and_keeps_non_deadline_time_operations(self):
        monotonic = time.monotonic
        process_time = source_transport.PreviewProcesses.run.__globals__['time']
        clock = ConnectedRequestClock(threading.Event())
        with mock.patch.object(dashboard, 'time', clock):
            self.assertIs(dashboard.time, clock)
            self.assertIs(time.monotonic, monotonic)
            self.assertIs(process_time.monotonic, monotonic)
            self.assertIs(dashboard.time.time, time.time)
            self.assertIs(dashboard.time.sleep, time.sleep)


@contextlib.contextmanager
def capture_headless_owners():
    """Retain only fixture-owned handles; always clean up if an assertion fails."""
    workers, processes = [], []
    original_init, original_popen = dashboard.BackgroundWorker.__init__, subprocess.Popen

    def init(worker, *args, **kwargs):
        original_init(worker, *args, **kwargs)
        workers.append(worker)

    def popen(*args, **kwargs):
        process = original_popen(*args, **kwargs)
        processes.append(process)
        return process

    with mock.patch.object(dashboard.BackgroundWorker, '__init__', init), \
         mock.patch.object(subprocess, 'Popen', popen):
        try:
            yield workers, processes
        finally:
            for worker in workers:
                worker.close()
                for thread in worker.threads:
                    thread.join(2)


def helper_for(fixture, self_deadline=None, *, startup_delay=0, startup_gate=None):
    code = ''
    if startup_delay:
        code += f'import time; time.sleep({startup_delay!r})\n'
    if startup_gate is not None:
        code += ('import time\nfrom pathlib import Path\n'
                 f'gate=Path({str(startup_gate)!r})\n'
                 'setup_deadline=time.monotonic()+5\n'
                 'while not gate.exists():\n'
                 '    if time.monotonic()>=setup_deadline:\n'
                 '        raise TimeoutError("owned bootstrap gate was not released")\n'
                 '    time.sleep(.005)\n')
    code += ('import http_client,source_http_worker,urllib.parse,sys\n'
            'original=http_client.validate_public_http_url\n'
            f'origin={fixture.origin!r}\n'
            'def validate(url):\n'
            '    value=urllib.parse.urlsplit(url)\n'
            '    if value.scheme+"://"+value.netloc==origin:\n        return\n'
            '    return original(url)\n'
            'http_client.validate_public_http_url=validate\n')
    if self_deadline is not None:
        code += f'source_http_worker.arm_deadline({self_deadline!r})\n'
    code += (
            'sys.exit(source_http_worker.main())\n')
    return [sys.executable,'-W','error::ResourceWarning','-c',code]


class RealSourceHTTPTests(unittest.TestCase):
    def assert_headless_owners_closed(self, workers, processes):
        self.assertEqual(len(workers), 1)
        for worker in workers:
            # Check before fixture cleanup, so cleanup cannot mask a missing
            # production close. Join only the already-cancelled owned workers.
            self.assertTrue(worker.closed)
            self.assertFalse(worker.pending)
            for thread in worker.threads:
                thread.join(2)
            self.assertFalse(any(thread.is_alive() for thread in worker.threads))
            self.assertFalse(worker._source_transport.processes._active)
        for process in processes:
            self.assertIsNotNone(process.returncode)
            self.assertTrue(all(stream is None or stream.closed
                                for stream in (process.stdin, process.stdout, process.stderr)))

    def test_kernel_deadline_stops_a_child_without_the_parent_supervisor(self):
        with OwnedHTTPFixture() as fixture:
            with subprocess.Popen(helper_for(fixture,self_deadline=.7),stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True) as process:
                before = time.monotonic()
                body, status = process.communicate(request(url=fixture.origin+'/slow/0'),timeout=3)
                self.assertEqual(process.returncode,-signal.SIGALRM)
                self.assertEqual((body,status),(b'',b''))
                self.assertTrue(fixture.started[0].is_set())
                self.assertLess(time.monotonic()-before,2)
                self.assertTrue(fixture.disconnected[0].wait(1))
                self.assertFalse(fixture.release.is_set())

    def test_real_refresh_304_and_commit_keep_full_content_and_flags(self):
        with OwnedHTTPFixture() as fixture, contextlib.closing(source_transport.SourceTransport()) as owner, \
             contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection, \
             mock.patch.object(source_transport,'helper_command',return_value=helper_for(fixture)):
            fixture.payload = b'<rss><channel><item><title>OWNED_RELEASE</title><link>https://example.com/release</link><description>OWNED_FULL_BODY_END</description></item></channel></rss>'
            fixture.response_etag = '"owned-304"'
            source = {'id':'owned','title':'Owned','type':'rss','url':fixture.origin+'/current'}
            with owner.activate():
                first = dashboard.refresh_source(source)
            self.assertIn('OWNED_FULL_BODY_END',first.items[0]['body'])
            dashboard.commit_source_refresh(connection,source,first)
            item = dashboard.cached_items(connection,source['id'])[0]
            dashboard.set_item_flag(connection,source['id'],item,'read',True)
            dashboard.set_item_flag(connection,source['id'],item,'saved',True)
            before = connection.execute('SELECT * FROM items').fetchall()
            dashboard.load_source_state(connection,source)
            state = {field:source.get('_'+field,'') for field in dashboard.HTTP_STATE_FIELDS}
            with owner.activate():
                second = dashboard.refresh_source(source,state)
            self.assertIsNone(second.items)
            self.assertEqual(second.etag,'"owned-304"')
            dashboard.commit_source_refresh(connection,source,second)
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)
            self.assertEqual(fixture.requests,['/current','/current'])
            self.assertFalse(owner.processes._active)

    def test_headless_deadline_disconnects_http_and_preserves_last_good_cache(self):
        # Deliberately exceed the .5-second budget during setup too. This test
        # is specifically about cancellation after HTTP connects, not startup.
        for delay in (0, .75):
            with self.subTest(startup_delay=delay), OwnedHTTPFixture() as fixture, \
                 contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection, \
                 mock.patch.object(source_transport, 'helper_command',
                                   return_value=helper_for(fixture, startup_delay=delay)), \
                 mock.patch.object(dashboard, 'time', ConnectedRequestClock(fixture.started[0])), \
                 capture_headless_owners() as (workers, processes):
                source = {'id':'owned','title':'Owned','type':'rss','url':fixture.origin+'/slow/0'}
                dashboard.cache_items(connection,source['id'],[{'title':'SAVED_OWNED','body':'OWNED_CACHE_END'}])
                item = dashboard.cached_items(connection,source['id'])[0]
                dashboard.set_item_flag(connection,source['id'],item,'saved',True)
                before = connection.execute('SELECT * FROM items').fetchall()
                report = dashboard.refresh_once(connection,[source],timeout_seconds=.5)
                self.assertEqual((report['status'],report['timed_out'],report['attempted']),('partial',1,1))
                self.assertTrue(fixture.started[0].is_set())
                self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)
                self.assertTrue(fixture.disconnected[0].wait(1))
                self.assertEqual(len(processes), 1)
                self.assert_headless_owners_closed(workers, processes)
                self.assertFalse(fixture.release.is_set())

    def test_real_headless_deadline_includes_unreleased_helper_bootstrap(self):
        with OwnedHTTPFixture() as fixture, tempfile.TemporaryDirectory() as directory, \
             contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            gate = Path(directory) / 'bootstrap-release'
            source = {'id':'owned','title':'Owned','type':'rss','url':fixture.origin+'/slow/0'}
            dashboard.cache_items(connection,source['id'],[{'title':'SAVED_OWNED','body':'OWNED_CACHE_END'}])
            item = dashboard.cached_items(connection,source['id'])[0]
            dashboard.set_item_flag(connection,source['id'],item,'saved',True)
            before = connection.execute('SELECT * FROM items').fetchall()
            with mock.patch.object(source_transport, 'helper_command',
                                   return_value=helper_for(fixture, startup_gate=gate)), \
                 capture_headless_owners() as (workers, processes):
                started = time.monotonic()
                report = dashboard.refresh_once(connection,[source],timeout_seconds=.5)
                self.assertLess(time.monotonic() - started, 2.5)
                self.assertEqual((report['status'],report['timed_out'],report['attempted']),('partial',1,1))
                self.assertFalse(fixture.started[0].is_set())
                self.assertFalse(fixture.requests)
                self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)
                # The deadline may win before Popen. Every handle that actually
                # launched must still be stopped/reaped, without releasing setup.
                self.assertLessEqual(len(processes), 1)
                self.assert_headless_owners_closed(workers, processes)
                self.assertFalse(fixture.requests)
                self.assertFalse(gate.exists())
                self.assertFalse(fixture.release.is_set())

    def test_binary_and_gzip_bodies_use_the_same_guarded_shared_reader(self):
        with OwnedHTTPFixture() as fixture, contextlib.closing(source_transport.SourceTransport()) as owner, \
             mock.patch.object(source_transport,'helper_command',return_value=helper_for(fixture)):
            for path in ('/current','/gzip'):
                metadata = {}
                self.assertEqual(owner.fetch(fixture.origin+path,user_agent='Owned source test',response_metadata=metadata),fixture.payload)
                self.assertEqual(metadata['reusable'],'1')
            self.assertFalse(owner.processes._active)
            self.assertEqual(fixture.user_agents,['Owned source test']*2)

    def test_total_deadline_stops_read_before_the_fifteen_second_socket_timeout(self):
        with OwnedHTTPFixture() as fixture, contextlib.closing(source_transport.SourceTransport(timeout=1)) as owner, \
             mock.patch.object(source_transport,'helper_command',return_value=helper_for(fixture)):
            before = time.monotonic()
            with self.assertRaises(TimeoutError):
                owner.fetch(fixture.origin+'/slow/0')
            self.assertTrue(fixture.started[0].is_set())
            self.assertLess(time.monotonic()-before,2.5)
            self.assertTrue(fixture.disconnected[0].wait(1))
            self.assertFalse(fixture.release.is_set())
            self.assertFalse(owner.processes._active)

    def test_worker_close_disconnects_the_active_source_and_leaves_no_reader_thread(self):
        with OwnedHTTPFixture() as fixture, \
             mock.patch.object(source_transport,'helper_command',return_value=helper_for(fixture)):
            worker = dashboard.BackgroundWorker(concurrency=1,max_pending=1)
            try:
                self.assertTrue(worker.submit(('source','owned'),dashboard.fetch_url,fixture.origin+'/slow/0'))
                self.assertTrue(fixture.started[0].wait(3))
                before = time.monotonic()
                worker.close()
                for thread in worker.threads:
                    thread.join(2)
                self.assertLess(time.monotonic()-before,1)
                self.assertFalse(any(thread.is_alive() for thread in worker.threads))
                self.assertTrue(fixture.disconnected[0].wait(1))
                self.assertFalse(fixture.release.is_set())
                self.assertFalse(worker.pending)
                self.assertFalse(worker._source_transport.processes._active)
                self.assertEqual(worker.poll(),[])
            finally:
                worker.close()

    def test_failed_slow_request_releases_the_slot_for_a_healthy_source(self):
        with OwnedHTTPFixture() as fixture, \
             mock.patch.object(source_transport,'helper_command',return_value=helper_for(fixture)):
            worker = dashboard.BackgroundWorker(concurrency=1,max_pending=1)
            worker._source_transport.timeout = 1
            try:
                self.assertTrue(worker.submit(('source','slow'),dashboard.fetch_url,fixture.origin+'/slow/0'))
                deadline = time.monotonic()+3
                completed = []
                while not completed and time.monotonic()<deadline:
                    completed = worker.poll()
                    time.sleep(.01)
                self.assertEqual(len(completed),1)
                self.assertIn('TimeoutError',completed[0].error)
                self.assertTrue(worker.submit(('source','healthy'),dashboard.fetch_url,fixture.origin+'/current'))
                deadline = time.monotonic()+3
                completed = []
                while not completed and time.monotonic()<deadline:
                    completed = worker.poll()
                    time.sleep(.01)
                self.assertEqual(len(completed),1)
                self.assertEqual(completed[0].value,fixture.payload)
                self.assertEqual(completed[0].error,'')
                self.assertFalse(fixture.release.is_set())
            finally:
                worker.close()
                for thread in worker.threads:
                    thread.join(2)
                self.assertFalse(any(thread.is_alive() for thread in worker.threads))

    def test_production_child_still_rejects_private_addresses_and_file_urls(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner:
            for url in ('http://127.0.0.1/not-requested','http://169.254.169.254/not-requested','file:///not-read'):
                with self.subTest(url=url), self.assertRaises(RuntimeError):
                    owner.fetch(url)
            self.assertFalse(owner.processes._active)


if __name__ == '__main__':
    unittest.main()
