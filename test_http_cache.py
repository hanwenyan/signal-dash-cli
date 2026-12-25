"""HTTP revalidation regressions; no live services or private user cache."""
import contextlib
from email.message import Message
import io
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

import dashboard
from test_dashboard import TerminalHarness, TODAY_FIXTURE_DAY

URL = 'https://example.com/feed'
MODIFIED = 'Sat, 10 Oct 2026 12:00:00 GMT'
FEED = b'<rss><channel><item><title>VALID_RELEASE</title><link>https://example.com/release</link><description>BODY_ONE</description></item></channel></rss>'


def headers(**values: str) -> Message:
    result = Message()
    for key, value in values.items():
        result[key.replace('_', '-')] = value
    return result


def response(payload: bytes = FEED, *, url: str = URL, **values: str) -> io.BytesIO:
    result = io.BytesIO(payload)
    result.headers = headers(**values)
    result.geturl = lambda: url
    return result


def not_modified(**values: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, 304, 'Not Modified', headers(**values), io.BytesIO())


@contextlib.contextmanager
def requests(*results: object):
    opener = mock.Mock()
    opener.open.side_effect = results
    with mock.patch.object(dashboard, 'validate_public_http_url'), \
         mock.patch.object(dashboard.source_transport, 'current', return_value=None), \
         mock.patch.object(dashboard.urllib.request, 'build_opener', return_value=opener):
        yield opener


