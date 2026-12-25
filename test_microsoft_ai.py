"""Official news RSS configuration and standard reader/cache integration."""
import contextlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import dashboard
from test_http_cache import not_modified, requests, response

URL = 'https://microsoft.ai/feed/?post_type=new'
FEED = b'''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"
 xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>
<title>Microsoft AI</title><link>https://microsoft.ai/</link>
<item><title>OWN_PRETRAINING_ANNOUNCEMENT</title>
<link>https://microsoft.ai/news/own-pretraining/</link>
<guid isPermaLink="false">https://microsoft.ai/?post_type=new&amp;p=123</guid>
<pubDate>Thu, 15 Oct 2026 16:09:01 +0000</pubDate><dc:creator>OWN_RESEARCHER</dc:creator>
<category>Lab Notes</category><description>OWN_SHORT_EXCERPT</description>
<content:encoded><![CDATA[<p>OWN_PRETRAINING_BODY. Post-training is ongoing;
this is not a public weights release.</p><p>OWN_PRETRAINING_END</p>]]></content:encoded></item>
<item><title>OWN_CODING_MODEL_UPDATE</title>
<link>https://microsoft.ai/news/own-coding-model/</link>
<guid isPermaLink="false">https://microsoft.ai/?post_type=new&amp;p=122</guid>
<pubDate>Wed, 07 Oct 2026 18:05:00 +0000</pubDate><category>Models</category>
<content:encoded><![CDATA[<p>OWN_CODE_BODY &amp; complete context.</p>]]></content:encoded></item>
</channel></rss>'''


def source():
    return next(item for item in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
                if item['id'] == 'microsoft-ai')


class MicrosoftAITests(unittest.TestCase):
    def test_catalog_is_direct_lab_news_and_preserves_separate_company_press_feed(self):
        current = source()
        self.assertEqual({key: current[key] for key in ('id', 'type', 'title', 'group', 'url', 'refresh_minutes')},
                         {'id': 'microsoft-ai', 'type': 'rss', 'title': 'Microsoft AI',
                          'group': 'AI labs & APIs', 'url': URL, 'refresh_minutes': '15'})
        sources = {item['id']: item for item in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))}
        self.assertEqual(sources['microsoft-press']['url'], 'https://news.microsoft.com/source/tag/press-releases/feed/')
        self.assertNotEqual(current['group'], sources['microsoft-press']['group'])
        self.assertEqual(current['retain_unread'], 'True')
        for field in ('_sec_contact', 'query', 'credentials', 'token', 'path', 'provider'):
            self.assertNotIn(field, current)

    def test_fetch_uses_existing_bounded_rss_path_and_keeps_distinct_full_bodies(self):
        with mock.patch.object(dashboard, 'fetch_url', return_value=FEED) as fetch:
            update = dashboard.refresh_source(source())
        fetch.assert_called_once_with(URL, headers={}, max_bytes=dashboard.MAX_RESPONSE_BYTES, response_metadata=mock.ANY)
        first, second = update.items
        self.assertEqual([item['title'] for item in update.items], ['OWN_PRETRAINING_ANNOUNCEMENT', 'OWN_CODING_MODEL_UPDATE'])
        self.assertEqual(first['published'], 'Thu, 15 Oct 2026 16:09:01 +0000')
        self.assertEqual(first['author'], 'OWN_RESEARCHER')
        self.assertEqual(json.loads(first['categories']), ['Lab Notes'])
        self.assertIn('OWN_PRETRAINING_END', first['body'])
        self.assertIn('not a public weights release', first['body'])
        self.assertIn('OWN_CODE_BODY', second['body'])
        self.assertNotIn('OWN_PRETRAINING_BODY', second['body'])
        self.assertNotIn('OWN_CODE_BODY', first['body'])
        for item in update.items:
            self.assertEqual(item['source'], 'Microsoft AI')
            self.assertEqual(dashboard.reader_tabs(item, 'post'), '[ARTICLE]')
            self.assertFalse(dashboard.item_images(item))
            self.assertFalse(item.get('video'))

    def test_lab_notes_reach_ai_updates_without_a_model_keyword_or_release_claim(self):
        current = source()
        current['_items'] = dashboard.source_items(current, lambda _: FEED)
        for item in current['_items']:
            item['_source_id'] = current['id']
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, current['id'], current['_items'], retain_days=30)
            bodies = dashboard.BodyStore(connection)
            self.addCleanup(bodies.close)
            store = dashboard.make_queue_store(connection, [current], bodies)
            self.addCleanup(store.close)
            rows = store.rows(view='ai-updates')
            self.assertEqual({row['title'] for row in rows}, {'OWN_PRETRAINING_ANNOUNCEMENT', 'OWN_CODING_MODEL_UPDATE'})
            self.assertEqual([item['title'] for item in dashboard.view_items('ai-updates', [current])],
                             ['OWN_PRETRAINING_ANNOUNCEMENT', 'OWN_CODING_MODEL_UPDATE'])
            self.assertFalse(store.rows(view='finance-updates'))

    def test_refetch_preserves_identity_flags_and_unchanged_content_skips_import(self):
        current = source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with mock.patch.object(dashboard, 'fetch_url', return_value=FEED):
                first = dashboard.refresh_source(current)
            dashboard.commit_source_refresh(connection, current, first)
            original = dashboard.cached_items(connection, current['id'])[0]
            for flag in ('read', 'saved', 'hidden'):
                dashboard.set_item_flag(connection, current['id'], original, flag, True)
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            dashboard.load_source_state(connection, current)
            state = {field: current.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}
            with mock.patch.object(dashboard, 'fetch_url', return_value=FEED):
                second = dashboard.refresh_source(current, state)
            self.assertIsNone(second.items)
            dashboard.commit_source_refresh(connection, current, second)
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)
            stored = connection.execute('SELECT read,saved,hidden FROM items WHERE item_id=?',
                                        (dashboard.item_id(current['id'], original),)).fetchone()
            self.assertEqual(stored, (1, 1, 1))

    def test_conditional_304_reuses_existing_cache_without_reading_feed_or_rewriting_flags(self):
        current = source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with requests(response(FEED, url=URL, ETag='"mai-news"', Last_Modified='Thu, 15 Oct 2026 18:18:19 GMT')):
                first = dashboard.refresh_source(current)
            dashboard.commit_source_refresh(connection, current, first)
            dashboard.load_source_state(connection, current)
            state = {field: current.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            result = not_modified(ETag='"mai-news"')
            result.url = URL
            self.addCleanup(result.close)
            with requests(result) as opener, mock.patch.object(dashboard.rss_sources, 'parse_feed', side_effect=AssertionError('304 parsed')):
                second = dashboard.refresh_source(current, state)
            self.assertIsNone(second.items)
            self.assertEqual(opener.open.call_args.args[0].get_header('If-none-match'), '"mai-news"')
            self.assertTrue(result.fp is None or result.fp.closed)
            dashboard.commit_source_refresh(connection, current, second)
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)

    def test_corrupted_refresh_keeps_previous_complete_items_and_http_state(self):
        current = source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with mock.patch.object(dashboard, 'fetch_url', return_value=FEED):
                first = dashboard.refresh_source(current)
            dashboard.commit_source_refresh(connection, current, first)
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            state = connection.execute('SELECT * FROM source_state').fetchall()
            with mock.patch.object(dashboard, 'fetch_url', return_value=FEED[:-30]), self.assertRaises(dashboard.ET.ParseError):
                dashboard.refresh_source(current)
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)
            self.assertEqual(connection.execute('SELECT * FROM source_state').fetchall(), state)


if __name__ == '__main__':
    unittest.main()
