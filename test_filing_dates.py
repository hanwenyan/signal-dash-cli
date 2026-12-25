"""SEC acceptance instants versus filing-only calendar days and cache upgrades."""
import contextlib
from datetime import datetime, timezone
import json
import unittest
from unittest import mock

import dashboard
import date_rules
import finance_sources
import queue_store
from item_store import BodyStore
from test_finance_sources import CIK, CONTACT, payload, record, source, submissions
from test_http_cache import requests, response


DAY = '2026-10-09'
START = datetime(2026, 10, 9, tzinfo=timezone.utc).timestamp()


class FilingDateTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def config(self):
        return {**source(), '_sec_contact': CONTACT}

    def test_missing_unusable_or_absent_acceptance_time_preserves_the_filing_day(self):
        cases = [payload(record(acceptanceDateTime=value))
                 for value in ('', None, 7, 'not a timestamp', DAY + 'T20:15:00')]
        missing = submissions()
        del missing['filings']['recent']['acceptanceDateTime']
        cases.append(json.dumps(missing).encode())
        for data in cases:
            with self.subTest(data=data[:50]):
                row = finance_sources.parse_submissions(CIK, data)[0]
                self.assertEqual(row['published'], DAY)
                self.assertEqual(row['_sec_date_kind'], 'filed')
                self.assertIn('Acceptance time unavailable', row['body'])
                self.assertNotIn('SEC accepted:', row['body'])
                moment = datetime.fromtimestamp(START + 16*3600, timezone.utc)
                self.assertEqual(dashboard.relative_timestamp(row['published'], moment), 'now')
                self.assertTrue(date_rules.in_today(row['published'], START, START + 16*3600))

    def test_supplied_acceptance_offsets_and_real_midnight_keep_exact_instant_semantics(self):
        for value, normalized in ((DAY + 'T00:00:00Z', DAY + 'T00:00:00+00:00'),
                                  (DAY + 'T20:15:00+01:00', DAY + 'T19:15:00+00:00')):
            with self.subTest(value=value):
                row = finance_sources.parse_submissions(CIK, payload(record(acceptanceDateTime=value)))[0]
                self.assertEqual((row['published'], row['_sec_date_kind']), (normalized, 'accepted'))
                self.assertFalse(date_rules.day_only(row['published']))
                self.assertIn('SEC accepted: ' + normalized, row['body'])
        midnight = finance_sources.parse_submissions(CIK, payload(record(acceptanceDateTime=DAY+'T00:00:00Z')))[0]
        self.assertFalse(date_rules.in_today(midnight['published'], START, START + 16*3600))

    def test_filing_only_day_is_visible_until_its_day_stops_overlapping_today(self):
        row = finance_sources.parse_submissions(CIK, payload(record(acceptanceDateTime='')))[0]
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection, \
                contextlib.closing(BodyStore(connection)) as bodies:
            config = self.config()
            dashboard.cache_items(connection, config['id'], [row])
            current = {**config, '_items': dashboard.cached_items(connection, config['id'])}
            with mock.patch.object(queue_store.time, 'time', return_value=START):
                store = dashboard.make_queue_store(connection, [config], bodies)
            with contextlib.closing(store):
                for moment, included in ((START+40*3600, True), (START+48*3600-.001, True),
                                         (START+48*3600, False)):
                    with self.subTest(moment=moment):
                        store.tick(moment)
                        self.assertEqual(bool(store.rows(view='today')), included)
                        self.assertEqual(bool(dashboard.view_items('today', [current], moment)), included)
                        self.assertEqual(store.counts(), store._count_values())

    def test_old_midnight_snapshots_are_reparsed_without_losing_accessions_or_flags(self):
        config, data = self.config(), payload(record(acceptanceDateTime=''))
        legacy_rows = finance_sources.parse_submissions(CIK, data)
        legacy_rows[0]['published'] = DAY + 'T00:00:00+00:00'
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with mock.patch.object(finance_sources, 'PARSER_VERSION', '2'), \
                    mock.patch.object(finance_sources, 'parse_submissions', return_value=legacy_rows), \
                    requests(response(data, url=config['url'], ETag='"old"')):
                old = dashboard.refresh_source(config)
            dashboard.cache_items(connection, config['id'], old.items, http_state=old)
            cached = dashboard.cached_items(connection, config['id'])[0]
            for flag in ('read', 'saved', 'hidden'):
                dashboard.set_item_flag(connection, config['id'], cached, flag, True)
            dashboard.load_source_state(connection, config)
            state = {field: config.get('_'+field, '') for field in dashboard.HTTP_STATE_FIELDS}
            with requests(response(data, url=config['url'])) as opener:
                update = dashboard.refresh_prepared_source(config, state)
            self.assertNotEqual(update.attempt_key, old.attempt_key)
            self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))
            self.assertIsNotNone(update.items)
            dashboard.commit_source_refresh(connection, config, update)
            stored, read, saved, hidden = connection.execute(
                'SELECT data,read,saved,hidden FROM items WHERE source_id=? AND item_id=?',
                (config['id'], cached['_item_id'])).fetchone()
            fresh = json.loads(stored)
            self.assertEqual(fresh['published'], DAY)
            self.assertEqual((read, saved, hidden), (1, 1, 1))
            self.assertEqual(fresh['id'], cached['id'])
            self.assertEqual(fresh['_sec_accession'], cached['_sec_accession'])
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 1)
            dashboard.load_source_state(connection, config)
            self.assertEqual(config['_newest_published'], DAY)

    def test_warm_today_queue_updates_after_precision_upgrade_and_other_sources_keep_request_identity(self):
        config = self.config()
        rss = {'id':'other', 'type':'rss', 'title':'Other', 'url':'https://fixture.invalid/rss'}
        before = dashboard.source_request_key(rss)
        with mock.patch.object(finance_sources, 'PARSER_VERSION', '2'):
            self.assertEqual(dashboard.source_request_key(rss), before)
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection, \
                contextlib.closing(BodyStore(connection)) as bodies:
            fresh = finance_sources.parse_submissions(CIK, payload(record(acceptanceDateTime='')))
            legacy = [{**fresh[0], 'published':DAY+'T00:00:00+00:00'}]
            dashboard.cache_items(connection, config['id'], legacy)
            dashboard.cache_items(connection, 'other', [
                {'title':f'OTHER_{index}', 'published':'2026-09-01'} for index in range(20)])
            with mock.patch.object(queue_store.time, 'time', return_value=START+40*3600):
                store = dashboard.make_queue_store(connection, [config,rss], bodies)
            with contextlib.closing(store):
                today = store.rows(view='today')
                self.assertEqual(len(today), 0)
                store.counts()
                prepared = dashboard.prepare_cache_items(config['id'], fresh)
                snapshot = store.source_snapshot(config['id'], prepared)
                self.assertIsNotNone(snapshot)
                dashboard.cache_items(connection, config['id'], prepared)
                store.source_changed(snapshot)
                self.assertEqual([row['id'] for row in today], [fresh[0]['id']])
                self.assertEqual(store.counts(), store._count_values())


if __name__ == '__main__':
    unittest.main()