class RevalidationTests(unittest.TestCase):
    def source(self) -> dict[str, str]:
        return {'id': 'feed', 'title': 'Feed', 'type': 'rss', 'url': URL}

    def state(self, source: dict[str, str] | None = None) -> dict[str, str]:
        return {'request_key': dashboard.source_request_key(source or self.source()),
                'etag': 'W/"version-one"', 'last_modified': MODIFIED,
                'content_at': str(time.time()), 'cache_available': '1', 'feed_digest': '', 'date_available': '1',
                'finance_articles': ''}

    def test_full_response_returns_parsed_items_and_bounded_validators(self) -> None:
        result = response(ETag='W/"version-one"', Last_Modified=MODIFIED, Vary='Accept-Encoding, User-Agent')
        with requests(result) as opener:
            update = dashboard.refresh_source(self.source())
        self.assertEqual(update.items[0]['title'], 'VALID_RELEASE')
        self.assertEqual(update.request_key, self.state()['request_key'])
        self.assertEqual((update.etag, update.last_modified), ('W/"version-one"', MODIFIED))
        self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))
        self.assertTrue(result.closed)

    def test_304_skips_body_read_and_xml_parse_and_closes_the_error_response(self) -> None:
        result = not_modified(ETag='"version-one"', Content_Length='999999999')
        body = result.fp
        with requests(result) as opener, \
             mock.patch.object(dashboard.ET, 'fromstring', side_effect=AssertionError('304 was parsed')) as parse:
            update = dashboard.refresh_source(self.source(), self.state())
        self.assertIsNone(update.items)
        self.assertEqual(update.etag, '"version-one"')
        self.assertEqual(update.last_modified, MODIFIED)
        parse.assert_not_called()
        self.assertTrue(body.closed)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header('If-none-match'), 'W/"version-one"')
        self.assertEqual(request.get_header('If-modified-since'), MODIFIED)

    def test_index_and_model_304s_skip_their_parsers(self) -> None:
        cases = [({'id':'news', 'title':'News', 'type':'index', 'provider':'meta-ai', 'url':dashboard.feed_sources.index_url('meta-ai')}, 'parse_index'),
                 ({'id':'models', 'title':'Models', 'type':'huggingface', 'author':'Qwen', 'url':dashboard.feed_sources.hub_url('Qwen')}, 'parse_models')]
        for source, parser in cases:
            result = urllib.error.HTTPError(source['url'], 304, 'Not Modified', headers(), io.BytesIO())
            with self.subTest(parser=parser), requests(result), \
                 mock.patch.object(dashboard.feed_sources, parser, side_effect=AssertionError('304 was parsed')) as parse:
                update = dashboard.refresh_source(source, self.state(source))
                self.assertIsNone(update.items)
                parse.assert_not_called()

    def test_304_updates_health_but_not_story_rows_states_or_full_fetch_time(self) -> None:
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            items = [{'title':'Saved', 'published':'2026-10-09T00:00:00Z'}, {'title':'Hidden'}]
            initial = dashboard.SourceRefresh(items, self.state()['request_key'], '"one"', MODIFIED)
            with mock.patch.object(dashboard.time, 'time', return_value=1000):
                dashboard.cache_items(connection, 'feed', items, 30, initial)
                saved, hidden = dashboard.cached_items(connection, 'feed')
                dashboard.set_item_flag(connection, 'feed', saved, 'saved', True)
                dashboard.set_item_flag(connection, 'feed', saved, 'read', True)
                dashboard.set_item_flag(connection, 'feed', hidden, 'hidden', True)
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            old = connection.execute('SELECT newest_at, item_count, content_at FROM source_state').fetchone()
            dashboard.record_source_error(connection, 'feed', 'Transient error')
            with mock.patch.object(dashboard.time, 'time', return_value=1100):
                dashboard.record_source_unchanged(connection, 'feed', dashboard.SourceRefresh(None, initial.request_key, '"two"', MODIFIED))
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)
            self.assertEqual(connection.execute('SELECT newest_at, item_count, content_at FROM source_state').fetchone(), old)
            self.assertEqual(connection.execute('SELECT refreshed_at, checked_at, error, etag FROM source_state').fetchone(), (1100,1100,'','"two"'))
            source = self.source()
            dashboard.load_source_state(connection, source)
            self.assertEqual(source['_cache_available'], '1')
            self.assertEqual(dashboard.source_health_status(source, now=1100), 'OK')

    def test_empty_and_hidden_only_snapshots_are_valid_but_missing_rows_are_not(self) -> None:
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            initial = dashboard.SourceRefresh([], self.state()['request_key'], '"one"')
            dashboard.cache_items(connection, 'feed', [], http_state=initial)
            source = self.source()
            dashboard.load_source_state(connection, source)
            self.assertEqual(source['_cache_available'], '1')
            items = [{'title': 'Hidden'}]
            dashboard.cache_items(connection, 'feed', items, http_state=initial)
            dashboard.set_item_flag(connection, 'feed', dashboard.cached_items(connection, 'feed')[0], 'hidden', True)
            self.assertEqual(dashboard.cached_items(connection, 'feed'), [])
            dashboard.load_source_state(connection, source)
            self.assertEqual(source['_cache_available'], '1')
            with connection:
                connection.execute('DELETE FROM items')
            dashboard.load_source_state(connection, source)
            self.assertEqual(source['_cache_available'], '')
            state = {field: source.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}
            with requests(response()) as opener:
                dashboard.refresh_source(source, state)
            self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))

    def test_parse_failure_does_not_commit_new_validators(self) -> None:
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            initial = dashboard.SourceRefresh([{'title':'CACHED'}], self.state()['request_key'], '"one"')
            dashboard.cache_items(connection, 'feed', initial.items, http_state=initial)
            before = connection.execute('SELECT * FROM source_state').fetchall()
            with requests(response(b'<html>Login challenge</html>', ETag='"broken"')), \
                 self.assertRaisesRegex(ValueError, 'keeping cached content'):
                dashboard.refresh_source(self.source(), self.state())
            self.assertEqual(connection.execute('SELECT * FROM source_state').fetchall(), before)
            self.assertEqual(dashboard.cached_items(connection, 'feed')[0]['title'], 'CACHED')

    def test_error_responses_close_and_do_not_become_304s(self) -> None:
        for status in (403, 429, 500):
            result = urllib.error.HTTPError(URL, status, 'Unavailable', headers(ETag='"bad"'), io.BytesIO())
            body = result.fp
            with self.subTest(status=status), requests(result), self.assertRaises(urllib.error.HTTPError):
                dashboard.refresh_source(self.source(), self.state())
            self.assertTrue(body.closed)

    def test_changed_url_title_parser_or_user_agent_invalidates_the_binding(self) -> None:
        source, state = self.source(), self.state()
        cases = [{**source, 'url':URL+'?different=1'}, {**source, 'title':'Renamed'}, {**source, 'type':'index'}]
        self.assertTrue(all(dashboard.source_request_key(item) != state['request_key'] for item in cases))
        with requests(response()) as opener:
            dashboard.refresh_source(cases[0], state)
        self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))
        for target, value in (('SOURCE_PARSER_VERSION', 'new-parser'), ('http_user_agent', None)):
            patch = mock.patch.object(dashboard, target, value) if value else mock.patch.object(dashboard, target, return_value='new-agent')
            with patch, requests(response()) as opener:
                dashboard.refresh_source(source, state)
            self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))

    def test_manual_refresh_daily_guard_future_and_invalid_timestamps_fetch_full_content(self) -> None:
        now = time.time()
        for force, age in ((True, 0), (False, dashboard.HTTP_FULL_REFRESH_SECONDS), (False, -100), (False, 'bad')):
            state = {**self.state(), 'content_at': str(now-age) if isinstance(age, (int,float)) else age}
            with self.subTest(force=force, age=age), requests(response()) as opener, mock.patch.object(dashboard.time,'time',return_value=now):
                dashboard.refresh_source(self.source(), state, force)
            self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))
            if force or (isinstance(age,(int,float)) and age >= dashboard.HTTP_FULL_REFRESH_SECONDS):
                self.assertEqual(opener.open.call_args.args[0].get_header('Cache-control'),'no-cache')

    def test_unconditional_304_fails_instead_of_returning_an_empty_feed(self) -> None:
        for state, force in (({},False), (self.state(),True)):
            result = not_modified()
            body = result.fp
            with self.subTest(force=force), requests(result), self.assertRaisesRegex(ValueError, 'usable cached snapshot'):
                dashboard.refresh_source(self.source(), state, force)
            self.assertTrue(body.closed)

    def test_mismatched_or_malformed_304_retries_once_without_conditions(self) -> None:
        for values in ({'ETag':'"different-body"'}, {'ETag':'*'}, {'Last_Modified':'Sun, 11 Oct 2026 12:00:00 GMT'}):
            state=self.state()
            if 'Last_Modified' in values:
                state['etag']=''
            with self.subTest(values=values), requests(not_modified(**values),response(ETag='"fresh"')) as opener:
                update=dashboard.refresh_source(self.source(),state)
            self.assertEqual(update.items[0]['title'],'VALID_RELEASE')
            self.assertEqual(update.etag,'"fresh"')
            self.assertEqual(opener.open.call_count,2)
            self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))
            self.assertIsNone(opener.open.call_args.args[0].get_header('If-modified-since'))
            self.assertEqual(opener.open.call_args.args[0].get_header('Cache-control'),'no-cache')

    def test_repeated_bad_304_is_a_failure_not_an_infinite_retry(self) -> None:
        with requests(not_modified(ETag='"different"'),not_modified()) as opener, \
             self.assertRaisesRegex(ValueError,'unconditional retry'):
            dashboard.refresh_source(self.source(),self.state())
        self.assertEqual(opener.open.call_count,2)

    def test_server_without_validators_keeps_using_full_responses(self) -> None:
        with requests(response(), response()) as opener:
            first = dashboard.refresh_source(self.source())
            second = dashboard.refresh_source(self.source(), {**self.state(), 'etag':first.etag, 'last_modified':first.last_modified})
        self.assertEqual(first.items, second.items)
        self.assertTrue(all(call.args[0].get_header('If-none-match') is None for call in opener.open.call_args_list))

    def test_no_store_unknown_vary_and_redirected_representations_do_not_reuse_validators(self) -> None:
        cases = ({'Cache_Control':'no-store'}, {'Vary':'*'}, {'Vary':'Cookie'}, {'url':'https://other.example/feed'})
        for values in cases:
            with self.subTest(values=values), requests(response(ETag='"one"', Last_Modified=MODIFIED, **values)):
                update = dashboard.refresh_source(self.source())
            self.assertEqual((update.request_key,update.etag,update.last_modified), ('','',''))
        with requests(not_modified(Cache_Control='no-store')):
            update = dashboard.refresh_source(self.source(),self.state())
        self.assertIsNone(update.items)
        self.assertEqual((update.request_key,update.etag,update.last_modified), ('','',''))

    def test_malformed_wildcard_and_injection_headers_are_not_sent(self) -> None:
        for tag in ('*', 'unquoted', '"bad""tag"', 'W/"unterminated', '"injected\r\nX-Evil: true"', '"'+'x'*1025+'"'):
            with self.subTest(tag=tag), requests(response()) as opener:
                dashboard.refresh_source(self.source(),{**self.state(),'etag':tag,'last_modified':'not a date'})
            request = opener.open.call_args.args[0]
            self.assertIsNone(request.get_header('If-none-match'))
            self.assertIsNone(request.get_header('If-modified-since'))

    def test_redirect_strips_both_preconditions_but_keeps_public_address_checks(self) -> None:
        request = urllib.request.Request(URL,headers={'If-None-Match':'"one"','If-Modified-Since':MODIFIED,'Accept-Encoding':'gzip'})
        handler = dashboard.PublicRedirectHandler()
        with mock.patch.object(dashboard,'validate_public_http_url') as validate:
            redirected = handler.redirect_request(request,None,302,'Moved',{},'https://other.example/new')
        validate.assert_called_once_with('https://other.example/new')
        self.assertIsNone(redirected.get_header('If-none-match'))
        self.assertIsNone(redirected.get_header('If-modified-since'))
        self.assertEqual(redirected.get_header('Accept-encoding'),'gzip')
        with self.assertRaisesRegex(ValueError,'non-public'):
            handler.redirect_request(request,None,302,'Moved',{},'http://127.0.0.1/private')

    def test_legacy_migration_and_manual_cache_replacement_cannot_keep_stale_validators(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'cache.sqlite3'
            with contextlib.closing(sqlite3.connect(path)) as connection, connection:
                connection.execute("CREATE TABLE source_state (source_id TEXT PRIMARY KEY, refreshed_at REAL, error TEXT NOT NULL DEFAULT '')")
                connection.execute("INSERT INTO source_state VALUES ('feed',1000,'OLD_ERROR')")
            for _ in range(2):
                with contextlib.closing(dashboard.open_cache(path)) as connection:
                    source=self.source()
                    dashboard.load_source_state(connection,source)
                    self.assertEqual((source['_refreshed_at'],source['_error']),('1000.0','OLD_ERROR'))
                    self.assertEqual((source['_request_key'],source['_etag'],source['_last_modified'],source['_content_at']),('','','',''))
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            update=dashboard.SourceRefresh([{'title':'OLD'}],self.state()['request_key'],'"one"',MODIFIED)
            dashboard.cache_items(connection,'feed',update.items,http_state=update)
            dashboard.cache_items(connection,'feed',[{'title':'MANUAL'}])
            self.assertEqual(connection.execute('SELECT request_key,etag,last_modified FROM source_state').fetchone(),('','',''))

    def test_schedule_passes_only_http_state_not_source_items_and_manual_force(self) -> None:
        state=self.state()
        source={**self.source(),'_items':[{'title':'not copied'}],**{'_'+key:value for key,value in state.items()}}
        worker=mock.Mock()
        worker.submit.return_value=True
        schedule=dashboard.RefreshSchedule([source],now=0)
        schedule.submit_due(worker,now=0)
        call=worker.submit.call_args.args
        self.assertIs(call[1],dashboard.refresh_prepared_source)
        self.assertNotIn('_items',call[2])
        self.assertEqual(call[3],state)
        self.assertFalse(call[4])
        schedule.request(worker,'feed',force=True)
        self.assertTrue(worker.submit.call_args.args[4])

    def test_non_http_sources_never_receive_http_preconditions(self) -> None:
        for source in ({'id':'gmail','title':'Mail','type':'gmail'}, {'id':'local','title':'Video','type':'local'}):
            with self.subTest(kind=source['type']), mock.patch.object(dashboard,'source_items',return_value=[{'title':'Result'}]) as load:
                update=dashboard.refresh_source(source,self.state())
            load.assert_called_once_with(source)
            attempt = dashboard.source_request_key(source) if source['type']=='gmail' else ''
            self.assertEqual(update,dashboard.SourceRefresh([{'title':'Result'}],attempt_key=attempt))

    def test_recording_304_without_committed_state_fails_without_inserting_a_snapshot(self) -> None:
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            with self.assertRaisesRegex(ValueError,'no committed'):
                dashboard.record_source_unchanged(connection,'feed',dashboard.SourceRefresh(None,'key','"one"'))
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM source_state').fetchone()[0],0)

    def test_real_curses_reuses_persisted_validator_preserves_selection_and_manual_refresh_is_full(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config,cache=Path(directory)/'dashboard.toml',Path(directory)/'cache.sqlite3'
            config.write_text('[[sources]]\nid="feed"\ntitle="Feed"\ntype="rss"\nurl="https://example.com/feed"\n')
            source=self.source()
            with contextlib.closing(dashboard.open_cache(cache)) as connection, \
                    mock.patch.object(dashboard.time,'time',return_value=time.time()-dashboard.DEFAULT_REFRESH_SECONDS-5):
                items = [{'title': 'FIRST_POST', 'body': 'BODY_FIRST', 'published': TODAY_FIXTURE_DAY},
                         {'title': 'SECOND_POST', 'body': 'BODY_SECOND', 'published': TODAY_FIXTURE_DAY}]
                initial=dashboard.SourceRefresh(items,dashboard.source_request_key(source),'"one"',MODIFIED)
                dashboard.cache_items(connection,'feed',initial.items,30,initial)
            full=b'<rss><channel><item><title>MANUAL_NEW_POST</title></item></channel></rss>'
            bootstrap=('import dashboard, io, json, urllib.error\n'
                       'calls=[]\n'
                       'class Opener:\n'
                       '    def open(self,request,timeout):\n'
                       '        conditional=request.get_header("If-none-match")\n'
                       '        calls.append(bool(conditional))\n'
                       '        if conditional:\n'
                       '            raise urllib.error.HTTPError(request.full_url,304,"Not Modified",{},io.BytesIO())\n'
                       f'        result=io.BytesIO({full!r})\n'
                       '        result.headers={"ETag": "\\\"two\\\""}\n'
                       '        result.geturl=lambda: request.full_url\n'
                       '        return result\n'
                       'dashboard.validate_public_http_url=lambda url: None\n'
                       'dashboard.source_transport.current=lambda:None  # parent-local HTTP fixture\n'
                       'dashboard.urllib.request.build_opener=lambda *args: Opener()\n'
                       'dashboard.main()\nprint("CONDITIONAL_REQUESTS="+json.dumps(calls))\n')
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'cached items retained')
                terminal.select_source('feed')
                terminal.write(b'\t\x1b[B')
                terminal.read_until(b'BODY_SECOND')
                terminal.write(b'sr')
                terminal.read_until(b'MANUAL_NEW_POST')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(),0)
                terminal.read_until(b'CONDITIONAL_REQUESTS=')
                self.assertIn(b'CONDITIONAL_REQUESTS=[true, false]',terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                saved=connection.execute('SELECT data FROM items WHERE saved=1').fetchall()
                self.assertEqual(len(saved),1)
                self.assertIn('SECOND_POST',saved[0][0])
                self.assertEqual(connection.execute('SELECT error FROM source_state').fetchone()[0],'')


if __name__ == '__main__':
    unittest.main()
