"""Offline publication-index regressions; no accounts or article downloads."""

import contextlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
import io

import dashboard
import feed_sources
import lab_sources
from test_dashboard import TerminalHarness
from test_http_cache import headers, requests, response


def flight(*nodes: dict[str, object]) -> bytes:
    text = 'IMAGE_TEXT_MUST_NOT_BECOME_ARTICLE\nwith : and é'
    stream = ':HL["asset", "style"]\n1:T' + format(len(text.encode()), 'x') + ',' + text
    stream += '2:' + json.dumps({'collection': json.dumps(nodes)}) + '\n'
    encoded = json.dumps([1, stream]).replace('<', '\\u003c').replace('>', '\\u003e')
    return ('<html><a href="/en/blog/nav">NAVIGATION_TEXT</a><script>'
            'self.__next_f.push(' + encoded + ')</script></html>').encode()


def kimi_record(identity: str = 'Kimi-k1.5', **values: object) -> dict[str, object]:
    return {'id': identity, 'title': 'Kimi fixture release', 'description': 'KIMI_OWN_EXCERPT',
            'href': 'https://github.com/MoonshotAI/' + identity, 'date': '2026-10-09',
            'image': '/images/2026-10-11/irrelevant-image-date.png', **values}


def kimi_payload(*records: dict[str, object]) -> bytes:
    return flight({'articleList': {'cardLayout': 'firstCardHero', 'items': list(records)},
                   'langPrefix': '/en'})


def cohere_record(identity: str = 'fixture-cohere-id', **values: object) -> dict[str, object]:
    return {'_id': identity, '_type': 'blogPost', 'slug': {'current': 'blog/' + identity},
            'title': 'Cohere fixture release', 'date': '2026-10-09',
            'subtitle': 'COHERE_OWN_EXCERPT', 'tagReferences': [{'tag': ['Product Launch']}],
            '_createdAt': '2025-01-01T00:00:00Z', '_updatedAt': '2026-10-11T00:00:00Z',
            'body': '<p>ARTICLE_BODY_IS_NOT_DOWNLOADED</p>', **values}


def cohere_browse(*records: dict[str, object]) -> dict[str, object]:
    count = len(records)
    return {'regionId': 'blog-browse-all', 'posts': list(records),
            'pagination': {'page': 1, 'limit': count, 'pages': 3, 'total': count * 3,
                           'next': 2, 'prev': None}}


def minimax_record(identity: str = 'fixture-minimax-id', **values: object) -> dict[str, object]:
    return {'newsId': identity, 'title': 'MiniMax fixture announcement',
            'summary': 'MINIMAX_OWN_EXCERPT', 'tags': ['Financial Results'],
            'publishDate': 1787744160000, 'slug': identity,
            'content': '<img src="https://fixture.invalid/never-fetch">ARTICLE_BODY',
            'coverImageUrl': 'https://fixture.invalid/never-fetch', **values}


def minimax_payload(*records: dict[str, object], **values: object) -> bytes:
    return json.dumps({'data': list(records), 'hasMore': True, 'page': 1,
                       'total': len(records), **values}).encode()


def fixtures() -> dict[str, bytes]:
    return {'kimi-research': kimi_payload(kimi_record()),
            'cohere-blog': flight(cohere_browse(cohere_record())),
            'minimax-news': minimax_payload(minimax_record())}


def cohere_products(payload: bytes) -> bytes:
    return payload.replace(b'blog-browse-all', b'blog-category-browse')


def metadata_responses(provider: str, payload: bytes, **values):
    root = response(payload, url=lab_sources.LAB_URLS[provider], **values)
    if provider == 'cohere-blog':
        return root, response(cohere_products(payload), url=feed_sources.COHERE_PRODUCTS_URL, **values)
    return (root,)


def source(provider: str) -> dict[str, str]:
    return {'id': provider, 'title': provider + ' fixture', 'type': 'index',
            'provider': provider, 'url': lab_sources.LAB_URLS[provider]}


