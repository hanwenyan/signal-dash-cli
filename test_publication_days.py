"""Publication days must not become announcement hours or new item identities."""
import contextlib
from datetime import datetime, timezone
import json
import unittest
from unittest import mock

import dashboard
import date_rules
import feed_sources
import queue_store
from item_store import BodyStore
from test_feed_sources import flight_script, publication
from test_http_cache import requests, response


DAY = '2026-10-07'
START = date_rules.seconds(DAY)
PROVIDERS = ('anthropic-news', 'anthropic-engineering')


def source(provider='anthropic-news'):
    return {'id': provider, 'title': 'Official publications', 'type': 'index',
            'provider': provider, 'url': feed_sources.index_url(provider), 'group': 'AI labs & APIs'}


def card(title, slug, day=DAY, *, provider='anthropic-news', attribute=True):
    prefix = '/news/' if provider == 'anthropic-news' else '/engineering/'
    when = f'<time datetime="{day}">Publisher date</time>' if attribute else f'<time>{day}</time>'
    # The date is a sibling, not part of the clickable headline.
    return (f'<section><a href="{prefix}{slug}"><h3>{title}</h3>'
            f'<p class="Card__summary">OWN_{slug}_END</p></a>{when}</section>')


def payload(provider='anthropic-news'):
    return ('<main>' + ''.join(card('DAY_' + str(index), 'day-' + str(index), provider=provider)
                              for index in range(3)) + '</main>').encode()


class PublicationDayTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_visible_attributes_calendar_text_and_cms_keep_day_precision(self):
        for provider in PROVIDERS:
            kind = 'post' if provider == 'anthropic-news' else 'engineeringArticle'
            for value, attribute in ((DAY, True), ('Oct 7, 2026', False), ('October 7, 2026', False)):
                with self.subTest(provider=provider, value=value):
                    html = card('VISIBLE_DAY', 'visible', value, provider=provider, attribute=attribute)
                    html += flight_script([publication('CMS_DAY', 'cms', DAY, kind)])
                    items = feed_sources.parse_index(provider, html.encode())
                    self.assertEqual(len(items), 2)
                    self.assertEqual({row['published'] for row in items}, {DAY})
                    self.assertTrue(all(date_rules.day_only(row['published']) for row in items))
                    same_day = datetime(2026, 10, 7, 23, tzinfo=timezone.utc)
                    self.assertEqual(dashboard.relative_timestamp(items[0]['published'], same_day), 'now')

    def test_real_offsets_and_explicit_midnight_keep_instant_precision(self):
        for provider in PROVIDERS:
            kind = 'post' if provider == 'anthropic-news' else 'engineeringArticle'
            for supplied, expected in ((DAY + 'T01:30:00+02:00', '2026-10-06T23:30:00+00:00'),
                                       (DAY + 'T00:00:00Z', DAY + 'T00:00:00+00:00'),
                                       (DAY + 'T13:12:11.123Z', DAY + 'T13:12:11.123000+00:00')):
                with self.subTest(provider=provider, supplied=supplied):
                    html = card('VISIBLE_INSTANT', 'visible', supplied, provider=provider)
                    html += flight_script([publication('CMS_INSTANT', 'cms', supplied, kind)])
                    items = feed_sources.parse_index(provider, html.encode())
                    self.assertEqual({row['published'] for row in items}, {expected})
                    self.assertTrue(all(not date_rules.day_only(row['published']) for row in items))

    def test_cms_timestamp_overrides_display_day_without_changing_the_landing_url(self):
        html = ('<a href="/claude-test"><h3>LANDING_MODEL</h3><time>' + DAY + '</time></a>' +
                flight_script([publication('LANDING_MODEL', 'test', DAY + 'T16:00:00Z')]))
        item, = feed_sources.parse_index('anthropic-news', html.encode())
        self.assertEqual(item['published'], DAY + 'T16:00:00+00:00')
        self.assertEqual(item['url'], 'https://www.anthropic.com/claude-test')

    def test_unknown_invalid_and_undated_cards_do_not_borrow_another_cards_day(self):
        html = card('KNOWN', 'known') + card('UNKNOWN', 'unknown', 'not-a-date')
        html += card('INVALID', 'invalid', '2026-02-30')
        html += '<section><a href="/news/undated"><h3>UNDATED</h3></a></section>'
        items = {row['title']: row for row in feed_sources.parse_index('anthropic-news', html.encode())}
        self.assertEqual({key: row['published'] for key, row in items.items()},
                         {'KNOWN': DAY, 'UNKNOWN': '', 'INVALID': '', 'UNDATED': ''})

    def test_today_sql_and_list_keep_overlapping_days_but_not_real_midnight(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider), \
                    contextlib.closing(dashboard.open_cache(':memory:')) as connection, \
                    contextlib.closing(BodyStore(connection)) as bodies:
                config = source(provider)
                html = payload(provider) + card('REAL_MIDNIGHT', 'clock', DAY + 'T00:00:00Z', provider=provider).encode()
                items = feed_sources.parse_index(provider, html)
                dashboard.cache_items(connection, provider, items)
                configured = {**config, '_items': dashboard.cached_items(connection, provider)}
                with mock.patch.object(queue_store.time, 'time', return_value=START):
                    store = dashboard.make_queue_store(connection, [config], bodies)
                with contextlib.closing(store):
                    for age, days, instants in ((24 * 3600, 3, 1), (40 * 3600, 3, 0),
                                                (48 * 3600 - .001, 3, 0), (48 * 3600, 0, 0)):
                        with self.subTest(age=age):
                            store.tick(START + age)
                            actual = list(store.rows(view='today'))
                            expected = dashboard.view_items('today', [configured], START + age)
                            self.assertEqual({row['title'] for row in actual}, {row['title'] for row in expected})
                            self.assertEqual(sum(row['title'].startswith('DAY_') for row in actual), days)
                            self.assertEqual(sum(row['title'] == 'REAL_MIDNIGHT' for row in actual), instants)
                            self.assertEqual(store.counts(), store._count_values())
                    self.assertEqual(bodies.cache_stats()['misses'], 0)

    def test_refresh_replaces_old_midnights_without_duplicates_or_flag_changes(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider), \
                    contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                config, html = source(provider), payload(provider)
                previous_versions = {key: value for key, value in feed_sources.INDEX_ARCHIVE_VERSIONS.items()
                                     if key not in PROVIDERS}
                if provider == 'anthropic-news':
                    # These cards also predate the product index adapter. Use
                    # the same three items on both fixtures below.
                    extra = response(b'<a class="ResourceCard-module__x__card" href="/resources/articles/test">'
                                     b'<span class="ResourceCard-module__x__meta">Oct 7, 2026</span>'
                                     b'<h3>Product fixture</h3></a>', url=feed_sources.CLAUDE_UPDATES_URL)
                    extra_after = response(extra.getvalue(), url=feed_sources.CLAUDE_UPDATES_URL)
                    prior_extra, next_extra = (extra,), (extra_after,)
                else:
                    prior_extra = next_extra = ()
                with mock.patch.object(feed_sources, 'INDEX_ARCHIVE_VERSIONS', previous_versions), \
                        mock.patch.object(feed_sources._IndexParser, '_date', side_effect=feed_sources.date_value), \
                        requests(response(html, url=config['url'], ETag='"old"'), *prior_extra):
                    legacy = dashboard.refresh_source(config)
                self.assertEqual({row['published'] for row in legacy.items}, {DAY + 'T00:00:00+00:00'})
                dashboard.commit_source_refresh(connection, config, legacy)
                old = dashboard.cached_items(connection, provider)
                for item, flag in zip(old, ('read', 'saved', 'hidden')):
                    dashboard.set_item_flag(connection, provider, item, flag, True)
                flags = connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall()
                dashboard.load_source_state(connection, config)
                state = {field: config.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}
                state['last_modified'] = 'Wed, 07 Oct 2026 00:00:00 GMT'
                with requests(response(html, url=config['url'], ETag='"new"'), *next_extra) as opener:
                    update = dashboard.refresh_prepared_source(config, state)
                self.assertNotEqual(update.attempt_key, legacy.attempt_key)
                self.assertEqual(opener.open.call_count, 1 + len(next_extra))
                request = opener.open.call_args_list[0].args[0]
                self.assertIsNone(request.get_header('If-none-match'))
                self.assertIsNone(request.get_header('If-modified-since'))
                dashboard.commit_source_refresh(connection, config, update)
                self.assertEqual(connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall(), flags)
                stored = connection.execute('SELECT data FROM items').fetchall()
                self.assertEqual(len(stored), 3 + len(next_extra))
                self.assertEqual({json.loads(row[0])['published'] for row in stored}, {DAY})
                self.assertEqual({dashboard.item_id(provider, item) for item in old}, {row[0] for row in flags})
                self.assertTrue(all('_feed_title_key' not in json.loads(row[0]) for row in stored))

    def test_already_open_today_updates_counts_on_both_small_delta_and_full_recount_paths(self):
        for unrelated in (0, 20):
            with self.subTest(unrelated=unrelated), \
                    contextlib.closing(dashboard.open_cache(':memory:')) as connection, \
                    contextlib.closing(BodyStore(connection)) as bodies:
                config = source()
                fresh = feed_sources.parse_index('anthropic-news', payload())
                legacy = [{**item, 'published': DAY + 'T00:00:00+00:00'} for item in fresh]
                self.assertEqual([dashboard.item_id(config['id'], item) for item in fresh],
                                 [dashboard.item_id(config['id'], item) for item in legacy])
                dashboard.cache_items(connection, config['id'], legacy)
                sources = [config]
                if unrelated:
                    sources.append({'id': 'other', 'title': 'Other', 'type': 'rss'})
                    dashboard.cache_items(connection, 'other', [
                        {'title': f'OLDER_{index}', 'published': '2026-09-01'} for index in range(unrelated)])
                with mock.patch.object(queue_store.time, 'time', return_value=START + 40 * 3600):
                    store = dashboard.make_queue_store(connection, sources, bodies)
                with contextlib.closing(store):
                    today = store.rows(view='today')
                    self.assertEqual(len(today), 0)
                    store.counts()
                    prepared = dashboard.prepare_cache_items(config['id'], fresh)
                    snapshot = store.source_snapshot(config['id'], prepared)
                    self.assertEqual(snapshot is None, unrelated == 0)
                    dashboard.cache_items(connection, config['id'], prepared)
                    store.source_changed(snapshot)
                    self.assertEqual({row['title'] for row in today}, {'DAY_0', 'DAY_1', 'DAY_2'})
                    self.assertEqual(store.counts(), store._count_values())
                    self.assertEqual(bodies.cache_stats()['misses'], 0)

    def test_only_anthropic_index_validators_need_one_reparse(self):
        configs = [source(provider) for provider in feed_sources.INDEX_URLS]
        configs.append({'id': 'rss', 'type': 'rss', 'url': 'https://fixture.invalid/feed'})
        versions = {key: value for key, value in feed_sources.INDEX_ARCHIVE_VERSIONS.items() if key not in PROVIDERS}
        with mock.patch.object(feed_sources, 'INDEX_ARCHIVE_VERSIONS', versions):
            before = [dashboard.source_request_key(config) for config in configs]
        changed = [config['id'] for config, old in zip(configs, before)
                   if old != dashboard.source_request_key(config)]
        self.assertEqual(set(changed), set(PROVIDERS))


if __name__ == '__main__':
    unittest.main()
