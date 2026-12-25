"""Unchanged metadata indexes reuse rows without weakening change detection."""
import contextlib
import copy
import json
import unittest
from unittest import mock

import item_cache
import dashboard
import feed_sources
from test_financial_reports import packet as reports, report
from test_feed_sources import PRODUCT_CARD
from test_index_completeness import GOOD
from test_investor_sources import fixtures as investor_fixture
from test_lab_sources import fixtures as lab_fixtures, cohere_products
from test_minimax_research import card, page


def cases():
    payloads = {
        'meta-ai': GOOD,
        'anthropic-news': GOOD.replace(b'/blog/', b'/news/'),
        'anthropic-engineering': GOOD.replace(b'/blog/', b'/engineering/'),
        **lab_fixtures(),
        'minimax-research': page(card()),
        'nvidia-results': reports(report()),
        **{provider: investor_fixture(provider) for provider in
           ('alphabet-investor', 'amazon-investor', 'oracle-investor')},
    }
    return [(dict(id=provider, title=provider + ' fixture', type='index',
                  provider=provider, url=feed_sources.index_url(provider)), payload)
            for provider, payload in payloads.items()]


class IndexSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.connection = self.enterContext(contextlib.closing(dashboard.open_cache(':memory:')))
        self.clock = self.enterContext(mock.patch.object(dashboard.time, 'time', return_value=1000))
        for name in ('load_gmail', 'materialize_image', 'materialize_video_thumbnail', 'fetch_url'):
            self.enterContext(mock.patch.object(dashboard, name, side_effect=AssertionError('unexpected external access')))

    def tearDown(self):
        dashboard.clear_content_caches()

    def refresh(self, source, payload, state=None, *, force=False, prepared=False):
        def fetch(row, url, headers=None, response_metadata=None):
            expected = {feed_sources.index_url(source['provider'])}
            if source['provider'] == 'cohere-blog':
                expected.add(feed_sources.COHERE_PRODUCTS_URL)
            if source['provider'] == 'anthropic-news':
                expected.add(feed_sources.CLAUDE_UPDATES_URL)
            self.assertEqual(row['id'], source['id'])
            self.assertIn(url, expected)
            if response_metadata is not None:
                response_metadata.update(reusable='1', etag='"fixture"')
            if url == feed_sources.CLAUDE_UPDATES_URL:
                return PRODUCT_CARD
            return cohere_products(payload) if url == feed_sources.COHERE_PRODUCTS_URL else payload
        with mock.patch.object(dashboard, 'fetch_source_metadata', side_effect=fetch):
            function = dashboard.refresh_prepared_source if prepared else dashboard.refresh_source
            return function(source, state, force)

    def seed(self, source, payload, *, legacy=False):
        first = self.refresh(source, payload)
        if legacy:
            first = first._replace(feed_digest='')
        dashboard.commit_source_refresh(self.connection, source, first)
        return first

    def state(self, source):
        dashboard.load_source_state(self.connection, source)
        return {field: source.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}

    def rows(self):
        return self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()

    def test_all_metadata_index_families_skip_identical_rows_and_keep_flags(self):
        for source, payload in cases():
            with self.subTest(provider=source['provider']):
                first = self.seed(source, payload)
                for flag in ('read', 'saved', 'hidden'):
                    dashboard.set_item_flag(self.connection, source['id'], first.items[0], flag, True)
                before = self.rows()
                self.clock.return_value += 60
                update = self.refresh(source, payload, self.state(source))
                self.assertIsNone(update.items)
                self.assertRegex(update.feed_digest, r'^[0-9a-f]{64}$')
                writes = self.connection.total_changes
                with mock.patch.object(item_cache, 'cache_items', side_effect=AssertionError('unchanged rows rewritten')):
                    self.assertFalse(dashboard.commit_source_refresh(self.connection, source, update))
                self.assertEqual(self.connection.total_changes - writes, 1)  # Health only.
                self.assertEqual(self.rows(), before)
                self.assertEqual(self.connection.execute(
                    'SELECT refreshed_at,content_at,feed_digest FROM source_state WHERE source_id=?',
                    (source['id'],)).fetchone(), (self.clock.return_value, self.clock.return_value, update.feed_digest))

    def test_identical_worker_results_never_enter_the_cpu_preparation_slot(self):
        for source, payload in cases():
            with self.subTest(provider=source['provider']):
                self.seed(source, payload)
                with mock.patch.object(dashboard, 'prepare_source_items', side_effect=AssertionError('preparing unchanged rows')):
                    update = self.refresh(source, payload, self.state(source), prepared=True)
                self.assertIsNone(update.items)

    def test_response_whitespace_is_not_a_content_change(self):
        for source, payload in cases():
            with self.subTest(provider=source['provider']):
                self.seed(source, payload)
                update = self.refresh(source, payload + b'\n \n', self.state(source))
                self.assertIsNone(update.items)

    def test_changed_titles_excerpts_dates_links_and_order_are_not_reused(self):
        source = next(source for source, _ in cases() if source['provider'] == 'minimax-research')
        original = page(card(), card('other', title='Second article', date='2026-10-10'))
        first = self.seed(source, original)
        state = self.state(source)
        changed = [
            page(card(title='Corrected article'), card('other', title='Second article', date='2026-10-10')),
            page(card(summary='UPDATED_OWN_BODY_END'), card('other', title='Second article', date='2026-10-10')),
            page(card(date='2026-10-12'), card('other', title='Second article', date='2026-10-10')),
            page(card(href='/blog/new-permalink'), card('other', title='Second article', date='2026-10-10')),
            page(card(date='2026-10-09'), card('other', title='Second article', date='2026-10-10')),
            page(card(tags=('New category',)), card('other', title='Second article', date='2026-10-10')),
        ]
        for payload in changed:
            with self.subTest(payload=payload[:100]):
                update = self.refresh(source, payload, state)
                self.assertIsNotNone(update.items)
                self.assertNotEqual(update.feed_digest, first.feed_digest)

    def test_change_in_the_last_selected_index_entry_reaches_its_own_cache_row(self):
        source = next(source for source, _ in cases() if source['provider'] == 'minimax-research')
        payload = page(*(card(f'entry-{index}', title=f'Article {index}', summary=f'OWN_BODY_{index}_END')
                         for index in range(100)))
        first = self.seed(source, payload)
        self.assertEqual(len(first.items), 100)
        target = first.items[-1]
        dashboard.set_item_flag(self.connection, source['id'], target, 'saved', True)
        update = self.refresh(source, payload.replace(b'OWN_BODY_99_END', b'UPDATED_OWN_BODY_99_END'), self.state(source))
        self.assertEqual(len(update.items), 100)
        self.assertNotEqual(update.feed_digest, first.feed_digest)
        self.assertTrue(dashboard.commit_source_refresh(self.connection, source, update))
        rows = dashboard.cached_items(self.connection, source['id'])
        self.assertEqual(len(rows), 100)
        for row in rows:
            expected = 'UPDATED_OWN_BODY_99_END' if row['title'] == 'Article 99' else f"OWN_BODY_{row['title'].split()[-1]}_END"
            self.assertIn(expected, row['body'])
        self.assertEqual(rows[-1]['_saved'], '1')

    def test_identity_retention_and_missing_cache_force_a_real_import(self):
        source, payload = cases()[0]
        self.seed(source, payload)
        state = self.state(source)
        for config, candidate in (({**source, 'title': 'Renamed'}, state),
                                  ({**source, 'retain_unread': 'False'}, state),
                                  (source, {**state, 'cache_available': ''}),
                                  (source, {**state, 'date_available': '0'}),
                                  (source, {**state, 'feed_digest': ''})):
            with self.subTest(config=config, state=candidate):
                self.assertIsNotNone(self.refresh(config, payload, candidate).items)

    def test_manual_force_still_returns_the_selected_complete_content(self):
        for source, payload in cases():
            with self.subTest(provider=source['provider']):
                first = self.seed(source, payload)
                update = self.refresh(source, payload, self.state(source), force=True)
                self.assertEqual(update.items, first.items)
                self.assertEqual(update.feed_digest, first.feed_digest)

    def test_304_keeps_the_committed_fingerprint_for_a_later_full_response(self):
        source, payload = cases()[0]
        first = self.seed(source, payload)
        state = self.state(source)
        before = self.rows()
        def not_modified(row, url, headers=None, response_metadata=None):
            self.assertEqual(headers.get('If-None-Match'), '"fixture"')
            response_metadata.update(reusable='1')
            raise dashboard.SourceNotModified()
        with mock.patch.object(dashboard, 'fetch_source_metadata', side_effect=not_modified):
            update = dashboard.refresh_source(source, state)
        self.assertIsNone(update.items)
        self.assertEqual(update.feed_digest, '')  # No content was supplied by the server.
        self.assertFalse(dashboard.commit_source_refresh(self.connection, source, update))
        self.assertEqual(self.state(source)['feed_digest'], first.feed_digest)
        self.assertIsNone(self.refresh(source, payload, self.state(source)).items)
        self.assertEqual(self.rows(), before)

    def test_non_reader_catalogue_fields_do_not_create_financial_updates(self):
        source = next(source for source, _ in cases() if source['provider'] == 'nvidia-results')
        self.seed(source, reports(report()))
        update = self.refresh(source, reports(report(ReportDate='01/01/2099 00:00:00',
                                                    ReportTitle='VOLATILE_CATALOGUE_LABEL')), self.state(source))
        self.assertIsNone(update.items)
        self.assertEqual(dashboard.cached_items(self.connection, source['id'])[0]['published'], '')

    def test_late_unchanged_result_cannot_certify_a_different_committed_snapshot(self):
        source = next(source for source, _ in cases() if source['provider'] == 'minimax-research')
        payload = page(card())
        self.seed(source, payload)
        earlier = self.refresh(source, payload, self.state(source))
        self.assertIsNone(earlier.items)
        changed = self.refresh(source, page(card(summary='LATEST_OWN_COMPLETE_END')), self.state(source))
        self.assertTrue(dashboard.commit_source_refresh(self.connection, source, changed))
        before = (self.rows(), self.connection.execute('SELECT * FROM source_state').fetchall())
        with self.assertRaisesRegex(ValueError, 'no matching committed snapshot'):
            dashboard.commit_source_refresh(self.connection, source, earlier)
        self.assertEqual((self.rows(), self.connection.execute('SELECT * FROM source_state').fetchall()), before)
        self.assertIn('LATEST_OWN_COMPLETE_END', dashboard.cached_items(self.connection, source['id'])[0]['body'])

    def test_old_cache_without_a_fingerprint_imports_once_before_reusing(self):
        source, payload = cases()[0]
        first = self.seed(source, payload, legacy=True)
        dashboard.set_item_flag(self.connection, source['id'], first.items[0], 'saved', True)
        update = self.refresh(source, payload, self.state(source))
        self.assertIsNotNone(update.items)
        self.assertRegex(update.feed_digest, r'^[0-9a-f]{64}$')
        dashboard.commit_source_refresh(self.connection, source, update)
        self.assertIsNone(self.refresh(source, payload, self.state(source)).items)
        self.assertEqual(dashboard.cached_items(self.connection, source['id'])[0]['_saved'], '1')

    def test_parser_failure_cannot_certify_an_unchanged_success_or_mutate_cache(self):
        for source, payload in cases():
            with self.subTest(provider=source['provider']):
                self.seed(source, payload)
                before = (self.rows(), self.connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall())
                with self.assertRaises(ValueError):
                    self.refresh(source, b'<html>publisher structure changed</html>', self.state(source))
                self.assertEqual((self.rows(), self.connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall()), before)

    def test_modified_persisted_content_invalidates_fingerprint_and_is_repaired(self):
        source, payload = cases()[0]
        self.seed(source, payload)
        raw = json.loads(self.connection.execute('SELECT data FROM items').fetchone()[0])
        raw['body'] = 'CORRUPTED_EXTERNAL_WRITER'
        with self.connection:
            self.connection.execute('UPDATE items SET data=?', (json.dumps(raw),))
        state = self.state(source)
        self.assertEqual(state['feed_digest'], '')
        update = self.refresh(source, payload, state)
        self.assertIsNotNone(update.items)
        dashboard.commit_source_refresh(self.connection, source, update)
        self.assertNotIn('CORRUPTED', dashboard.cached_items(self.connection, source['id'])[0]['body'])

    def test_fingerprint_does_not_change_parser_output_or_request_identity(self):
        for source, payload in cases():
            with self.subTest(provider=source['provider']):
                expected = (feed_sources.load_index(source['provider'],
                            lambda url: PRODUCT_CARD if url == feed_sources.CLAUDE_UPDATES_URL else payload)
                            if source['provider'] == 'anthropic-news' else
                            feed_sources.parse_index(source['provider'], payload))
                for item in expected:
                    item['source'] = source['title']
                original = copy.deepcopy(source)
                first = self.refresh(source, payload)
                self.assertEqual(first.items, expected)
                self.assertEqual(source, original)
                self.assertEqual(first.attempt_key, dashboard.source_request_key(source))


if __name__ == '__main__':
    unittest.main()
