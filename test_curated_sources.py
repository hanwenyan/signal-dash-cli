"""Curated feed migration checks; synthetic RSS and isolated caches only."""
import contextlib
from pathlib import Path
import time
import unittest
from unittest import mock

import dashboard
from test_http_cache import requests, response

FEED = b'''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel><title>Developer blog</title><link>https://claude.dev/</link>
<item><title>WORKFLOW_ONE</title><link>https://claude.dev/blog/workflow-one/</link>
<guid isPermaLink="true">https://claude.dev/blog/workflow-one/</guid>
<pubDate>Thu, 08 Oct 2026 12:00:00 GMT</pubDate><dc:creator>AUTHOR_ONE</dc:creator>
<category>Agents</category><description><![CDATA[EXCERPT_ONE &amp; tools]]></description></item>
<item><title>WORKFLOW_TWO</title><link>https://claude.dev/blog/workflow-two/</link>
<pubDate>Tue, 06 Oct 2026 12:00:00 GMT</pubDate><dc:creator>AUTHOR_TWO</dc:creator>
<description><![CDATA[EXCERPT_TWO]]></description></item></channel></rss>'''


def current_source():
    return next(source for source in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
                if source['id'] == 'anthropic-engineering')


class CuratedSourcesTests(unittest.TestCase):
    def test_defaults_replace_old_engineering_with_advertised_rss_and_remove_quiet_pete_feed(self):
        sources = dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
        self.assertNotIn('steipete', [source['id'] for source in sources])
        source = current_source()
        self.assertEqual((source['title'], source['type'], source['url'], source['refresh_minutes']),
                         ('claude.dev', 'rss', 'https://claude.dev/rss.xml', '30'))
        self.assertNotIn('_sec_contact', source)

    def test_feed_uses_existing_rss_path_with_own_dates_excerpts_and_no_extra_requests(self):
        source = current_source()
        with mock.patch.object(dashboard, 'fetch_url', return_value=FEED) as fetch:
            update = dashboard.refresh_source(source)
        fetch.assert_called_once_with(source['url'], headers={}, max_bytes=dashboard.MAX_RESPONSE_BYTES, response_metadata=mock.ANY)
        first, second = update.items
        self.assertEqual(first['source'], 'claude.dev')
        self.assertEqual((first['title'], first['author'], first['published']),
                         ('WORKFLOW_ONE', 'AUTHOR_ONE', 'Thu, 08 Oct 2026 12:00:00 GMT'))
        self.assertIn('EXCERPT_ONE', first['body'])
        self.assertIn('EXCERPT_TWO', second['body'])
        self.assertNotIn('EXCERPT_ONE', second['body'])
        self.assertNotIn('AUTHOR_ONE', second['author'])
        for item in update.items:
            self.assertFalse(dashboard.item_images(item))
            self.assertFalse(item.get('video'))
            self.assertEqual(dashboard.reader_tabs(item, 'post'), '[ARTICLE]')

    def test_feed_migration_does_not_reuse_legacy_index_validators(self):
        current = current_source()
        legacy = {**current, 'type': 'index', 'provider': 'anthropic-engineering',
                  'title': 'Anthropic Engineering', 'url': dashboard.feed_sources.index_url('anthropic-engineering')}
        state = {'request_key': dashboard.source_request_key(legacy), 'etag': '"old-index"',
                 'content_at': str(time.time()), 'cache_available': '1'}
        self.assertNotEqual(dashboard.source_request_key(current), state['request_key'])
        with requests(response(FEED, url=current['url'])) as opener:
            dashboard.refresh_source(current, state)
        self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))

    def test_retained_source_id_keeps_saved_legacy_items_and_new_item_read_state(self):
        current = current_source()
        old = {'title': 'OLD_ENGINEERING', 'url': 'https://www.anthropic.com/engineering/old',
               'published': '2026-05-25T00:00:00Z', 'body': 'OLD_EXCERPT', '_kind': 'feed'}
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            dashboard.cache_items(connection, current['id'], [old], retain_days=30)
            cached = dashboard.cached_items(connection, current['id'])[0]
            dashboard.set_item_flag(connection, current['id'], cached, 'saved', True)
            dashboard.set_item_flag(connection, current['id'], cached, 'read', True)
            items = dashboard.source_items(current, lambda _: FEED)
            dashboard.cache_items(connection, current['id'], items, retain_days=30)
            cached = dashboard.cached_items(connection, current['id'])
            legacy = next(item for item in cached if item['title'] == 'OLD_ENGINEERING')
            self.assertEqual((legacy['_saved'], legacy['_read']), ('1', '1'))
            first = next(item for item in cached if item['title'] == 'WORKFLOW_ONE')
            dashboard.set_item_flag(connection, current['id'], first, 'read', True)
            dashboard.cache_items(connection, current['id'], items, retain_days=30)
            cached = dashboard.cached_items(connection, current['id'])
            self.assertEqual(next(item for item in cached if item['title'] == 'WORKFLOW_ONE')['_read'], '1')


if __name__ == '__main__':
    unittest.main()
