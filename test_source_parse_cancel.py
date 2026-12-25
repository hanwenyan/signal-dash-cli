"""Owned source parsing cancels without sleeps, partial cache rows or new keys."""
import contextlib
import gc
import threading
import unittest
from unittest import mock
import weakref

import dashboard
import source_transport


BODY = '<p>OWN_START</p>' + '<p>Complete useful context.</p>'*6000 + '<img src="last.png"><p>OWN_END</p>'
SOURCE = {'id': 'fixture', 'title': 'Fixture', 'type': 'rss', 'url': 'https://fixture.invalid/feed'}


class SourceParseCancellationTests(unittest.TestCase):
    def setUp(self):
        dashboard.clear_content_caches()

    def tearDown(self):
        dashboard.clear_content_caches()

    def test_already_closed_worker_cannot_parse_or_admit_large_metadata(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner:
            owner.close()
            with owner.activate(), self.assertRaises(source_transport.SourceCancelled):
                dashboard.html_images(BODY)
        self.assertEqual(dashboard.html_details.cache_stats()['entries'], 0)

    def test_already_closed_worker_preserves_existing_cache_entries_without_admitting_new_metadata(self):
        existing='<p>Complete existing context</p><img src="owned-existing.png">'
        self.assertEqual(dashboard.html_images(existing),('owned-existing.png',))
        before=dashboard.html_details.cache_stats()
        with contextlib.closing(source_transport.SourceTransport()) as owner:
            owner.close()
            with owner.activate(),self.assertRaises(source_transport.SourceCancelled):
                dashboard.html_images(BODY)
        after=dashboard.html_details.cache_stats()
        self.assertEqual(after['entries'],before['entries'])
        self.assertEqual(after['estimated_bytes'],before['estimated_bytes'])
        with mock.patch.object(dashboard.MediaExtractor,'feed',side_effect=AssertionError('existing entry reparsed')):
            self.assertEqual(dashboard.html_images(existing),('owned-existing.png',))

    def test_close_during_parsing_stops_before_the_rest_of_the_tags_or_cache_admission(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner:
            original = dashboard.MediaExtractor.handle_starttag
            tags = []
            def start(parser, tag, attrs):
                tags.append(tag)
                if len(tags) == 10:
                    owner.close()
                return original(parser, tag, attrs)
            with owner.activate(), mock.patch.object(dashboard.MediaExtractor, 'handle_starttag', start), \
                 self.assertRaises(source_transport.SourceCancelled):
                dashboard.html_images(BODY)
        self.assertLessEqual(len(tags), 64)
        self.assertEqual(dashboard.html_details.cache_stats()['entries'], 0)

    def test_synchronous_metadata_never_uses_clocks_pauses_or_a_worker_cancellation_check(self):
        self.assertIsNone(source_transport.current())
        with mock.patch.object(dashboard.time, 'monotonic', side_effect=AssertionError('UI clock')), \
             mock.patch.object(dashboard.time, 'sleep', side_effect=AssertionError('UI pause')):
            self.assertEqual(dashboard.html_images(BODY), ('last.png',))

    def test_large_tags_are_fed_once_not_repeatedly_buffered_by_fixed_size_chunks(self):
        body = '<img src="data:image/png;base64,' + 'A'*262144 + '"><p>OWN_END</p>'
        sizes, checks = [], []
        original = dashboard.MediaExtractor.feed
        def feed(parser, value):
            sizes.append(len(value))
            return original(parser, value)
        with mock.patch.object(dashboard.MediaExtractor, 'feed', feed):
            result = dashboard.extract_html_details(body, media_only=True, check=lambda: checks.append(True))
        self.assertEqual(sizes, [len(body)])
        self.assertTrue(result[1][0].endswith('A'*262144))
        self.assertGreaterEqual(len(checks), 2)

    def test_comment_declaration_and_processing_instruction_streams_have_cancellation_points(self):
        for unit in ('<!-- complete comment -->', '<!DOCTYPE html>', '<?fixture?>', '<![CDATA[context]]>'):
            dashboard.clear_content_caches()
            with self.subTest(unit=unit), contextlib.closing(source_transport.SourceTransport()) as owner:
                calls = []
                original = owner.check
                def check():
                    calls.append(True)
                    if len(calls) == 2:
                        owner.close()
                    return original()
                with owner.activate(), mock.patch.object(owner, 'check', check), \
                     self.assertRaises(source_transport.SourceCancelled):
                    dashboard.html_images(unit*5000)
                self.assertEqual(len(calls), 2)
                self.assertEqual(dashboard.html_details.cache_stats()['entries'], 0)

    def test_complete_cached_metadata_does_not_retain_a_worker_owner_or_add_context_to_keys(self):
        owner = source_transport.SourceTransport()
        reference = weakref.ref(owner)
        with owner.activate():
            self.assertEqual(dashboard.html_images(BODY), ('last.png',))
        owner.close()
        del owner
        gc.collect()
        self.assertIsNone(reference())
        with contextlib.closing(source_transport.SourceTransport()) as second, second.activate(), \
             mock.patch.object(dashboard.MediaExtractor, 'feed', side_effect=AssertionError('context changed cache key')):
            self.assertEqual(dashboard.html_images(BODY), ('last.png',))
        self.assertEqual(dashboard.html_details.cache_stats()['entries'], 1)

    def test_real_worker_close_interrupts_metadata_and_preserves_the_last_good_archive(self):
        # A deterministic unit gate, not a measured input-latency experiment.
        entered, release = threading.Event(), threading.Event()
        tags, failures = [], []
        worker = dashboard.BackgroundWorker()
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, 'fixture', [{'title': 'Previous', 'body': 'OLD_COMPLETE_BODY'}])
            with connection:
                connection.execute('UPDATE items SET read=1,saved=1,hidden=1')
            before = connection.execute('SELECT * FROM items').fetchall()
            original = dashboard.MediaExtractor.handle_starttag
            def start(parser, tag, attrs):
                tags.append(tag)
                if len(tags) == 10:
                    entered.set()
                    if not release.wait(2):
                        raise AssertionError('unit gate not released')
                return original(parser, tag, attrs)
            def prepare():
                try:
                    return dashboard.refresh_prepared_source(SOURCE)
                except source_transport.SourceCancelled:
                    failures.append('cancelled')
                    raise
            try:
                with mock.patch.object(dashboard, 'refresh_source', return_value=dashboard.SourceRefresh(
                        [{'title': 'Large', 'body': BODY, 'url': 'https://fixture.invalid/article'}])), \
                     mock.patch.object(dashboard.MediaExtractor, 'handle_starttag', start):
                    self.assertTrue(worker.submit(('refresh', 'fixture'), prepare))
                    self.assertTrue(entered.wait(2))
                    worker.close()
                    release.set()
                    for thread in worker.threads:
                        thread.join(2)
                        self.assertFalse(thread.is_alive())
                self.assertEqual(failures, ['cancelled'])
                self.assertLessEqual(len(tags), 64)
                self.assertEqual(worker.poll(), [])
                self.assertFalse(worker.pending)
                self.assertEqual(dashboard.html_details.cache_stats()['entries'], 1)  # Only the old body.
                self.assertEqual(connection.execute('SELECT * FROM items').fetchall(), before)
            finally:
                release.set()
                worker.close()
                for thread in worker.threads:
                    thread.join(2)

    def test_transport_check_reports_cancelled_without_spawning_or_mutating_http_metadata(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner, \
             mock.patch.object(owner.processes, 'run', side_effect=AssertionError('new HTTP work')):
            self.assertIsNone(owner.check())
            owner.close()
            with self.assertRaises(source_transport.SourceCancelled):
                owner.check()

    def test_cpu_probe_rejects_unbounded_scenarios_before_creating_a_fixture(self):
        from benchmarks.source_parse_cpu import probe
        for size, strategy in ((0, 'current'), (1048577, 'current'), (True, 'current'), (524288, 'unknown')):
            with self.subTest(size=size, strategy=strategy), \
                 mock.patch.object(dashboard.tempfile, 'TemporaryDirectory', side_effect=AssertionError('fixture created')):
                with self.assertRaises(ValueError):
                    probe(size, strategy)


if __name__ == '__main__':
    unittest.main()
