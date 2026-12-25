"""Read-only expert window probes must not edit sources or inflate bandwidth claims."""
import contextlib
import unittest
from unittest import mock
import urllib.error

import dashboard
import source_transport
from item_store import BodyStore,item_body
from benchmarks import expert_feeds
from test_feed_fallback import ATOM, SOURCE


class ExpertWindowTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_count_override_is_finite_known_origin_only_and_preserves_other_query_bytes(self):
        source={**SOURCE,'url':'https://fxtwitter.com/example/feed.xml?safe=1&count=20&lang=en%2DUS&blank=&count=10'}
        original=dict(source)
        candidate=expert_feeds.probe_source(source,100)
        self.assertEqual(source,original)
        self.assertEqual(candidate['url'],'https://fxtwitter.com/example/feed.xml?safe=1&lang=en%2DUS&blank=&count=100')
        self.assertEqual(expert_feeds.probe_source(source),source)
        self.assertIsNot(expert_feeds.probe_source(source),source)
        for count in (True,0,101,'100',1.5):
            with self.subTest(count=count),self.assertRaises(ValueError):
                expert_feeds.probe_source(source,count)
        for url in ('https://other.invalid/example/feed.xml','https://user:secret@fxtwitter.com/example/feed.xml',
                    'https://fxtwitter.com:443/example/feed.xml','https://fxtwitter.com/example/feed.xml#fragment'):
            with self.subTest(url=url),self.assertRaises(ValueError):
                expert_feeds.probe_source({**source,'url':url},100)

    def test_observed_dates_and_decoded_bytes_use_only_successful_payloads(self):
        with mock.patch.object(source_transport.SourceTransport,'fetch',return_value=ATOM):
            _,update,report=expert_feeds.check(dict(SOURCE))
        self.assertEqual(report['status'],'ok',report)
        self.assertEqual(report['fetch_attempts'],1)
        self.assertEqual(report['successful_decoded_bytes'],len(ATOM))
        self.assertEqual(report['dated_items'],1)
        self.assertEqual(report['publication_span_days'],0)
        self.assertEqual(report['oldest_publication'],report['newest_publication'])
        self.assertIn('OWN_ATOM_BODY_END',update.items[0]['body'])

    def test_failed_rss_attempt_does_not_count_error_bytes_and_atom_window_keeps_supplied_dates(self):
        extra=b'<entry><title>Older</title><published>2026-10-12T12:00:00Z</published></entry>'
        payload=ATOM.replace(b'</feed>',extra+b'</feed>')
        failure=urllib.error.HTTPError(SOURCE['url'],404,'private error details',{},None)
        failure.close()  # SourceTransport also raises already-closed HTTP errors.
        with mock.patch.object(source_transport.SourceTransport,'fetch',side_effect=[failure,payload]):
            _,_,report=expert_feeds.check(dict(SOURCE))
        self.assertEqual(report['status'],'ok',report)
        self.assertEqual(report['fetch_attempts'],2)
        self.assertEqual(report['successful_decoded_bytes'],len(payload))
        self.assertEqual(report['dated_items'],2)
        self.assertEqual(report['publication_span_days'],1)
        self.assertEqual(report['oldest_publication'],'2026-10-12T12:00:00+00:00')
        self.assertNotIn('private error',str(report))

    def test_missing_publication_dates_are_unknown_not_fetch_time(self):
        undated=ATOM.replace(b'<published>2026-10-13T12:00:00Z</published>',b'')
        with mock.patch.object(dashboard,'refresh_source',return_value=dashboard.SourceRefresh(dashboard.rss_sources.parse_feed(undated))):
            _,_,report=expert_feeds.check(dict(SOURCE))
        self.assertEqual(report['dated_items'],0)
        self.assertIsNone(report['oldest_publication'])
        self.assertIsNone(report['newest_publication'])
        self.assertIsNone(report['publication_span_days'])

    def test_meter_is_removed_and_owned_transport_closed_on_success_and_failure(self):
        for error in (None,RuntimeError('private fixture failure')):
            owner=source_transport.SourceTransport()
            with self.subTest(error=type(error).__name__), \
                 mock.patch.object(source_transport,'SourceTransport',return_value=owner), \
                 mock.patch.object(dashboard,'refresh_source',
                                   return_value=dashboard.SourceRefresh(dashboard.rss_sources.parse_feed(ATOM)),
                                   side_effect=error):
                expert_feeds.check(dict(SOURCE))
            self.assertNotIn('fetch',owner.__dict__)
            self.assertTrue(owner.processes._closed.is_set())

    def test_wider_snapshot_preserves_existing_flags_and_all_hundred_distinct_bodies(self):
        source=expert_feeds.probe_source(SOURCE,100)
        def payload(count):
            entries=''.join(f'<item><title>Workflow {n:03}</title><link>https://x.com/example/status/{1000+n}</link>'
                            f'<description>&lt;p&gt;OWN_POST_{n:03}_COMPLETE_END&lt;/p&gt;</description></item>'
                            for n in range(count))
            return ('<rss><channel>'+entries+'</channel></rss>').encode()
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            first=dashboard.source_items(source,lambda _:payload(20))
            dashboard.cache_items(connection,source['id'],first,retain_days=30)
            old=dashboard.cached_items(connection,source['id'])
            for flag,item in (('read',old[0]),('saved',old[1]),('hidden',old[2])):
                dashboard.set_item_flag(connection,source['id'],item,flag,True)
            wider=dashboard.source_items(source,lambda _:payload(100))
            dashboard.cache_items(connection,source['id'],wider,retain_days=30)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone()[0],100)
            flags=connection.execute('SELECT SUM(read),SUM(saved),SUM(hidden) FROM items').fetchone()
            self.assertEqual(flags,(1,1,1))
            with contextlib.closing(BodyStore(connection)) as bodies, \
                 contextlib.closing(dashboard.make_queue_store(connection,[source],bodies)) as store:
                rows=store.rows(source_id=source['id'])
                self.assertEqual(len(rows),99)
                self.assertEqual([item_body(item) for item in rows],
                                 [f'<p>OWN_POST_{n:03}_COMPLETE_END</p>' for n in range(100) if n!=2])


if __name__=='__main__':
    unittest.main()
