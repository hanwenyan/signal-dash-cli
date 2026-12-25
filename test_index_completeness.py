"""A recognizable article link must not silently disappear from an index."""
import contextlib
import gc
from pathlib import Path
import unittest
from unittest import mock
import weakref

import dashboard
import feed_sources
from test_feed_sources import flight_script, publication
from test_http_cache import requests, response


GOOD = b'<main><section><a href="/blog/known"><h2>Known release</h2><time datetime="2026-10-14"></time></a></section></main>'
CHANGED = GOOD.replace(b'</main>', b'<section><h2>New release outside the anchor</h2>'
                       b'<a href="/blog/new-release">Read more</a><time datetime="2026-10-14"></time></section></main>')


def source(provider='meta-ai'):
    return {'id':'lab','title':'Lab','type':'index','provider':provider,
            'url':feed_sources.index_url(provider)}


class IndexCompletenessTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_one_unrecognized_card_cannot_hide_behind_an_older_valid_article(self):
        for provider, prefix in (('meta-ai', b'/blog/'), ('anthropic-news', b'/news/'),
                                 ('anthropic-engineering', b'/engineering/')):
            with self.subTest(provider=provider):
                self.assertEqual(len(feed_sources.parse_index(provider, GOOD.replace(b'/blog/', prefix))), 1)
                with self.assertRaisesRegex(ValueError, 'article.*title.*keeping cached content'):
                    feed_sources.parse_index(provider, CHANGED.replace(b'/blog/', prefix))

    def test_unclosed_article_anchor_and_empty_or_placeholder_labels_are_not_successful_partial_results(self):
        for label in ('', 'Read', 'Read more', 'Learn more', 'Featured'):
            payload = GOOD.replace(b'</main>', f'<a href="/blog/lost">{label}</a></main>'.encode())
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('meta-ai', payload)
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            feed_sources.parse_index('meta-ai', GOOD.replace(b'</main>', b'<a href="/blog/lost">'))

    def test_duplicate_placeholder_link_is_allowed_when_another_card_represents_the_article(self):
        payload = GOOD.replace(b'</main>', b'<a href="/blog/known">Read more</a></main>')
        rows = feed_sources.parse_index('meta-ai', payload)
        self.assertEqual([row['title'] for row in rows], ['Known release'])

    def test_meta_navigation_and_foreign_links_remain_outside_the_contract(self):
        payload = (b'<header><a href="/blog/header-only">Read more</a></header>' + GOOD.replace(b'</main>',
            b'<nav><a href="/blog/nav-only">Read more</a></nav>'
            b'<footer><a href="/blog/footer-inside">Read more</a></footer>'
            b'<a href="https://other.invalid/blog/foreign">Read more</a></main>') +
            b'<footer><a href="/blog/footer-only">Read more</a></footer>')
        self.assertEqual(len(feed_sources.parse_index('meta-ai', payload)), 1)

    def test_structured_publisher_records_can_supply_a_title_missing_from_the_visible_link(self):
        payload = ('<a href="/news/known">Known release</a><a href="/news/new-release">Read more</a>' +
                   flight_script([publication('New release from CMS','new-release')])).encode()
        rows = feed_sources.parse_index('anthropic-news', payload)
        self.assertEqual({row['title'] for row in rows}, {'Known release','New release from CMS'})

    def test_empty_structured_title_does_not_count_as_a_represented_article(self):
        payload = ('<a href="/news/known">Known release</a><a href="/news/new-release">Read more</a>' +
                   flight_script([publication('   ','new-release')])).encode()
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            feed_sources.parse_index('anthropic-news', payload)

    def test_contract_runs_before_the_existing_output_limit(self):
        payload = GOOD.replace(b'</main>', b'<a href="/blog/second"><h2>Second release</h2></a></main>')
        with mock.patch.object(feed_sources, 'MAX_INDEX_ITEMS', 1):
            self.assertEqual(len(feed_sources.parse_index('meta-ai', payload)), 1)
            with self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('meta-ai', CHANGED)

    def test_rejected_partial_refresh_preserves_content_flags_and_good_http_state(self):
        candidate = source()
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            with requests(response(GOOD,url=candidate['url'],ETag='"good"')):
                old = dashboard.refresh_source(candidate)
            dashboard.commit_source_refresh(connection,candidate,old)
            item = dashboard.cached_items(connection,'lab')[0]
            for flag in ('read','saved','hidden'):
                dashboard.set_item_flag(connection,'lab',item,flag,True)
            before = connection.execute('SELECT * FROM items').fetchall()
            previous = connection.execute('SELECT request_key,etag,last_modified,content_at FROM source_state').fetchone()
            dashboard.load_source_state(connection,candidate)
            with requests(response(CHANGED,url=candidate['url'],ETag='"bad"')) as opener, \
                    mock.patch.object(dashboard,'collection_due',return_value=True), \
                    mock.patch.object(feed_sources,'parse_index',wraps=feed_sources.parse_index) as parse:
                report = dashboard.refresh_once(connection,[candidate],timeout_seconds=2)
                self.assertEqual(opener.open.call_count,1)
                self.assertEqual(parse.call_count,1)
            self.assertEqual((report['failed'],report['updated']),(1,0))
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)
            self.assertEqual(connection.execute('SELECT request_key,etag,last_modified,content_at FROM source_state').fetchone(),previous)
            dashboard.load_source_state(connection,candidate)
            self.assertEqual(dashboard.source_health_status(candidate),'ERROR')
            self.assertIn('cached content retained',candidate['_error'])  # Collector messages remain sanitized.

    def test_new_contract_invalidates_only_its_publication_validators(self):
        candidates = [source(provider) for provider in feed_sources.PUBLICATION_PROVIDERS]
        unrelated = [source('gemini-api'), source('minimax-research'),
                     {'id':'rss','title':'RSS','type':'rss','url':'https://fixture.invalid/feed'}]
        with mock.patch.object(feed_sources,'PUBLICATION_PROVIDERS',frozenset()):
            before = [dashboard.source_request_key(candidate) for candidate in candidates+unrelated]
        after = [dashboard.source_request_key(candidate) for candidate in candidates+unrelated]
        self.assertTrue(all(old != new for old,new in zip(before[:len(candidates)],after[:len(candidates)])))
        self.assertEqual(before[len(candidates):],after[len(candidates):])
        candidate = source()
        with mock.patch.object(feed_sources,'PUBLICATION_PROVIDERS',frozenset()):
            old_key = dashboard.source_request_key(candidate)
        state = {'request_key':old_key,'content_at':str(dashboard.time.time()),'cache_available':'1','etag':'"old"'}
        with requests(response(GOOD,url=candidate['url'],ETag='"new"')) as opener:
            update = dashboard.refresh_source(candidate,state)
        self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))
        self.assertEqual(update.items[0]['title'],'Known release')

    def test_success_and_rejected_layouts_do_not_retain_parser_inventories(self):
        references = []
        initialize = feed_sources._IndexParser.__init__
        def observe(parser, provider):
            initialize(parser, provider)
            references.append(weakref.ref(parser))
        with mock.patch.object(feed_sources._IndexParser,'__init__',observe):
            feed_sources.parse_index('meta-ai',GOOD)
            try:
                feed_sources.parse_index('meta-ai',CHANGED)
            except ValueError:
                pass
            else:
                self.fail('partial layout accepted')
        gc.collect()
        self.assertTrue(all(reference() is None for reference in references))


if __name__ == '__main__':
    unittest.main()
