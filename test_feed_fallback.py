"""Bounded same-origin FxEmbed format recovery; generated feeds only."""
import contextlib
import io
from pathlib import Path
import sys
import time
import unittest
from unittest import mock
import urllib.error

import dashboard
import feed_fallback
import source_transport
from benchmarks import expert_feeds
from test_http_cache import requests, response, headers


SOURCE = {'id':'expert','title':'Expert','type':'rss',
          'url':'https://fxtwitter.com/example/feed.xml?count=20'}
ATOM = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<title>Own workflow</title><link href="https://x.com/example/status/123456"/>
<published>2026-10-13T12:00:00Z</published><content type="html">&lt;p&gt;OWN_ATOM_BODY_END&lt;/p&gt;</content>
</entry></feed>'''


class ExpertProbeTransportTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_probe_owns_bounded_transport_and_restores_the_callers_context(self):
        owner = source_transport.SourceTransport()
        with contextlib.closing(source_transport.SourceTransport()) as outer, outer.activate():
            def refresh(source):
                self.assertIs(source_transport.current(), owner)
                self.assertEqual(owner.timeout, 20)
                return dashboard.SourceRefresh(dashboard.source_items(source, lambda _: ATOM))

            with mock.patch.object(source_transport, 'SourceTransport', return_value=owner), \
                 mock.patch.object(dashboard, 'refresh_source', side_effect=refresh):
                source, update, report = expert_feeds.check(dict(SOURCE))
            self.assertIs(source_transport.current(), outer)
        self.assertEqual(report['status'], 'ok', report)
        self.assertEqual(report['items'], 1)
        self.assertEqual(update.items[0]['url'], 'https://x.com/example/status/123456')
        self.assertTrue(owner.processes._closed.is_set())
        self.assertFalse(owner.processes._active)
        self.assertIsNone(source_transport.current())

    def test_stalled_owned_helper_times_out_and_is_reaped_before_probe_returns(self):
        owner = source_transport.SourceTransport(timeout=.12)
        spawned = []
        popen = source_transport.subprocess.Popen

        def spawn(*args, **kwargs):
            process = popen(*args, **kwargs)
            spawned.append(process)
            return process

        def refresh(source):
            source_transport.current().fetch(source['url'])
            self.fail('stalled helper returned a complete feed')

        started = time.monotonic()
        with mock.patch.object(source_transport, 'SourceTransport', return_value=owner), \
             mock.patch.object(source_transport, 'helper_command', return_value=[sys.executable, '-c', 'import time; time.sleep(5)']), \
             mock.patch.object(source_transport.subprocess, 'Popen', side_effect=spawn), \
             mock.patch.object(dashboard, 'refresh_source', side_effect=refresh):
            _, update, report = expert_feeds.check(dict(SOURCE))
        self.assertEqual((report['status'], report['error_type']), ('failed', 'TimeoutError'))
        self.assertIsNone(update)
        self.assertLess(time.monotonic()-started, 2)
        self.assertEqual(len(spawned), 1)
        self.assertIsNotNone(spawned[0].poll())
        self.assertTrue(owner.processes._closed.is_set())
        self.assertFalse(owner.processes._active)
        self.assertIsNone(source_transport.current())

    def test_provider_failure_and_interrupt_close_owner_without_publishing_error_text(self):
        for error in (RuntimeError('PRIVATE_ERROR_SENTINEL'), KeyboardInterrupt()):
            owner = source_transport.SourceTransport()
            with self.subTest(error=type(error).__name__), \
                 mock.patch.object(source_transport, 'SourceTransport', return_value=owner), \
                 mock.patch.object(dashboard, 'refresh_source', side_effect=error):
                if isinstance(error, KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        expert_feeds.check(dict(SOURCE))
                else:
                    _, update, report = expert_feeds.check(dict(SOURCE))
                    self.assertIsNone(update)
                    self.assertEqual(report['error_type'], 'RuntimeError')
                    self.assertNotIn('PRIVATE_ERROR_SENTINEL', str(report))
            self.assertTrue(owner.processes._closed.is_set())
            self.assertFalse(owner.processes._active)
            self.assertIsNone(source_transport.current())


class FeedFallbackTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_only_documented_same_origin_rss_paths_are_rewritten_and_query_bytes_survive(self):
        for host in ('fxtwitter.com','fixupx.com'):
            for path in ('feed','media'):
                url=f'https://{host}/user_123/{path}.xml?count=20&safe=1&lang=en%2DUS'
                self.assertEqual(feed_fallback.atom_url(url),url.replace(f'/{path}.xml',f'/{path}.atom.xml'))
        for url in ('http://fxtwitter.com/example/feed.xml','https://other.invalid/example/feed.xml',
                    'https://fxtwitter.com.evil.invalid/example/feed.xml','https://user:secret@fxtwitter.com/example/feed.xml',
                    'https://fxtwitter.com:443/example/feed.xml','https://fxtwitter.com/example/feed.xml#private',
                    'https://fxtwitter.com/example/feed.atom.xml','https://fxtwitter.com/example/status/123',
                    'https://fxtwitter.com/too_long_handle_name/feed.xml','https://fxtwitter.com/a/b/feed.xml'):
            with self.subTest(url=url):
                self.assertEqual(feed_fallback.atom_url(url),'')

    def test_404_recovers_full_atom_content_without_cross_format_validators_or_error_body_leak(self):
        error_body=io.BytesIO(b'fixture failure')
        state={'request_key':dashboard.source_request_key(SOURCE),'cache_available':'1','content_at':str(dashboard.time.time()),
               'etag':'"rss-tag"','last_modified':'Tue, 13 Oct 2026 12:00:00 GMT'}
        failure=urllib.error.HTTPError(SOURCE['url'],404,'fixture',{},error_body)
        with requests() as opener:
            opener.open.side_effect=[failure,response(ATOM,url=feed_fallback.atom_url(SOURCE['url']),ETag='"atom-tag"')]
            update=dashboard.refresh_source(SOURCE,state)
        self.assertTrue(error_body.closed)
        self.assertEqual(opener.open.call_count,2)
        primary,alternate=[call.args[0] for call in opener.open.call_args_list]
        self.assertEqual(primary.get_header('If-none-match'),'"rss-tag"')
        self.assertEqual(alternate.full_url,feed_fallback.atom_url(SOURCE['url']))
        self.assertIsNone(alternate.get_header('If-none-match'))
        self.assertIsNone(alternate.get_header('If-modified-since'))
        self.assertEqual((update.request_key,update.etag,update.last_modified),('','',''))
        self.assertTrue(update.feed_digest)
        self.assertEqual((update.items[0]['title'],update.items[0]['url']),('Own workflow','https://x.com/example/status/123456'))
        self.assertIn('OWN_ATOM_BODY_END',dashboard.html_to_text(update.items[0]['body']))

    def test_force_refresh_carries_only_cache_control_to_the_alternate(self):
        with requests() as opener:
            opener.open.side_effect=[urllib.error.HTTPError(SOURCE['url'],404,'fixture',{},None),response(ATOM)]
            dashboard.refresh_source(SOURCE,force=True)
        self.assertEqual(opener.open.call_args_list[1].args[0].get_header('Cache-control'),'no-cache')

    def test_healthy_primary_and_matching_304_each_need_only_one_fetch(self):
        with requests(response(ATOM,url=SOURCE['url'],ETag='"primary"')) as opener:
            update=dashboard.refresh_source(SOURCE)
            self.assertEqual(opener.open.call_count,1)
        self.assertEqual(update.etag,'"primary"')
        state={'request_key':update.request_key,'cache_available':'1',
               'content_at':str(dashboard.time.time()),'etag':update.etag}
        unchanged=urllib.error.HTTPError(SOURCE['url'],304,'fixture',headers(ETag='"primary"'),io.BytesIO())
        with requests(unchanged) as opener:
            update=dashboard.refresh_source(SOURCE,state)
            self.assertEqual(opener.open.call_count,1)
        self.assertIsNone(update.items)
        self.assertEqual(update.etag,'"primary"')

    def test_invalid_primary_200_is_not_retried_as_another_format(self):
        with requests(response(b'<html>not a feed</html>',url=SOURCE['url'])) as opener:
            with self.assertRaises(ValueError):
                dashboard.refresh_source(SOURCE)
            self.assertEqual(opener.open.call_count,1)

    def test_identical_recovered_snapshot_skips_item_reimport(self):
        failure=lambda: urllib.error.HTTPError(SOURCE['url'],404,'fixture',{},None)
        with requests(failure(),response(ATOM)):
            first=dashboard.refresh_source(SOURCE)
        state={'cache_available':'1','date_available':'1','feed_digest':first.feed_digest}
        with requests(failure(),response(ATOM)) as opener:
            second=dashboard.refresh_source(SOURCE,state)
        self.assertEqual(opener.open.call_count,2)
        self.assertIsNone(second.items)
        self.assertEqual(second.feed_digest,first.feed_digest)
        self.assertEqual((second.request_key,second.etag,second.last_modified),('','',''))

    def test_primary_recovery_reacquires_only_primary_validators(self):
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            source=dict(SOURCE)
            with requests(urllib.error.HTTPError(SOURCE['url'],404,'fixture',{},None),
                          response(ATOM,ETag='"alternate"')):
                alternate=dashboard.refresh_source(source)
            dashboard.commit_source_refresh(connection,source,alternate)
            dashboard.load_source_state(connection,source)
            state={field:source.get('_'+field,'') for field in dashboard.HTTP_STATE_FIELDS}
            with requests(response(ATOM,url=SOURCE['url'],ETag='"primary"')) as opener:
                primary=dashboard.refresh_source(source,state)
            self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))
            self.assertEqual(primary.etag,'"primary"')
            self.assertEqual(primary.request_key,dashboard.source_request_key(source))
            dashboard.commit_source_refresh(connection,source,primary)
            self.assertEqual(connection.execute('SELECT etag FROM source_state').fetchone()[0],'"primary"')

    def test_opt_in_feed_probe_uses_the_production_fallback(self):
        with requests(urllib.error.HTTPError(SOURCE['url'],404,'fixture',{},None),response(ATOM)) as opener:
            source,update,report=expert_feeds.check(dict(SOURCE))
        self.assertEqual(opener.open.call_count,2)
        self.assertEqual((report['status'],report['items'],report['nonempty_bodies']),('ok',1,1))
        self.assertEqual(update.items[0]['url'],'https://x.com/example/status/123456')
        self.assertNotIn('OWN_ATOM_BODY_END',str(report))

    def test_opt_in_feed_probe_reports_failed_recovery_without_more_attempts(self):
        with requests(urllib.error.HTTPError(SOURCE['url'],404,'fixture',{},None),
                      urllib.error.HTTPError('alternate',404,'fixture',{},None)) as opener:
            source,update,report=expert_feeds.check(dict(SOURCE))
        self.assertEqual(opener.open.call_count,2)
        self.assertIsNone(update)
        self.assertEqual((report['status'],report['http_status']),('failed',404))

    def test_other_errors_and_other_sources_do_not_retry_or_change_authority(self):
        for failure in (401,403,429,500,TimeoutError('controlled timeout')):
            for source in (SOURCE,{**SOURCE,'url':'https://fixture.invalid/feed.xml'}):
                error=urllib.error.HTTPError(source['url'],failure,'fixture',{},None) if type(failure) is int else failure
                with self.subTest(failure=failure,url=source['url']), requests() as opener:
                    opener.open.side_effect=error
                    with self.assertRaises(type(error)):
                        dashboard.refresh_source(source)
                    self.assertEqual(opener.open.call_count,1)
        with requests() as opener:
            opener.open.side_effect=urllib.error.HTTPError('https://fixture.invalid/feed.xml',404,'fixture',{},None)
            with self.assertRaises(urllib.error.HTTPError):
                dashboard.refresh_source({**SOURCE,'url':'https://fixture.invalid/feed.xml'})
            self.assertEqual(opener.open.call_count,1)

    def test_bad_alternate_never_certifies_primary_304_or_causes_a_third_request(self):
        for value in (response(b'<html>not a feed</html>'),
                      urllib.error.HTTPError('fixture',404,'fixture',{},None),
                      urllib.error.HTTPError('fixture',304,'fixture',{},None)):
            with self.subTest(value=type(value)), requests() as opener:
                opener.open.side_effect=[urllib.error.HTTPError(SOURCE['url'],404,'fixture',{},None),value]
                with self.assertRaises((ValueError,urllib.error.HTTPError)):
                    dashboard.refresh_source(SOURCE)
                self.assertEqual(opener.open.call_count,2)

    def test_mismatched_primary_304_recovery_already_uses_the_two_request_budget(self):
        state={'request_key':dashboard.source_request_key(SOURCE),'cache_available':'1',
               'content_at':str(dashboard.time.time()),'etag':'"cached"'}
        with requests() as opener:
            opener.open.side_effect=[urllib.error.HTTPError(SOURCE['url'],304,'fixture',headers(ETag='"different"'),io.BytesIO()),
                                     urllib.error.HTTPError(SOURCE['url'],404,'fixture',{},None)]
            with self.assertRaises(urllib.error.HTTPError):
                dashboard.refresh_source(SOURCE,state)
            self.assertEqual(opener.open.call_count,2)
            self.assertTrue(all(call.args[0].full_url==SOURCE['url'] for call in opener.open.call_args_list))

    def test_unexpected_not_modified_from_an_unconditional_alternate_cannot_reuse_primary_cache(self):
        state={'request_key':dashboard.source_request_key(SOURCE),'cache_available':'1',
               'content_at':str(dashboard.time.time()),'etag':'"cached"'}
        # This mock bypasses fetch_url's error-response cleanup contract.
        with contextlib.closing(urllib.error.HTTPError(SOURCE['url'],404,'fixture',{},None)) as failure, \
             mock.patch.object(dashboard,'fetch_url',side_effect=[failure,dashboard.SourceNotModified]):
            with self.assertRaisesRegex(ValueError,'Atom fallback'):
                dashboard.refresh_source(SOURCE,state)

    def test_request_key_migration_is_limited_to_eligible_fxembed_feeds(self):
        ordinary={**SOURCE,'url':'https://fixture.invalid/feed.xml'}
        before=[dashboard.source_request_key(source) for source in (SOURCE,ordinary)]
        with mock.patch.object(feed_fallback,'VERSION','changed'):
            after=[dashboard.source_request_key(source) for source in (SOURCE,ordinary)]
        self.assertNotEqual(before[0],after[0])
        self.assertEqual(before[1],after[1])

    def test_recovery_keeps_existing_identity_flags_and_failed_recovery_keeps_last_good_content(self):
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            items=dashboard.source_items(SOURCE,lambda _:ATOM)
            dashboard.cache_items(connection,SOURCE['id'],items)
            old=dashboard.cached_items(connection,SOURCE['id'])[0]
            dashboard.set_item_flag(connection,SOURCE['id'],old,'saved',True)
            dashboard.set_item_flag(connection,SOURCE['id'],old,'read',True)
            with requests() as opener:
                opener.open.side_effect=[urllib.error.HTTPError(SOURCE['url'],404,'fixture',{},None),response(ATOM)]
                update=dashboard.refresh_source(SOURCE)
            dashboard.commit_source_refresh(connection,dict(SOURCE),update)
            current=dashboard.cached_items(connection,SOURCE['id'])[0]
            self.assertEqual((current['_item_id'],current['_saved'],current['_read']),
                             (old['_item_id'],'1','1'))
            before=connection.execute('SELECT * FROM items').fetchall()
            with connection:
                connection.execute('UPDATE source_state SET checked_at=0')
            with requests() as opener:
                opener.open.side_effect=[urllib.error.HTTPError(SOURCE['url'],404,'fixture',{},None),
                                         urllib.error.HTTPError('alternate',404,'fixture',{},None)]
                report=dashboard.refresh_once(connection,[dict(SOURCE)],timeout_seconds=2)
            self.assertEqual(report['failed'],1)
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)


if __name__=='__main__':
    unittest.main()
