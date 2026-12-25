"""Whole-feed atomicity with bounded XML trees and cancellable worker CPU work."""
from contextlib import closing
import gc
import threading
import unittest
from unittest import mock
import weakref
import xml.etree.ElementTree as ET

import dashboard
import rss_sources
import source_transport
from test_atom_content import feed, body
from test_rss_sources import rss


URL = 'https://fixture.invalid/feed'
SOURCE = {'id': 'fixture', 'title': 'Fixture', 'type': 'rss', 'url': URL}


class StreamingFeedTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_closed_source_owner_is_checked_before_any_xml_allocation(self):
        with closing(source_transport.SourceTransport()) as owner:
            owner.close()
            with owner.activate(), \
                    mock.patch.object(rss_sources.ET, 'fromstring', side_effect=AssertionError('XML allocated')), \
                    mock.patch.object(rss_sources.ET, 'XMLPullParser', side_effect=AssertionError('XML allocated')), \
                    self.assertRaises(source_transport.SourceCancelled):
                dashboard.load_feed(URL, lambda _: rss(100))

    def test_chunks_are_bounded_and_cancellation_cannot_return_a_prefix(self):
        payload = rss(200)
        sizes, checks = [], []
        original = rss_sources.ET.XMLPullParser.feed
        def accept(parser, data):
            sizes.append(len(data))
            return original(parser, data)
        def check():
            checks.append(True)
            if len(sizes) == 2:
                raise source_transport.SourceCancelled('owned test cancellation')
        with mock.patch.object(rss_sources.ET.XMLPullParser, 'feed', accept), \
                self.assertRaises(source_transport.SourceCancelled):
            rss_sources.parse_feed(payload, check=check)
        self.assertEqual(len(sizes), 2)
        self.assertTrue(all(size <= 16384 for size in sizes))
        self.assertLess(sum(sizes), len(payload))

    def test_unsafe_expat_is_rejected_before_xml_allocation(self):
        for version in ((2, 3, 0), (2, 4, 1), (2, 5, 0)):
            with self.subTest(version=version), \
                    mock.patch.object(rss_sources.pyexpat, 'version_info', version), \
                    mock.patch.object(rss_sources.ET, 'XMLPullParser', side_effect=AssertionError('unsafe XML parser')), \
                    self.assertRaisesRegex(ValueError, 'Expat 2.6.0.*update Python.*keeping cached'):
                rss_sources.parse_feed(rss(1))

    def test_safe_expat_boundary_keeps_complete_feed_support(self):
        for version in ((2, 6, 0), (2, 8, 3)):
            with self.subTest(version=version), mock.patch.object(rss_sources.pyexpat, 'version_info', version):
                self.assertEqual(len(rss_sources.parse_feed(rss(120))), 120)

    def test_unsafe_runtime_failure_preserves_the_last_good_archive_and_http_state(self):
        with closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, SOURCE['id'], [{'title': 'OLD', 'body': 'OWN_OLD_END'}])
            with connection:
                connection.execute('UPDATE items SET read=1,saved=1,hidden=1')
            before = connection.execute('SELECT * FROM items').fetchall()
            state = connection.execute('SELECT * FROM source_state').fetchall()
            with mock.patch.object(rss_sources.pyexpat, 'version_info', (2, 5, 0)), \
                    mock.patch.object(dashboard, 'fetch_url', return_value=rss(120)), \
                    self.assertRaisesRegex(ValueError, 'Expat 2.6.0'):
                dashboard.refresh_source(SOURCE)
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(), before)
            self.assertEqual(connection.execute('SELECT * FROM source_state').fetchall(), state)

    def test_sync_path_has_no_clock_pause_transport_or_extra_callbacks(self):
        with mock.patch.object(dashboard.time, 'monotonic', side_effect=AssertionError('synchronous clock')), \
                mock.patch.object(dashboard.time, 'sleep', side_effect=AssertionError('synchronous pause')), \
                mock.patch.object(source_transport.SourceTransport, 'check', side_effect=AssertionError('worker check')):
            self.assertEqual(len(dashboard.load_feed(URL, lambda _: rss(120))), 120)

    def test_small_chunks_preserve_utf8_namespaces_entities_tails_and_xhtml_title_identity(self):
        payload = feed(body('Before &amp; <b>Ω emoji 🐍</b> after &lt;literal&gt;.<p>OWN_END</p>'))
        payload = payload.replace(b'<title>Release 0</title>', b'<title type="html">&lt;b&gt;Model Next&lt;/b&gt;</title>')
        expected = rss_sources.parse_feed(payload)
        for chunk in (1, 7, 64, 16384):
            with self.subTest(chunk=chunk), mock.patch.object(rss_sources, 'XML_CHUNK_BYTES', chunk):
                self.assertEqual(rss_sources.parse_feed(payload, check=lambda: None), expected)

    def test_completed_entry_trees_are_detached_instead_of_retained_by_channel(self):
        references, roots = [], []
        original = rss_sources.ET.XMLPullParser.read_events
        def events(parser):
            for event, element in original(parser):
                if event == 'start' and element.tag == 'channel':
                    roots.append(element)
                if event == 'start' and element.tag == 'item':
                    references.append(weakref.ref(element))
                yield event, element
        live = []
        def check():
            if len(references) >= 100:
                live.append(sum(reference() is not None for reference in references[:-1]))
        with mock.patch.object(rss_sources.ET.XMLPullParser, 'read_events', events):
            items = rss_sources.parse_feed(rss(500), check=check)
        self.assertEqual(len(items), 500)
        self.assertTrue(live)
        self.assertLessEqual(max(live), 2)
        self.assertTrue(all(len(root) == 0 for root in roots))
        gc.collect()
        self.assertTrue(all(reference() is None for reference in references))

    def test_malformed_or_misplaced_tail_keeps_all_last_good_rows_flags_and_validators(self):
        with closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, SOURCE['id'], [{'title': 'OLD', 'body': 'OWN_OLD_END'}])
            with connection:
                connection.execute('UPDATE items SET read=1,saved=1,hidden=1')
            before = connection.execute('SELECT * FROM items').fetchall()
            state = connection.execute('SELECT * FROM source_state').fetchall()
            good = rss(120)
            for payload in (good[:-8], good + b'<broken>',
                            good.replace(b'</channel>', b'<wrapper><item><title>LOST</title></item></wrapper></channel>')):
                with self.subTest(tail=payload[-70:]), mock.patch.object(dashboard, 'fetch_url', return_value=payload), \
                        self.assertRaises((ValueError, ET.ParseError)):
                    dashboard.refresh_source(SOURCE)
                self.assertEqual(connection.execute('SELECT * FROM items').fetchall(), before)
                self.assertEqual(connection.execute('SELECT * FROM source_state').fetchall(), state)

    def test_entry_limit_rejects_before_consuming_a_large_remaining_tail(self):
        payload = rss(11).replace(b'</channel>', b'<description>' + b'x' * 1000000 + b'</description></channel>')
        sizes = []
        original = rss_sources.ET.XMLPullParser.feed
        def accept(parser, data):
            sizes.append(len(data))
            return original(parser, data)
        with mock.patch.object(rss_sources, 'MAX_FEED_ITEMS', 10), \
                mock.patch.object(rss_sources.ET.XMLPullParser, 'feed', accept), \
                self.assertRaisesRegex(ValueError, 'entry resource limit'):
            rss_sources.parse_feed(payload)
        self.assertLess(sum(sizes), len(payload))

    def test_large_attribute_and_xml_declarations_keep_expats_normal_deferral_and_cancel_points(self):
        for target in ('rss', 'description'):
            payload = ('<?xml version="1.0" encoding="utf-8"?><!DOCTYPE rss [<!ENTITY word "Ω">]>'
                       '<rss><channel><item><title>&word;</title><description>OWN_END</description></item></channel></rss>')
            payload = payload.replace('<' + target + '>', '<' + target + ' data-long="' + 'x' * 100000 + '">').encode()
            checks = []
            with self.subTest(attribute_on=target):
                item, = rss_sources.parse_feed(payload, check=lambda: checks.append(True))
                self.assertEqual((item['title'], item['body']), ('Ω', 'OWN_END'))
                self.assertGreater(len(checks), 10)

    def test_xml_encoding_declarations_survive_odd_byte_boundaries(self):
        original = b'<rss><channel><item><title>caf&#233;</title><description>OWN_END</description></item></channel></rss>'
        expected = rss_sources.parse_feed(original)
        for encoding in ('utf-16', 'iso-8859-1'):
            payload = ('<?xml version="1.0" encoding="' + encoding + '"?>' + original.decode()).encode(encoding)
            with self.subTest(encoding=encoding), mock.patch.object(rss_sources, 'XML_CHUNK_BYTES', 7):
                self.assertEqual(rss_sources.parse_feed(payload), expected)

    def test_small_xhtml_entries_keep_the_fast_standard_serializer(self):
        payload = feed(body('<p>OWN_START</p>' + '<p>Complete context.</p>' * 40 + '<p>OWN_END</p>'))
        expected = rss_sources.parse_feed(payload)
        with mock.patch.object(rss_sources._CheckedText, 'write', side_effect=AssertionError('small entry writer')):
            self.assertEqual(rss_sources.parse_feed(payload, check=lambda: None), expected)

    def test_xhtml_serialization_is_cancellable_without_admitting_body_or_media(self):
        payload = feed(body('<p>OWN_START</p>' + '<p>Complete context.</p>' * 5000 + '<p>OWN_END</p>'))
        writes = []
        original = rss_sources._CheckedText.write
        with closing(source_transport.SourceTransport()) as owner:
            def write(stream, value):
                writes.append(True)
                if len(writes) == 10:
                    owner.close()
                return original(stream, value)
            with mock.patch.object(rss_sources._CheckedText, 'write', write), \
                    self.assertRaises(source_transport.SourceCancelled):
                rss_sources.parse_feed(payload, check=owner.check)
        self.assertEqual(len(writes), 64)
        self.assertEqual(dashboard.html_details.cache_stats()['entries'], 0)

    def test_success_and_cancelled_parsers_do_not_retain_worker_owners(self):
        for cancelled in (False, True):
            owner = source_transport.SourceTransport()
            reference = weakref.ref(owner)
            if cancelled:
                owner.close()
            with owner.activate():
                if cancelled:
                    with self.assertRaises(source_transport.SourceCancelled):
                        dashboard.load_feed(URL, lambda _: rss(100))
                else:
                    self.assertEqual(len(dashboard.load_feed(URL, lambda _: rss(100))), 100)
            owner.close()
            del owner
            gc.collect()
            self.assertIsNone(reference())

    def test_worker_pause_rechecks_cancel_before_resuming_xml(self):
        with closing(source_transport.SourceTransport()) as owner, owner.activate(), \
                mock.patch.object(dashboard.time, 'monotonic', side_effect=(0, 1)), \
                mock.patch.object(dashboard.time, 'sleep', side_effect=lambda _: owner.close()) as pause, \
                mock.patch.object(rss_sources.ET.XMLPullParser, 'feed', side_effect=AssertionError('XML after close')), \
                self.assertRaises(source_transport.SourceCancelled):
            dashboard.load_feed(URL, lambda _: rss(100))
        pause.assert_called_once_with(dashboard.SOURCE_PREPARE_PAUSE_SECONDS)

    def test_closed_during_real_worker_xml_feed_never_publishes_partial_items(self):
        entered, release = threading.Event(), threading.Event()
        failures, chunks = [], []
        original = rss_sources.ET.XMLPullParser.feed
        def accept(parser, data):
            chunks.append(len(data))
            if len(chunks) == 1:
                entered.set()
                if not release.wait(2):
                    raise AssertionError('owned unit gate not released')
            return original(parser, data)
        def prepare():
            try:
                return dashboard.refresh_prepared_source(SOURCE)
            except source_transport.SourceCancelled:
                failures.append(True)
                raise
        worker = dashboard.BackgroundWorker()
        try:
            with closing(dashboard.open_cache(':memory:')) as connection:
                dashboard.cache_items(connection, 'fixture', [{'title': 'OLD', 'body': 'OWN_OLD_END'}])
                before = connection.execute('SELECT * FROM items').fetchall()
                with mock.patch.object(dashboard, 'fetch_url', return_value=rss(200)), \
                        mock.patch.object(rss_sources.ET.XMLPullParser, 'feed', accept):
                    self.assertTrue(worker.submit(('refresh', 'fixture'), prepare))
                    self.assertTrue(entered.wait(2))
                    worker.close()
                    release.set()
                    for thread in worker.threads:
                        thread.join(2)
                        self.assertFalse(thread.is_alive())
                self.assertEqual(failures, [True])
                self.assertEqual(len(chunks), 1)
                self.assertFalse(worker.poll())
                self.assertFalse(worker.pending)
                self.assertEqual(connection.execute('SELECT * FROM items').fetchall(), before)
        finally:
            release.set()
            worker.close()
            for thread in worker.threads:
                thread.join(2)


if __name__ == '__main__':
    unittest.main()
