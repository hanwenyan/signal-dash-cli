"""Entry-local attachment previews; no article/video fetches or gallery changes."""
import contextlib
import json
from pathlib import Path
import unittest
from unittest import mock

import dashboard
import rss_sources
from item_store import BodyStore
from test_http_cache import requests, response


URL = 'https://fixture.invalid/feed'
POST = 'https://fixture.invalid/post'
IMAGE = 'https://fixture.invalid/entry.jpg'
POSTER = 'https://fixture.invalid/poster.jpg'


def rss(extra, body='OWN_ENTRY_CONTEXT'):
    return f'''<rss xmlns:media="http://search.yahoo.com/mrss/"><channel>
<image><url>https://fixture.invalid/channel-logo.png</url></image>
<media:thumbnail url="https://fixture.invalid/channel-avatar.jpg"/>
<item><title>Own post</title><link>{POST}</link><pubDate>Wed, 14 Oct 2026 12:00:00 GMT</pubDate>
<description><![CDATA[{body}]]></description>{extra}</item>
<item><title>Neighbor</title><link>https://fixture.invalid/neighbor</link><description>NEIGHBOR_OWN_BODY</description></item>
</channel></rss>'''.encode()


def load(payload):
    fetch = mock.Mock(return_value=payload)
    with mock.patch.object(dashboard, 'materialize_image', side_effect=AssertionError('image download')), \
            mock.patch.object(dashboard, 'materialize_video_thumbnail', side_effect=AssertionError('video extraction')):
        items = dashboard.load_feed(URL, fetch)
    fetch.assert_called_once_with(URL)
    return items


class FeedAttachmentTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_rss_image_enclosure_supplies_only_its_own_posts_preview(self):
        first, second = load(rss(f'<enclosure url="{IMAGE}" type="image/jpeg" length="100"/>'))
        self.assertEqual(dashboard.item_images(first), [IMAGE])
        self.assertEqual(dashboard.item_images(second), [])
        self.assertEqual((first['url'], first['body'], second['body']), (POST, 'OWN_ENTRY_CONTEXT', 'NEIGHBOR_OWN_BODY'))
        self.assertNotIn('_feed_image', first)
        self.assertFalse(first.get('video'))

    def test_video_enclosure_uses_supplied_poster_without_enabling_video_or_extracting_one(self):
        first = load(rss(f'<enclosure url="https://fixture.invalid/video.mp4" type="video/mp4"/>'
                         f'<media:thumbnail url="{POSTER}"/>'))[0]
        self.assertEqual(dashboard.item_images(first), [POSTER])
        self.assertFalse(first.get('video'))
        self.assertFalse(first['image'].startswith('poster:'))
        self.assertEqual(dashboard.item_images(load(rss('<enclosure url="https://fixture.invalid/video.mp4" type="video/mp4"/>'))[0]), [])

    def test_supplied_poster_precedes_synthetic_reddit_video_extraction(self):
        first = load(rss(f'<media:thumbnail url="{POSTER}"/>',
                         '<a href="https://v.redd.it/owned">video</a>'))[0]
        self.assertEqual(first['video'], 'https://v.redd.it/owned')
        self.assertEqual(dashboard.item_images(first), [POSTER])

    def test_existing_html_gallery_wins_without_adding_logo_or_redundant_enclosure(self):
        body = '<p>OWN_TEXT</p><img src="https://fixture.invalid/one.jpg"/><img src="https://fixture.invalid/two.jpg"/>'
        first = load(rss(f'<enclosure url="{IMAGE}" type="image/jpeg"/>'
                         '<media:thumbnail url="https://fixture.invalid/unhelpful-logo.jpg"/>', body))[0]
        self.assertEqual(dashboard.item_images(first), ['https://fixture.invalid/one.jpg', 'https://fixture.invalid/two.jpg'])
        self.assertEqual(first['body'], body)

    def test_atom_image_enclosure_does_not_replace_the_original_article_link(self):
        payload = f'''<feed xmlns="http://www.w3.org/2005/Atom"><icon>https://fixture.invalid/avatar.png</icon>
<entry><title>Own post</title><link rel="self" href="https://fixture.invalid/api"/>
<link rel="enclosure" type="image/jpeg" href="{IMAGE}"/><link href="{POST}"/>
<content type="html">OWN_ATOM_CONTEXT</content></entry></feed>'''.encode()
        first = load(payload)[0]
        self.assertEqual((first['url'], first['body']), (POST, 'OWN_ATOM_CONTEXT'))
        self.assertEqual(dashboard.item_images(first), [IMAGE])

    def test_media_rss_content_groups_and_nested_posters_supply_a_single_primary_preview(self):
        for extra in (
            f'<media:content medium="image" url="{IMAGE}"/>',
            f'<media:content type="image/jpeg" url="{IMAGE}"/>',
            f'<media:group><media:content medium="image" url="{IMAGE}"/></media:group>',
            f'<media:content medium="video" url="https://fixture.invalid/v.mp4"><media:thumbnail url="{IMAGE}"/></media:content>',
            f'<media:group><media:content medium="video"><media:thumbnail url="{IMAGE}"/></media:content></media:group>',
            f'<media:thumbnail url="{IMAGE}"/><media:thumbnail url="https://fixture.invalid/alternate-size.jpg"/>',
        ):
            with self.subTest(extra=extra):
                self.assertEqual(dashboard.item_images(load(rss(extra))[0]), [IMAGE])

    def test_invalid_or_non_image_enclosures_and_foreign_extensions_are_not_previews(self):
        for url in ('file:///private/image.png', 'data:image/png;base64,AAAA', 'javascript:alert(1)',
                    '//fixture.invalid/picture.jpg', '/relative.jpg',
                    'https://user:secret@fixture.invalid/image.jpg', 'https://fixture.invalid:bad/image.jpg',
                    'https://fixture.invalid/path with space.jpg'):
            with self.subTest(url=url):
                self.assertEqual(dashboard.item_images(load(rss(f'<enclosure type="image/jpeg" url="{url}"/>'))[0]), [])
        for extra in (
            '<enclosure url="https://fixture.invalid/podcast.mp3" type="audio/mpeg"/>',
            f'<enclosure url="{IMAGE}"/>',
            f'<media:content medium="image" type="video/mp4" url="{IMAGE}"/>',
            f'<unrelated xmlns="https://fixture.invalid/widget"><thumbnail url="{IMAGE}"/></unrelated>',
        ):
            with self.subTest(extra=extra):
                self.assertEqual(dashboard.item_images(load(rss(extra))[0]), [])

    def test_image_mime_parameters_case_and_invalid_first_candidate(self):
        first = load(rss('<enclosure type="image/jpeg" url="javascript:invalid"/>'
                         f'<enclosure type="IMAGE/JPEG; charset=binary" url="{IMAGE}"/>'))[0]
        self.assertEqual(dashboard.item_images(first), [IMAGE])

    def test_declared_tiny_tracking_images_are_skipped_before_choosing_a_real_preview(self):
        first = load(rss('<media:thumbnail url="https://fixture.invalid/pixel.gif" width="1" height="1"/>'
                         f'<media:thumbnail url="{IMAGE}" width="640" height="360"/>'))[0]
        self.assertEqual(dashboard.item_images(first), [IMAGE])
        self.assertEqual(dashboard.item_images(load(rss('<media:content medium="image" '
                         'url="https://fixture.invalid/pixel.png" width="2" height="2"/>'))[0]), [])

    def test_parser_version_invalidates_old_validators_then_identical_refresh_reuses_snapshot(self):
        source = {'id': 'expert', 'title': 'Expert', 'type': 'rss', 'url': URL}
        with mock.patch.object(rss_sources, 'PARSER_VERSION', '1'):
            old_key = dashboard.source_request_key(source)
        self.assertNotEqual(dashboard.source_request_key(source), old_key)
        payload = rss(f'<enclosure url="{IMAGE}" type="image/jpeg"/>')
        state = {'request_key': old_key, 'content_at': str(dashboard.time.time()), 'cache_available': '1', 'etag': '"old"'}
        with requests(response(payload, url=URL, ETag='"current"')) as opener:
            update = dashboard.refresh_source(source, state)
            self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))
        self.assertEqual(dashboard.item_images(update.items[0]), [IMAGE])
        fresh = {**state, 'request_key': update.request_key, 'feed_digest': update.feed_digest, 'etag': update.etag}
        with requests(response(payload, url=URL, ETag='"current"')):
            self.assertIsNone(dashboard.refresh_source(source, fresh).items)

    def test_cache_upgrade_preserves_identity_body_flags_and_exposes_media_without_body_reads(self):
        source = {'id': 'expert', 'title': 'Expert', 'type': 'rss', 'url': URL}
        legacy = {'title': 'Own post', 'url': POST, 'body': 'OWN_ENTRY_CONTEXT', 'published': 'Wed, 14 Oct 2026 12:00:00 GMT', '_kind': 'feed'}
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            dashboard.cache_items(connection, 'expert', [legacy], 30)
            old = dashboard.cached_items(connection, 'expert')[0]
            for flag in ('read', 'saved', 'hidden'):
                dashboard.set_item_flag(connection, 'expert', old, flag, True)
            fresh = load(rss(f'<media:thumbnail url="{POSTER}"/>'))
            dashboard.cache_items(connection, 'expert', fresh, 30)
            stored = connection.execute('SELECT item_id,read,saved,hidden,data FROM items WHERE item_id=?', (old['_item_id'],)).fetchone()
            self.assertEqual(stored[:4], (old['_item_id'], 1, 1, 1))
            self.assertEqual(json.loads(stored[4])['body'], old['body'])
            with connection:
                connection.execute('UPDATE items SET hidden=0')
            with contextlib.closing(BodyStore(connection)) as bodies, \
                    contextlib.closing(dashboard.make_queue_store(connection, [source], bodies)) as store:
                rows = store.rows(view='media')
                self.assertEqual(len(rows), 1)
                self.assertEqual(dashboard.item_images(rows[0]), [POSTER])
                self.assertEqual(bodies.cache_stats()['misses'], 0)


if __name__ == '__main__':
    unittest.main()
