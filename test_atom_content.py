"""Structured Atom bodies must not disappear from successful feed snapshots."""
import contextlib
import json
import unittest
from unittest import mock

import dashboard
import rss_sources


URL = 'https://fixture.invalid/releases.atom'
POST = 'https://fixture.invalid/releases/one'
IMAGE = 'https://fixture.invalid/chart.png?x=1&y=2'
XHTML = 'http://www.w3.org/1999/xhtml'


def feed(content, *, summary='', count=1):
    entries = ''.join(
        f'<entry><title>Release {index}</title><id>urn:fixture:{index}</id>'
        f'<link href="{POST}/{index}"/><published>2026-10-15T12:00:00Z</published>'
        f'{content.replace("OWN_INDEX", str(index))}{summary}</entry>'
        for index in range(count))
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'.encode()


def body(inner, *, prefix=''):
    tag = prefix + ':' if prefix else ''
    namespace = f'xmlns:{prefix}' if prefix else 'xmlns'
    return f'<content type="xhtml"><{tag}div {namespace}="{XHTML}">{inner}</{tag}div></content>'


class AtomContentTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_default_namespace_keeps_all_paragraphs_without_the_required_wrapper(self):
        item = rss_sources.parse_feed(feed(body('<p>OWN_START</p><p>OWN_COMPLETE_END</p>')))[0]
        self.assertEqual(item['body'], '<p>OWN_START</p><p>OWN_COMPLETE_END</p>')
        self.assertEqual(dashboard.html_to_text(item['body']), 'OWN_START\nOWN_COMPLETE_END')

    def test_namespace_prefixes_do_not_change_body_bytes_or_snapshot_identity(self):
        default = rss_sources.parse_feed(feed(body('<p>OWN_CONTEXT</p>')))
        prefixed = rss_sources.parse_feed(feed(body('<h:p>OWN_CONTEXT</h:p>', prefix='h')))
        self.assertEqual(prefixed, default)
        self.assertIn('OWN_CONTEXT', default[0]['body'])
        self.assertEqual(rss_sources.snapshot_digest('fixture', default),
                         rss_sources.snapshot_digest('fixture', prefixed))

    def test_wrapper_text_inline_tails_entities_and_unicode_keep_their_order(self):
        item = rss_sources.parse_feed(feed(body('Before &amp; <b>bold Ω</b> after &lt;literal&gt;.')))[0]
        self.assertEqual(dashboard.html_to_text(item['body']), 'Before & bold Ω after <literal>.')

    def test_tables_links_and_image_references_use_the_existing_reader_and_media_path(self):
        inner = ('<p>OWN_CONTEXT</p><table><tr><td>Metric</td><td>42</td><td></td></tr></table>'
                 '<a href="https://fixture.invalid/source?x=1&amp;y=2">Source</a>'
                 '<img src="https://fixture.invalid/chart.png?x=1&amp;y=2"/>')
        with mock.patch.object(dashboard, 'materialize_image', side_effect=AssertionError('image download')), \
             mock.patch.object(dashboard, 'materialize_video_thumbnail', side_effect=AssertionError('video download')):
            item = dashboard.load_feed(URL, lambda _: feed(body(inner)))[0]
        self.assertIn('Metric | 42 |', dashboard.html_to_text(item['body']))
        self.assertEqual(dashboard.html_links(item['body']), ('https://fixture.invalid/source?x=1&y=2',))
        self.assertEqual(dashboard.item_images(item), [IMAGE])

    def test_literal_markup_is_readable_text_not_an_image_or_link_to_prefetch(self):
        inner = ('<p>OWN_START</p><code>&lt;img src="https://fixture.invalid/not-an-image.png"/&gt;'
                 '&lt;a href="https://fixture.invalid/not-a-link"&gt;example&lt;/a&gt;</code>'
                 '<script>&lt;/script&gt;&lt;img src="https://fixture.invalid/script.png"/&gt;</script><p>OWN_END</p>')
        item = dashboard.load_feed(URL, lambda _: feed(body(inner)))[0]
        text = dashboard.html_to_text(item['body'])
        self.assertIn('<img src="https://fixture.invalid/not-an-image.png"/>', text)
        self.assertIn('OWN_END', text)
        self.assertEqual(dashboard.item_images(item), [])
        self.assertEqual(dashboard.html_links(item['body']), ())

    def test_structured_summary_fallback_and_content_precedence_remain_entry_local(self):
        summary = '<summary type="xhtml"><div xmlns="'+XHTML+'"><p>OWN_SUMMARY</p></div></summary>'
        for content, expected in (('', 'OWN_SUMMARY'), (body(''), 'OWN_SUMMARY'),
                                  (body('<p>OWN_CONTENT</p>'), 'OWN_CONTENT')):
            with self.subTest(expected=expected):
                item = rss_sources.parse_feed(feed(content, summary=summary))[0]
                self.assertEqual(dashboard.html_to_text(item['body']), expected)
        items = rss_sources.parse_feed(feed(body('<p>OWN_POST_OWN_INDEX_END</p>'), count=120))
        self.assertEqual([dashboard.html_to_text(item['body']) for item in items],
                         [f'OWN_POST_{index}_END' for index in range(120)])

    def test_external_content_needs_only_the_supplied_summary_and_never_another_request(self):
        content = '<content type="application/xhtml+xml" src="https://fixture.invalid/full-article"/>'
        with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('extra request')):
            item = dashboard.load_feed(URL, lambda _: feed(content, summary='<summary>OWN_SUMMARY</summary>'))[0]
        self.assertEqual(item['body'], 'OWN_SUMMARY')

    def test_plain_and_escaped_html_body_paths_keep_their_existing_bytes(self):
        for content, expected in (('<content>Plain complete text</content>', 'Plain complete text'),
                                  ('<content type="text">1 &lt; 2 &amp; 3</content>', '1 < 2 & 3'),
                                  ('<content type="html">&lt;p&gt;Complete &amp;amp; HTML&lt;/p&gt;</content>',
                                   '<p>Complete &amp; HTML</p>')):
            with self.subTest(content=content):
                self.assertEqual(rss_sources.parse_feed(feed(content))[0]['body'], expected)

    def test_invalid_structured_bodies_reject_the_snapshot_instead_of_certifying_empty_content(self):
        for invalid in ('<div>Wrong namespace</div>', '<p xmlns="'+XHTML+'">Wrong wrapper</p>',
                        '<div xmlns="'+XHTML+'"/><div xmlns="'+XHTML+'"/>',
                        'Outside<div xmlns="'+XHTML+'"/>', '<div xmlns="'+XHTML+'"/>Outside'):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'Atom XHTML.*keeping cached'):
                rss_sources.parse_feed(feed('<content type="xhtml">'+invalid+'</content>',
                                            summary='<summary>Must not mask invalid content</summary>'))

    def test_foreign_namespace_tags_cannot_turn_into_html_images(self):
        for foreign in ('<f:img xmlns:f="urn:foreign" src="https://fixture.invalid/not-an-image.png"/>',
                        '<img xmlns="" src="https://fixture.invalid/not-an-image.png"/>'):
            with self.subTest(foreign=foreign):
                item = rss_sources.parse_feed(feed(body('<p>OWN_END</p>'+foreign)))[0]
                self.assertIn('OWN_END', item['body'])
                self.assertEqual(dashboard.html_images(item['body']), ())

    def test_deep_serializer_failure_is_an_explicit_rejected_snapshot_not_partial_content(self):
        inner = '<section>'*1100 + 'OWN_DEEP_END' + '</section>'*1100
        with self.assertRaisesRegex(ValueError, 'Atom XHTML.*nesting.*keeping cached'):
            rss_sources.parse_feed(feed(body('<p>Must not publish this prefix</p>'+inner)))

    def test_no_process_global_namespace_registration_is_needed(self):
        with mock.patch.object(rss_sources.ET, 'register_namespace', side_effect=AssertionError('global mutation')):
            item = rss_sources.parse_feed(feed(body('<h:p>OWN_END</h:p>', prefix='h')))[0]
        self.assertEqual(item['body'], '<p>OWN_END</p>')

    def test_known_wrapper_shell_removal_keeps_nested_divs_and_escaped_attributes(self):
        content = ('<content type="xhtml">\n<div xmlns="'+XHTML+'" title="a &gt; b">'
                   'Before<div title="c &gt; d">OWN_END</div>after</div>\n</content>')
        item = rss_sources.parse_feed(feed(content))[0]
        self.assertEqual(item['body'], 'Before<div title="c &gt; d">OWN_END</div>after')

    def test_foreign_attributes_retain_their_namespace_binding_on_content_elements(self):
        content = body('<p xmlns:f="urn:fixture" f:detail="value">OWN_END</p>')
        item = rss_sources.parse_feed(feed(content))[0]
        self.assertIn('urn:fixture', item['body'])
        self.assertIn('OWN_END', item['body'])
        self.assertEqual(dashboard.html_to_text(item['body']), 'OWN_END')

    def test_ordinary_xhtml_serializes_once_not_once_per_paragraph(self):
        original = rss_sources.ET.tostring
        with mock.patch.object(rss_sources.ET, 'tostring', wraps=original) as serialize:
            item = rss_sources.parse_feed(feed(body('<p>OWN_CONTEXT</p>'*120+'<p>OWN_END</p>')))[0]
        self.assertEqual(serialize.call_count, 1)
        self.assertTrue(item['body'].endswith('<p>OWN_END</p>'))


class AtomContentCacheTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_parser_upgrade_recovers_empty_cached_body_preserving_flags_and_then_reuses_snapshot(self):
        source = {'id': 'releases', 'title': 'Releases', 'type': 'rss', 'url': URL}
        payload = feed(body('<p>OWN_RECOVERED_COMPLETE_END</p>'))
        with mock.patch.object(rss_sources, 'PARSER_VERSION', '2'):
            previous_key = dashboard.source_request_key(source)
        self.assertNotEqual(dashboard.source_request_key(source), previous_key)
        previous = {'title': 'Release 0', 'url': POST+'/0', 'body': '', 'published': '2026-10-15T12:00:00Z',
                    '_kind': 'feed', 'source': URL}
        previous_digest = rss_sources.snapshot_digest(previous_key+':True', [previous])
        old_update = dashboard.SourceRefresh([previous], previous_key, '"old"', '', previous_key, previous_digest)
        def fetch(url, *, response_metadata, **kwargs):
            response_metadata.update(etag='"new"', reusable='1')
            return payload
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, 'releases', old_update.items, retain_days=30, http_state=old_update)
            for flag in ('read', 'saved', 'hidden'):
                dashboard.set_item_flag(connection, 'releases', previous, flag, True)
            dashboard.load_source_state(connection, source)
            state = {name: source.get('_'+name, '') for name in dashboard.HTTP_STATE_FIELDS}
            with mock.patch.object(dashboard, 'fetch_url', side_effect=fetch) as request:
                update = dashboard.refresh_source(source, state)
            self.assertEqual(request.call_args.kwargs['headers'], {})
            self.assertTrue(dashboard.commit_source_refresh(connection, source, update))
            data, read, saved, hidden = connection.execute('SELECT data,read,saved,hidden FROM items').fetchone()
            self.assertEqual((read, saved, hidden), (1, 1, 1))
            self.assertIn('OWN_RECOVERED_COMPLETE_END', json.loads(data)['body'])
            dashboard.load_source_state(connection, source)
            state = {name: source.get('_'+name, '') for name in dashboard.HTTP_STATE_FIELDS}
            with mock.patch.object(dashboard, 'fetch_url', side_effect=fetch):
                unchanged = dashboard.refresh_source(source, state)
            self.assertIsNone(unchanged.items)
            self.assertEqual(unchanged.feed_digest, update.feed_digest)

    def test_invalid_next_snapshot_keeps_last_good_bodies_flags_and_http_content_state(self):
        source = {'id': 'releases', 'title': 'Releases', 'type': 'rss', 'url': URL}
        previous = {'title': 'Existing', 'url': POST, 'body': 'OWN_LAST_GOOD_COMPLETE_END'}
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, source['id'], [previous])
            dashboard.set_item_flag(connection, source['id'], previous, 'saved', True)
            before = connection.execute('SELECT * FROM items').fetchall()
            state = connection.execute('SELECT content_at,request_key,etag,feed_digest FROM source_state').fetchone()
            with mock.patch.object(dashboard, 'fetch_url', return_value=feed('<content type="xhtml"><div>Invalid</div></content>')):
                report = dashboard.refresh_once(connection, [source], timeout_seconds=3)
            self.assertEqual((report['updated'], report['failed']), (0, 1))
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(), before)
            self.assertEqual(connection.execute('SELECT content_at,request_key,etag,feed_digest FROM source_state').fetchone(), state)


if __name__ == '__main__':
    unittest.main()
