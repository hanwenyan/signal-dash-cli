"""Source metadata must not build prose, lose media or grow a second cache."""
import json
import unittest
from unittest import mock

import content_cache
import dashboard


class CacheLookupTests(unittest.TestCase):
    def test_lookup_distinguishes_cached_none_from_miss_without_computing(self):
        calls = []
        @content_cache.byte_lru_cache(maxsize=2, max_bytes=2000)
        def result(value):
            calls.append(value)
            return None
        self.assertEqual(result.cache_lookup('a'), (False, None))
        self.assertEqual(calls, [])
        self.assertEqual(result.cache_info().misses, 0)
        result('a')
        self.assertEqual(result.cache_lookup('a'), (True, None))
        self.assertEqual(calls, ['a'])
        self.assertEqual(result.cache_info().hits, 1)

    def test_lookup_hit_refreshes_lru_without_changing_byte_charge(self):
        @content_cache.byte_lru_cache(maxsize=2, max_bytes=4000)
        def result(value):
            return (value,)
        first = result('a')
        result('b')
        charged = result.cache_stats()['estimated_bytes']
        found, value = result.cache_lookup('a')
        self.assertTrue(found)
        self.assertIs(value, first)
        self.assertEqual(result.cache_stats()['estimated_bytes'], charged)
        result('c')
        self.assertEqual(result.cache_lookup('b'), (False, None))
        self.assertEqual(result.cache_lookup('a'), (True, first))

    def test_clear_and_disabled_or_oversized_results_are_not_lookup_hits(self):
        for budget in (0, 1000):
            @content_cache.byte_lru_cache(maxsize=2, max_bytes=budget)
            def result(value):
                return value
            result('oversized' * 1000)
            self.assertEqual(result.cache_lookup('oversized' * 1000), (False, None))
            result('small')
            result.cache_clear()
            self.assertEqual(result.cache_lookup('small'), (False, None))
            self.assertEqual(result.cache_stats()['estimated_bytes'], 0)


class MediaExtractionTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_media_discovery_never_collects_article_text_or_table_rows(self):
        body = '<table><tr><td>' + 'Complete article text. '*3000 + '</td><td>42</table><img src="https://fixture.invalid/a.png">'
        with mock.patch.object(dashboard.TextExtractor, 'append_part', side_effect=AssertionError('unneeded prose')):
            self.assertEqual(dashboard.html_images(body), ('https://fixture.invalid/a.png',))
        parser = dashboard.MediaExtractor()
        parser.feed(body)
        parser.close()
        self.assertFalse(hasattr(parser, 'parts'))
        self.assertFalse(hasattr(parser, 'rows'))

    def test_media_and_full_text_modes_keep_the_same_expected_links_images_and_order(self):
        body = ('<p>FIRST 日本語 &amp; context</p><!-- <img src="comment.png"> -->'
                '<a HREF="https://fixture.invalid/a?x=1&amp;y=2">Source</a>'
                '<img src="https://fixture.invalid/a.png"><img src="https://fixture.invalid/a.png">'
                '<img width="1" height="1" src="tracker.png">'
                '<img src="https://fixture.invalid/b.png" width="17" height="1"/>'
                '<script>"<img src=script.png>"</script><style>hidden</style>'
                '<table><tr><td>Metric<td>42</table><p>LAST</p>')
        expected = (('https://fixture.invalid/a.png', 'https://fixture.invalid/b.png'),
                    ('https://fixture.invalid/a?x=1&y=2',))
        media = dashboard.html_details(body, media_only=True)
        full = dashboard.html_details(body)
        self.assertEqual(media, ('', *expected))
        self.assertEqual(full[1:], expected)
        self.assertIn('FIRST 日本語 & context', full[0])
        self.assertIn('Metric | 42', full[0])
        self.assertTrue(full[0].endswith('LAST'))
        self.assertNotIn('hidden', full[0])

    def test_media_requests_reuse_an_existing_complete_parse_without_another_parse(self):
        body = '<p>OWN_CONTEXT</p><a href="https://fixture.invalid/a">Source</a><img src="image.png">'
        full = dashboard.html_details(body)
        with mock.patch.object(dashboard.MediaExtractor, 'feed', side_effect=AssertionError('duplicate parse')):
            self.assertEqual(dashboard.html_images(body), full[1])
            self.assertEqual(dashboard.html_links(body), full[2])
        self.assertEqual(dashboard.html_details.cache_stats()['entries'], 1)

    def test_images_and_links_share_one_media_parse_but_prose_is_still_available(self):
        body = '<p>OWN_CONTEXT</p><a href="https://fixture.invalid/a">Source</a><img src="image.png">'
        original = dashboard.MediaExtractor.feed
        calls = []
        def feed(parser, value):
            calls.append(type(parser))
            return original(parser, value)
        with mock.patch.object(dashboard.MediaExtractor, 'feed', feed):
            self.assertEqual(dashboard.html_images(body), ('image.png',))
            self.assertEqual(dashboard.html_links(body), ('https://fixture.invalid/a',))
            self.assertEqual(calls, [dashboard.MediaExtractor])
            self.assertEqual(dashboard.html_to_text(body), 'OWN_CONTEXT\nSource')
            self.assertEqual(calls, [dashboard.MediaExtractor, dashboard.TextExtractor])
        stats = dashboard.html_details.cache_stats()
        self.assertEqual((stats['entries'], stats['max_entries'], stats['max_bytes']), (2, 128, dashboard.HTML_CACHE_BYTES))
        self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])

    def test_partial_markup_entities_and_duplicate_attributes_match_full_parse(self):
        for body in ('<IMG src="a" src="b"/><A href="one" href="two">x',
                     '<a href="https://fixture.invalid/?x=&amp;amp;">x</a><img src="&amp;amp;.png">',
                     '<p>text<img src="partial', '<style><img src="style.png"></style><img src="real.png">',
                     '<table><tr><td><img src="cell.png"><td><a href="source">x'):
            with self.subTest(body=body):
                self.assertEqual(dashboard.html_details(body, media_only=True)[1:], dashboard.html_details(body)[1:])

    def test_cache_modes_share_one_unchanged_byte_and_entry_budget(self):
        for index in range(14):
            body = f'<p>OWN_{index} ' + 'Complete text. '*18000 + '</p><img src="image.png">'
            dashboard.html_images(body)
            self.assertIn(f'OWN_{index}', dashboard.html_to_text(body))
            stats = dashboard.html_details.cache_stats()
            self.assertLessEqual(stats['estimated_bytes'], dashboard.HTML_CACHE_BYTES)
            self.assertLessEqual(stats['entries'], 128)
        self.assertGreater(stats['evictions'], 0)

    def test_source_metadata_does_not_modify_original_body_or_omit_the_last_media(self):
        body = '<p>OWN_START</p>' + '<p>Text &amp; more</p>'*4000 + '<img src="last.png"><a href="https://fixture.invalid/source">End</a>'
        item = {'title': 'Own', 'body': body, 'url': 'https://www.reddit.com/r/fixture/comments/abc/title'}
        prepared = dashboard.prepare_cache_items('fixture', [item])
        self.assertEqual(json.loads(prepared.rows[0].data), item)
        summary = json.loads(prepared.rows[0].summary)
        self.assertEqual(summary['image'], 'last.png')
        self.assertEqual(summary['_body_digest'], dashboard.body_digest(body))
        self.assertEqual(summary['_story_url'], 'https://fixture.invalid/source')
        self.assertEqual(item['body'], body)

    def test_uncached_media_extraction_keeps_cooperative_cancellation_without_publishing_partial_media(self):
        checks = []
        def check():
            checks.append(True)
            if len(checks) == 2:
                raise RuntimeError('controlled cancellation')
        body = '<img src="first.png">' + '<p>Complete context.</p>'*3000 + '<img src="last.png">'
        with self.assertRaisesRegex(RuntimeError, 'controlled cancellation'):
            dashboard.extract_html_details(body, media_only=True, check=check)
        self.assertEqual(len(checks), 2)
        self.assertEqual(dashboard.html_details.cache_stats()['entries'], 0)


class MediaProbeTests(unittest.TestCase):
    def test_probe_rejects_unbounded_inputs_before_loading_or_preparing(self):
        from benchmarks import media_extraction as probe
        with mock.patch.object(dashboard, 'load_feed', side_effect=AssertionError('fixture loaded')):
            for value in (0, 6, True):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    probe.probe(value)
            with self.assertRaises(ValueError):
                probe.probe(1, pressure='yes')
        for kind, count in (('unknown', 1), ('ordinary', 0), ('ordinary', 101), ('ordinary', True)):
            with self.subTest(kind=kind, count=count), self.assertRaises(ValueError):
                probe.fixture_items(kind, count)

    def test_generated_fixtures_keep_both_complete_markers_and_known_media(self):
        from benchmarks import media_extraction as probe
        for kind in ('ordinary', 'text-heavy', 'markup-heavy'):
            rows = probe.fixture_items(kind, 3)
            self.assertEqual(len(rows), 3)
            for index, item in enumerate(rows):
                self.assertIn(f'OWN_START_{index}', item['body'])
                self.assertIn(f'OWN_END_{index}', item['body'])
                self.assertIn('https://fixture.invalid/image.png', item['body'])


if __name__ == '__main__':
    unittest.main()