class LabPublicationTests(unittest.TestCase):
    def test_kimi_dotted_ids_and_advertised_repository_owners_are_retained(self) -> None:
        records = [kimi_record(),
                   kimi_record('hub', href='https://huggingface.co/moonshotai/Kimi-K2-Instruct-0905'),
                   kimi_record('pages', href='https://moonshotai.github.io/Kimi-Researcher/'),
                   kimi_record('cache', href='https://github.com/kvcache-ai/Mooncake'),
                   kimi_record('blog', href='/en/blog/kimi-k3')]
        items = feed_sources.parse_index('kimi-research', kimi_payload(*records))
        self.assertEqual(len(items), 5)
        self.assertEqual(items[0]['_announcement_id'], 'kimi-research:Kimi-k1.5')
        self.assertEqual(items[2]['url'], 'https://moonshotai.github.io/Kimi-Researcher')
        self.assertTrue(all(item['_kind'] == 'feed' for item in items))

    def test_only_authoritative_kimi_cards_supply_title_excerpt_and_published_date(self) -> None:
        own = kimi_record(date='2026-07-16')
        nav = {'title': 'NAV_WRONG_TITLE', 'date': '2026-10-11', 'description': 'NAV_WRONG_BODY',
               'href': own['href'], 'image': 'IMAGE_WRONG_BODY'}
        items = feed_sources.parse_index('kimi-research',
                                        flight({'articleList': {'items': [own]}, 'langPrefix': '/en'}, nav))
        self.assertEqual(items[0]['published'], '2026-07-16')
        self.assertEqual(items[0]['title'], own['title'])
        self.assertIn('KIMI_OWN_EXCERPT', items[0]['body'])
        for unrelated in ('NAV_WRONG', 'IMAGE_WRONG', 'IMAGE_TEXT', '2026-10-11', 'NAVIGATION_TEXT'):
            self.assertNotIn(unrelated, json.dumps(items))

    def test_dates_keep_day_precision_and_sort_real_instants_across_timezones(self) -> None:
        records = [kimi_record('older', date='2026-10-09T01:00:00+10:00'),
                   kimi_record('newer', date='2026-10-08T22:00:00Z'),
                   kimi_record('day', date='2026-10-07')]
        items = feed_sources.parse_index('kimi-research', kimi_payload(*records))
        self.assertEqual([row['_announcement_id'].split(':')[-1] for row in items], ['newer', 'older', 'day'])
        self.assertEqual(items[-1]['published'], '2026-10-07')
        self.assertEqual(items[0]['published'], '2026-10-08T22:00:00+00:00')

    def test_missing_or_unzoned_dates_are_not_replaced_by_fetch_or_image_time(self) -> None:
        for value in (None, '', '2026-02-30', '2026-10-09T12:00:00', True, 1787744160000):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('kimi-research', kimi_payload(kimi_record(date=value)))

    def test_excerpt_markup_is_literal_and_cannot_create_media_or_cross_item_text(self) -> None:
        records = [kimi_record('one', title='ONE\x1b', description='<img src="https://fixture.invalid/tracker"> ONE & only'),
                   kimi_record('two', description='TWO_OWN_BODY')]
        items = feed_sources.parse_index('kimi-research', kimi_payload(*records))
        self.assertEqual(items[0]['title'], 'ONE')
        self.assertIn('&lt;img', items[0]['body'])
        self.assertNotIn('TWO_OWN_BODY', items[0]['body'])
        self.assertNotIn('ONE &', dashboard.html_to_text(items[1]['body']))
        self.assertTrue(all(dashboard.html_images(row['body']) == () for row in items))
        self.assertTrue(all('image' not in row and 'images' not in row for row in items))

    def test_known_original_links_only_and_query_parameters_are_not_identity(self) -> None:
        valid = '/en/blog/kimi-k3/?utm_source=index#research'
        self.assertEqual(lab_sources.publication_url('kimi-research', valid), 'https://www.kimi.com/en/blog/kimi-k3')
        cases = ('https://github.com/other-owner/repo', 'https://huggingface.co/other-owner/model',
                 'https://www.kimi.com.evil/en/blog/a', 'https://user@www.kimi.com/en/blog/a',
                 'https://www.kimi.com:443/en/blog/a', 'http://www.kimi.com/en/blog/a',
                 '/en/blog/../private', '/en/blog/%2e%2e', '/en/blog/..', '/en/blog',
                 'javascript:alert(1)', '/en/blog/a\x1b', '/en/blog/white space',
                 'https://github.com/MoonshotAI/repo/tree/main')
        for href in cases:
            with self.subTest(href=href):
                self.assertEqual(lab_sources.publication_url('kimi-research', href), '')
        self.assertEqual(lab_sources.publication_url('cohere-blog', 'https://evil.invalid/blog/a'), '')
        self.assertEqual(lab_sources.publication_url('minimax-news', '/blog/a'), '')

    def test_metadata_type_length_and_record_bounds_fail_the_entire_snapshot(self) -> None:
        cases = [{'id': '.'}, {'id': '..'}, {'id': 'a' * 129}, {'title': 'a' * 2001},
                 {'title': ' \x1b '}, {'description': False}, {'description': 'a' * 4001},
                 {'href': None}, {'date': 'bad'}]
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('kimi-research', kimi_payload(kimi_record('valid'), kimi_record('invalid', **changes)))
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            feed_sources.parse_index('kimi-research', kimi_payload(*(kimi_record(f'id-{i}') for i in range(201))))

    def test_malformed_tail_is_validated_even_beyond_display_limit(self) -> None:
        records = [kimi_record(f'id-{i}') for i in range(101)]
        self.assertEqual(len(feed_sources.parse_index('kimi-research', kimi_payload(*records))), 100)
        records[-1]['title'] = None
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            feed_sources.parse_index('kimi-research', kimi_payload(*records))

    def test_identical_card_duplicates_collapse_but_conflicting_identities_fail(self) -> None:
        own = kimi_record()
        self.assertEqual(len(feed_sources.parse_index('kimi-research', kimi_payload(own, own))), 1)
        for altered in ({**own, 'title': 'Conflicting title'}, {**own, 'id': 'other-id'}):
            with self.subTest(altered=altered), self.assertRaisesRegex(ValueError, 'conflicting'):
                feed_sources.parse_index('kimi-research', kimi_payload(own, altered))

    def test_kimi_wrong_locale_or_missing_collection_is_a_visible_failure(self) -> None:
        for payload in (flight({'articleList': {'items': [kimi_record()]}, 'langPrefix': '/zh'}),
                        flight({'articleList': {'items': []}, 'langPrefix': '/en'}),
                        flight({'articleList': {'items': ['bad']}, 'langPrefix': '/en'}),
                        flight({'articleList': [], 'langPrefix': '/en'})):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('kimi-research', payload)

    def test_cohere_latest_featured_and_carousel_cards_are_not_lost_to_browse_list(self) -> None:
        older = cohere_record('older', date='2026-10-05', title='BROWSE_POST')
        latest = cohere_record('latest', date='2026-10-09T10:00:00Z', title='LATEST_FEATURED')
        carousel = cohere_record('carousel', date='2026-10-08', title='CAROUSEL_POST')
        nav = {'_type': 'blogPost', '_id': 'nav', 'title': 'NAV_MUST_NOT_RENDER',
               'slug': {'current': 'blog/nav'}, 'date': '2026-10-11'}
        payload = flight(cohere_browse(older), {'post': latest, 'imageSize': 'large'}, nav,
                         {'_type': 'web3BlogPostsCarouselSection', 'blogPosts': [carousel]})
        items = feed_sources.parse_index('cohere-blog', payload)
        self.assertEqual([row['title'] for row in items], ['LATEST_FEATURED', 'CAROUSEL_POST', 'BROWSE_POST'])
        self.assertEqual(items[-1]['published'], '2026-10-05')
        self.assertNotIn('ARTICLE_BODY_IS_NOT_DOWNLOADED', json.dumps(items))

    def test_cohere_legacy_metadata_is_supported_but_link_only_refs_are_not_fetched(self) -> None:
        legacy = {'id': 'legacy-id', 'slug': 'model-vault', 'title': 'LEGACY_OWN_TITLE',
                  'published_at': '2026-10-08T12:00:00Z', 'tags': [{'name': 'Product Launch'}],
                  'custom_excerpt': None, 'excerpt': 'LEGACY_OWN_BODY'}
        link_only = {'_type': 'ghostBlogPost', 'blogUrl': '/blog/reference-only'}
        payload = flight(cohere_browse(cohere_record(subtitle=None), legacy),
                         {'_type': 'web3BlogPostsCarouselSection', 'blogPosts': [link_only]})
        fetch = mock.Mock(side_effect=lambda url: payload if url == lab_sources.LAB_URLS['cohere-blog'] else cohere_products(payload))
        items = feed_sources.load_index('cohere-blog', fetch)
        self.assertEqual([call.args[0] for call in fetch.call_args_list],
                         [lab_sources.LAB_URLS['cohere-blog'], feed_sources.COHERE_PRODUCTS_URL])
        self.assertEqual(len(items), 2)
        self.assertIn('no article text', items[0]['body'])
        self.assertIn('LEGACY_OWN_BODY', items[1]['body'])

    def test_cohere_incomplete_or_changed_pagination_cannot_claim_a_good_snapshot(self) -> None:
        node = cohere_browse(cohere_record())
        for changes in ({'page': 2}, {'limit': 2}, {'total': 0}, {'pages': 2}, {'next': None},
                        {'prev': 1}, {'page': True}, {'total': '3'}):
            changed = {**node, 'pagination': {**node['pagination'], **changes}}
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'pagination'):
                feed_sources.parse_index('cohere-blog', flight(changed))
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            feed_sources.parse_index('cohere-blog', flight({'post': cohere_record(), 'imageSize': 'large'}))

    def test_cohere_nullable_text_is_not_a_way_to_accept_invalid_false_values(self) -> None:
        for value in (False, 0, [], {}):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('cohere-blog', flight(cohere_browse(cohere_record(subtitle=value))))
        legacy = {'id': 'legacy', 'slug': 'legacy', 'title': 'Legacy', 'published_at': '2026-10-09T00:00:00Z',
                  'custom_excerpt': [], 'excerpt': 'fallback', 'tags': []}
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            feed_sources.parse_index('cohere-blog', flight(cohere_browse(legacy)))

    def test_cohere_malformed_tags_slugs_featured_or_legacy_refs_fail_visibly(self) -> None:
        records = [cohere_record(slug={'current': 'not-blog/a'}), cohere_record(tagReferences=None),
                   cohere_record(tagReferences=[{'tag': ['good', False]}]),
                   cohere_record(tagReferences=[{'tag': []}]), cohere_record(tagReferences=[{}])]
        for row in records:
            with self.subTest(record=row), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('cohere-blog', flight(cohere_browse(row)))
        for extra in ({'post': None, 'imageSize': 'large'},
                      {'_type': 'web3BlogPostsCarouselSection', 'blogPosts': [
                          {'_type': 'ghostBlogPost', 'blogUrl': 'https://evil.invalid/blog/a'}]}):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('cohere-blog', flight(cohere_browse(cohere_record()), extra))

    def test_minimax_millisecond_and_iso_dates_use_page_count_not_archive_total(self) -> None:
        records = [minimax_record(), minimax_record('older', publishDate='2026-05-22T06:00:00+00:00',
                                                  summary='', tags=[])]
        items = feed_sources.parse_index('minimax-news', minimax_payload(*records))
        self.assertEqual(items[0]['published'], '2026-08-26T11:36:00+00:00')
        self.assertEqual(items[1]['published'], '2026-05-22T06:00:00+00:00')
        self.assertIn('no article text', items[1]['body'])
        self.assertEqual(json.loads(items[0]['categories']), ['Financial Results'])
        self.assertNotIn('ARTICLE_BODY', json.dumps(items))
        self.assertNotIn('never-fetch', json.dumps(items))

    def test_minimax_malformed_widget_or_units_fail_instead_of_silently_dropping_rows(self) -> None:
        for changes in ({'page': 2}, {'page': True}, {'total': 99}, {'total': True},
                        {'hasMore': 'true'}, {'data': []}, {'data': ['bad']}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('minimax-news', minimax_payload(minimax_record(), **changes))
        for date in (1787744160, 1787744160000000, True, False, None, '2026-08-26T11:36:00'):
            with self.subTest(date=date), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('minimax-news', minimax_payload(minimax_record(publishDate=date)))

    def test_minimax_missing_optional_summary_and_tags_do_not_invent_context(self) -> None:
        row = minimax_record()
        del row['summary'], row['tags']
        item = feed_sources.parse_index('minimax-news', minimax_payload(row))[0]
        self.assertIn('no article text', item['body'])
        self.assertNotIn('categories', item)
        for changes in ({'slug': '../a'}, {'slug': 'a/b'}, {'newsId': None}, {'summary': 0},
                        {'tags': [False]}, {'tags': ['a'] * 33}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('minimax-news', minimax_payload(minimax_record(**changes)))

    def test_empty_login_script_only_invalid_utf8_and_oversize_responses_fail(self) -> None:
        for provider in lab_sources.LAB_URLS:
            for payload in (b'<html>Login challenge</html>', b'{}', b'[]', b'\xff',
                            b'<script>self.__next_f.push(not_json)</script>'):
                with self.subTest(provider=provider, payload=payload), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                    feed_sources.parse_index(provider, payload)
            with self.subTest(provider=provider), mock.patch.object(feed_sources, 'MAX_INDEX_BYTES', 3), \
                 self.assertRaisesRegex(ValueError, '2 MiB'):
                feed_sources.parse_index(provider, b'too long')


class LabSourceIntegrationTests(unittest.TestCase):
    def test_shared_config_uses_fixed_endpoints_and_fifteen_minute_polling(self) -> None:
        sources = {row['id']: row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))}
        for provider, url in lab_sources.LAB_URLS.items():
            with self.subTest(provider=provider):
                self.assertEqual(sources[provider]['type'], 'index')
                self.assertEqual(sources[provider]['provider'], provider)
                self.assertEqual(sources[provider]['url'], url)
                self.assertEqual(dashboard.refresh_interval(sources[provider]), 900)

    def test_each_source_uses_only_its_bounded_metadata_indexes_and_no_article_fetch(self) -> None:
        for provider, payload in fixtures().items():
            def data(url, **options):
                return cohere_products(payload) if url == feed_sources.COHERE_PRODUCTS_URL else payload
            with self.subTest(provider=provider), mock.patch.object(dashboard, 'fetch_url', side_effect=data) as fetch:
                items = dashboard.source_items(source(provider))
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]['source'], source(provider)['title'])
                expected = [lab_sources.LAB_URLS[provider]] + ([feed_sources.COHERE_PRODUCTS_URL] if provider == 'cohere-blog' else [])
                self.assertEqual([call.args[0] for call in fetch.call_args_list], expected)
                self.assertTrue(all(call.kwargs['max_bytes'] == 2 * 1024 * 1024 for call in fetch.call_args_list))

    def test_publisher_identity_preserves_read_save_flags_after_title_and_link_correction(self) -> None:
        for provider, payload in fixtures().items():
            with self.subTest(provider=provider), contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                initial = feed_sources.parse_index(provider, payload)[0]
                dashboard.cache_items(connection, provider, [initial], retain_days=30)
                cached = dashboard.cached_items(connection, provider)[0]
                dashboard.set_item_flag(connection, provider, cached, 'read', True)
                dashboard.set_item_flag(connection, provider, cached, 'saved', True)
                changed = {**initial, 'title': 'Corrected title', 'url': initial['url'] + '-corrected', 'body': 'CORRECTED_OWN_BODY'}
                self.assertEqual(dashboard.item_id(provider, initial), dashboard.item_id(provider, changed))
                dashboard.cache_items(connection, provider, [changed], retain_days=30)
                rows = dashboard.cached_items(connection, provider)
                self.assertEqual(len(rows), 1)
                self.assertEqual((rows[0]['_read'], rows[0]['_saved']), ('1', '1'))
                self.assertEqual(rows[0]['body'], 'CORRECTED_OWN_BODY')

    def test_failed_refresh_keeps_committed_rows_flags_and_http_validators(self) -> None:
        for provider, payload in fixtures().items():
            current = source(provider)
            url = current['url']
            with self.subTest(provider=provider), contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                with requests(*metadata_responses(provider, payload, ETag='"good"')):
                    first = dashboard.refresh_source(current)
                dashboard.cache_items(connection, provider, first.items, retain_days=30, http_state=first)
                item = dashboard.cached_items(connection, provider)[0]
                dashboard.set_item_flag(connection, provider, item, 'read', True)
                dashboard.set_item_flag(connection, provider, item, 'saved', True)
                before = connection.execute('SELECT * FROM items').fetchall()
                old_state = connection.execute('SELECT * FROM source_state').fetchall()
                with requests(response(b'<html>Challenge</html>', url=url, ETag='"broken"')), \
                     self.assertRaisesRegex(ValueError, 'keeping cached content'):
                    dashboard.refresh_source(current)
                self.assertEqual(connection.execute('SELECT * FROM items').fetchall(), before)
                self.assertEqual(connection.execute('SELECT * FROM source_state').fetchall(), old_state)
                dashboard.record_source_error(connection, provider, 'fixture parser failure')
                dashboard.load_source_state(connection, current)
                self.assertEqual(current['_etag'], '' if provider == 'cohere-blog' else '"good"')
                self.assertIn('failure', current['_error'])

    def test_only_single_index_validators_can_skip_parsing_and_other_polls_remain_full(self) -> None:
        for provider, payload in fixtures().items():
            current = source(provider)
            state = {'request_key': dashboard.source_request_key(current), 'etag': '"good"',
                     'cache_available': '1', 'content_at': str(time.time())}
            unchanged = urllib.error.HTTPError(current['url'], 304, 'Not Modified', headers(), io.BytesIO())
            with self.subTest(provider=provider), requests(unchanged), \
                 mock.patch.object(feed_sources, 'parse_index', side_effect=AssertionError('304 was parsed')) as parse:
                if provider == 'cohere-blog':
                    with self.assertRaisesRegex(ValueError, '304'):
                        dashboard.refresh_source(current, state)
                else:
                    update = dashboard.refresh_source(current, state)
                    self.assertIsNone(update.items)
                parse.assert_not_called()
            with requests(*metadata_responses(provider, payload), *metadata_responses(provider, payload)) as opener:
                first = dashboard.refresh_source(current)
                state.update(etag=first.etag, last_modified=first.last_modified, request_key=first.request_key)
                second = dashboard.refresh_source(current, state)
                self.assertEqual(first.items, second.items)
                self.assertEqual(opener.open.call_count, 4 if provider == 'cohere-blog' else 2)
                self.assertTrue(all(call.args[0].get_header('If-none-match') is None for call in opener.open.call_args_list))

    def test_background_refresh_failure_uses_existing_backoff_and_index_health_boundary(self) -> None:
        sources = [source(provider) for provider in lab_sources.LAB_URLS]
        schedule = dashboard.RefreshSchedule(sources, now=0)
        worker = mock.Mock()
        worker.submit.return_value = True
        self.assertEqual(schedule.submit_due(worker, now=0), len(sources))
        for row in sources:
            schedule.finished(row['id'], 'fixture changed schema', now=0)
            self.assertEqual(schedule.next_due[row['id']], 60)
            health = dashboard.source_health_item({**row, '_items': []}, 100)
            self.assertIn('not a stable RSS/API contract', health['body'])

    def test_real_curses_metadata_refresh_and_failed_retry_keep_history_and_flags(self) -> None:
        for provider, payload in fixtures().items():
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as directory:
                if provider == 'kimi-research':
                    payload = kimi_payload(kimi_record(title='LIVE_LAB_RESULT'))
                elif provider == 'cohere-blog':
                    payload = flight(cohere_browse(cohere_record(title='LIVE_LAB_RESULT')))
                else:
                    payload = minimax_payload(minimax_record(title='LIVE_LAB_RESULT'))
                config, cache = Path(directory) / 'dashboard.toml', Path(directory) / 'cache.sqlite3'
                config.write_text(f'[[sources]]\nid="{provider}"\ntitle="LAB_FIXTURE"\ntype="index"\nprovider="{provider}"\n')
                with contextlib.closing(dashboard.open_cache(cache)) as connection:
                    dashboard.cache_items(connection, provider, [{'title': 'SAVED_OLDER_LAB_NOTICE',
                                          'url': 'https://fixture.invalid/older', 'body': 'OLDER_OWN_BODY'}], retain_days=30)
                    item = dashboard.cached_items(connection, provider)[0]
                    dashboard.set_item_flag(connection, provider, item, 'saved', True)
                bootstrap = ('import dashboard\ncalls=0\n'
                             'def fetch(*args, **kwargs):\n    global calls\n    calls+=1\n'
                             f'    if calls > {2 if provider == "cohere-blog" else 1}: return b"<html>Challenge</html>"\n'
                             f'    return {cohere_products(payload)!r} if args[0] == {feed_sources.COHERE_PRODUCTS_URL!r} else {payload!r}\n'
                             'dashboard.fetch_url=fetch\ndashboard.main()\n')
                with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                    terminal.read_until(b'LAB_FIXTURE')
                    terminal.output.clear()
                    terminal.select_source(provider)
                    terminal.write(b'\t')
                    terminal.read_until(b'LIVE_LAB_RESULT')
                    terminal.output.clear()
                    terminal.write(b'r')
                    terminal.read_until(b'keeping cached content')
                    terminal.write(b'q')
                    self.assertEqual(terminal.wait(), 0)
                with contextlib.closing(dashboard.open_cache(cache)) as connection:
                    rows = dashboard.cached_items(connection, provider)
                    saved = next(row for row in rows if row['title'] == 'SAVED_OLDER_LAB_NOTICE')
                    self.assertEqual(saved['_saved'], '1')
                    self.assertEqual(len(rows), 2)
                    current = source(provider)
                    dashboard.load_source_state(connection, current)
                    self.assertIn('keeping cached content', current['_error'])


if __name__ == '__main__':
    unittest.main()
