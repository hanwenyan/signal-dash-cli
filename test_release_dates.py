"""Date-only release notes and upgrades from the former midnight representation."""
import contextlib
from datetime import datetime, timezone
import json
import unittest
from unittest import mock

import dashboard
import date_rules
import feed_sources
import queue_store
import release_sources
from item_store import BodyStore
from test_api_archives import source
from test_http_cache import requests, response
from test_release_sources import gemini_page, grok_page


CASES = (
    ('gemini-api', gemini_page, '2026-10-08'),
    ('grok-api', grok_page, '2026-10-02'),
)


class ReleaseDateTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_calendar_headings_remain_days_not_invented_instants(self):
        for provider, fixture, day in CASES:
            with self.subTest(provider=provider):
                rows = release_sources.parse_notes(provider, fixture())
                self.assertTrue(all(date_rules.day_only(row['published']) for row in rows))
                self.assertEqual(rows[0]['published'], day)
                same_day = datetime.fromisoformat(day + 'T16:00:00+00:00')
                self.assertEqual(dashboard.relative_timestamp(rows[0]['published'], same_day), 'now')
                next_day = datetime.fromtimestamp(same_day.timestamp() + 86400, timezone.utc)
                self.assertEqual(dashboard.relative_timestamp(rows[0]['published'], next_day), '1d')

    def test_today_reader_and_sql_queue_include_the_overlapping_publisher_day(self):
        for provider, fixture, day in CASES:
            with self.subTest(provider=provider), \
                    contextlib.closing(dashboard.open_cache(':memory:')) as connection, \
                    contextlib.closing(BodyStore(connection)) as bodies:
                config = source(provider)
                rows = release_sources.parse_notes(provider, fixture())
                dashboard.cache_items(connection, provider, rows)
                configured = {**config, '_items': dashboard.cached_items(connection, provider)}
                first = rows[0]['id']
                beginning = date_rules.seconds(day)
                with mock.patch.object(queue_store.time, 'time', return_value=beginning):
                    store = dashboard.make_queue_store(connection, [config], bodies)
                with contextlib.closing(store):
                    for now, included in ((beginning + 40 * 3600, True),
                                          (beginning + 48 * 3600 - .001, True),
                                          (beginning + 48 * 3600, False)):
                        with self.subTest(now=now):
                            store.tick(now)
                            actual = list(store.rows(view='today'))
                            expected = dashboard.view_items('today', [configured], now)
                            self.assertEqual({row['id'] for row in actual}, {row['id'] for row in expected})
                            self.assertEqual(first in {row['id'] for row in actual}, included)
                            self.assertEqual(store.counts(), store._count_values())

    def test_first_refresh_upgrades_old_dates_without_losing_identity_or_flags(self):
        original_date = release_sources._date
        for provider, fixture, day in CASES:
            with self.subTest(provider=provider), \
                    contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                config = source(provider)
                payload = fixture()
                with mock.patch.dict(feed_sources.INDEX_ARCHIVE_VERSIONS, {provider: '1'}), \
                        mock.patch.object(release_sources, '_date',
                                          side_effect=lambda match, year=None:
                                          original_date(match, year)[:10] + 'T00:00:00+00:00'), \
                        requests(response(payload, url=config['url'])):
                    legacy = dashboard.refresh_source(config)
                dashboard.cache_items(connection, provider, legacy.items, http_state=legacy)
                cached = dashboard.cached_items(connection, provider)[0]
                identity = cached['_item_id']
                for flag in ('read', 'saved', 'hidden'):
                    dashboard.set_item_flag(connection, provider, cached, flag, True)
                dashboard.load_source_state(connection, config)
                state = {field: config.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}
                # The old validator must not preserve its synthetic midnight dates.
                state.update(etag='"legacy"', last_modified='Thu, 08 Oct 2026 00:00:00 GMT')
                with requests(response(payload, url=config['url'])) as opener:
                    fresh = dashboard.refresh_prepared_source(config, state)
                self.assertNotEqual(fresh.attempt_key, legacy.attempt_key)
                self.assertIsNotNone(fresh.items)
                request = opener.open.call_args.args[0]
                self.assertIsNone(request.get_header('If-none-match'))
                self.assertIsNone(request.get_header('If-modified-since'))
                dashboard.commit_source_refresh(connection, config, fresh)
                data, read, saved, hidden = connection.execute(
                    'SELECT data,read,saved,hidden FROM items WHERE source_id=? AND item_id=?',
                    (provider, identity)).fetchone()
                record = json.loads(data)
                self.assertEqual(record['published'], day)
                self.assertEqual((read, saved, hidden), (1, 1, 1))
                self.assertEqual(record['id'], cached['id'])
                self.assertEqual(record['_note_digest'], cached['_note_digest'])
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], len(legacy.items))
                dashboard.load_source_state(connection, config)
                self.assertEqual(config['_newest_published'], day)

    def test_precision_upgrade_does_not_invalidate_unrelated_release_formats(self):
        self.assertEqual(feed_sources.INDEX_ARCHIVE_VERSIONS['zai-api'], '1')
        for provider in ('openai-api', 'mistral-api', 'deepseek-api'):
            self.assertNotIn(provider, feed_sources.INDEX_ARCHIVE_VERSIONS)

    def test_upgrading_a_snapshot_updates_an_already_open_today_queue_and_counts(self):
        for provider, fixture, day in CASES:
            for unrelated_count in (0, 20):
                with self.subTest(provider=provider, unrelated_count=unrelated_count), \
                        contextlib.closing(dashboard.open_cache(':memory:')) as connection, \
                        contextlib.closing(BodyStore(connection)) as bodies:
                    config = source(provider)
                    fresh = release_sources.parse_notes(provider, fixture())
                    legacy = [{**row, 'published': row['published'] + 'T00:00:00+00:00'} for row in fresh]
                    dashboard.cache_items(connection, provider, legacy)
                    sources = [config]
                    if unrelated_count:
                        sources.append({'id': 'other', 'type': 'rss', 'title': 'Other'})
                        dashboard.cache_items(connection, 'other', [
                            {'id': str(index), 'title': f'OTHER_{index}', 'published': '2026-09-01'}
                            for index in range(unrelated_count)])
                    now = date_rules.seconds(day) + 40 * 3600
                    with mock.patch.object(queue_store.time, 'time', return_value=now):
                        store = dashboard.make_queue_store(connection, sources, bodies)
                    with contextlib.closing(store):
                        today = store.rows(view='today')
                        self.assertEqual(len(today), 0)
                        store.counts()  # Warm the badge cache before the source changes.
                        prepared = dashboard.prepare_cache_items(provider, fresh)
                        snapshot = store.source_snapshot(provider, prepared)
                        # Exercise both the whole-source recount and small-source delta.
                        self.assertEqual(snapshot is None, unrelated_count == 0)
                        dashboard.cache_items(connection, provider, prepared)
                        store.source_changed(snapshot)
                        self.assertIn(fresh[0]['id'], {row['id'] for row in today})
                        self.assertEqual(store.counts(), store._count_values())


if __name__ == '__main__':
    unittest.main()
