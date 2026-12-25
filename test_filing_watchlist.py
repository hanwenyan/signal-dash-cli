"""Primary filing watchlist and readable event regressions; entirely offline."""
import contextlib
import curses
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard
import finance_sources
from item_store import BodyStore, item_body
from test_finance_sources import CIK, CONTACT, payload, record, source
from test_dashboard import GridWindow
from test_http_cache import requests, response


class FilingEventTests(unittest.TestCase):
    def test_current_report_explains_metadata_codes_not_inferred_financial_outcomes(self):
        item = finance_sources.parse_submissions(CIK, payload(record(items='1.01,2.03,9.01')))[0]
        self.assertIn('Material agreement', item['title'])
        self.assertIn('Debt / financial obligation', item['title'])
        text = dashboard.html_to_text(item['body'])
        self.assertIn('1.01 · Material agreement', text)
        self.assertIn('2.03 · Debt / financial obligation', text)
        self.assertIn('9.01 · Financial statements / exhibits', text)
        self.assertIn('metadata categories, not financial outcomes or AI relevance', text)

    def test_results_hint_is_preserved_when_multiple_categories_are_reported(self):
        item = finance_sources.parse_submissions(CIK, payload(record(items='5.02,9.01,2.02,1.01')))[0]
        self.assertIn('8-K · Results of operations +', item['title'])
        self.assertIn('Leadership / compensation', item['body'])
        self.assertIn('Material agreement', item['body'])
        self.assertIn('Financial statements / exhibits', item['body'])

    def test_unknown_item_codes_and_missing_codes_are_kept_not_filtered_out(self):
        items = finance_sources.parse_submissions(CIK, payload(
            record(items='9.99'), record(number=2, items=''), record(number=3, items='1.05'),
        ))
        self.assertEqual(len(items), 3)
        by_id = {item['_sec_accession']: item for item in items}
        self.assertIn('Unmapped item 9.99', by_id[record()['accessionNumber']]['title'])
        self.assertIn('9.99 · Unmapped item', by_id[record()['accessionNumber']]['body'])
        self.assertIn('Current report', by_id[record(number=2)['accessionNumber']]['title'])
        self.assertIn('Material cyber incident', by_id[record(number=3)['accessionNumber']]['title'])

    def test_amendments_and_same_codes_on_non_current_forms_do_not_invent_8k_events(self):
        amended, annual = finance_sources.parse_submissions(CIK, payload(
            record('8-K/A', items='2.01'), record('10-K', number=2, items='2.01'),
        ))
        self.assertIn('Acquisition / asset sale (amended)', amended['title'])
        self.assertIn('Annual report', annual['title'])
        self.assertNotIn('Acquisition / asset sale', annual['title'] + annual['body'])

    def test_duplicate_codes_have_one_explanation_and_title_cap_does_not_shorten_body(self):
        codes = '1.01,1.01,1.05,2.01,2.02,2.03,2.04,2.05,2.06,5.02,9.01'
        item = finance_sources.parse_submissions(CIK, payload(record(items=codes)))[0]
        text = dashboard.html_to_text(item['body'])
        self.assertEqual(text.count('1.01 · Material agreement'), 1)
        self.assertIn('+7 more', item['title'])
        for number in dict.fromkeys(codes.split(',')):
            self.assertIn(number + ' · ', text)

    def test_event_descriptions_and_complete_bodies_stay_attached_to_own_filing(self):
        records = finance_sources.parse_submissions(CIK, payload(
            record(items='1.01', primaryDocDescription='OWN_CONTRACT'),
            record(number=2, items='2.06', primaryDocDescription='OWN_IMPAIRMENT'),
        ))
        with tempfile.TemporaryDirectory() as directory, \
             contextlib.closing(dashboard.open_cache(Path(directory) / 'cache.sqlite3')) as connection, \
             contextlib.closing(BodyStore(connection)) as bodies:
            dashboard.cache_items(connection, 'filings', records, retain_days=30)
            config = {**source(), 'exclude_categories': '[]', 'exclude_title_terms': '[]', 'exclude_authors': '[]'}
            with contextlib.closing(dashboard.make_queue_store(connection, [config], bodies)) as store:
                rows = store.rows(source_id='filings')
                first, second = rows[0], rows[1]
                self.assertIn('OWN_CONTRACT', item_body(first))
                self.assertNotIn('Asset impairment', item_body(first))
                self.assertIn('OWN_IMPAIRMENT', item_body(second))
                self.assertNotIn('Material agreement', item_body(second))

    def test_label_update_keeps_accession_identity_and_read_saved_hidden_flags(self):
        before = finance_sources.parse_submissions(CIK, payload(record(items='')))[0]
        after = finance_sources.parse_submissions(CIK, payload(record(items='1.01,2.03')))[0]
        self.assertEqual(dashboard.item_id('filings', before), dashboard.item_id('filings', after))
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            dashboard.cache_items(connection, 'filings', [before], retain_days=30)
            row = dashboard.cached_items(connection, 'filings')[0]
            for flag in ('read', 'saved', 'hidden'):
                dashboard.set_item_flag(connection, 'filings', row, flag, True)
            dashboard.cache_items(connection, 'filings', [after], retain_days=30)
            flags = connection.execute('SELECT read,saved,hidden FROM items').fetchone()
            self.assertEqual(flags, (1, 1, 1))
            self.assertIn('Material agreement', connection.execute('SELECT data FROM items').fetchone()[0])

    def test_wide_and_narrow_reader_switches_keep_own_categories_and_keyboard_actions(self):
        items = finance_sources.parse_submissions(CIK, payload(
            record(items='1.01', primaryDocDescription='OWN_CONTRACT'),
            record(number=2, items='2.06', primaryDocDescription='OWN_IMPAIRMENT'),
        ))
        for item in items:
            item['source'] = source()['title']
        config = {**source(), '_items': items}
        for width in (96, 180):
            reader = dashboard.ReaderLayout()
            try:
                with mock.patch.object(curses, 'ACS_HLINE', 0, create=True), \
                     mock.patch.object(curses, 'ACS_VLINE', 0, create=True):
                    for selected, (expected, other, marker) in enumerate((
                        ('Material agreement', 'Asset impairment', 'OWN_CONTRACT'),
                        ('Asset impairment', 'Material agreement', 'OWN_IMPAIRMENT'),
                    )):
                        with self.subTest(width=width, selected=selected):
                            window = GridWindow(width, 40)
                            dashboard.draw(window, [config], 0, items, selected, 0, 'Cached filings',
                                           'preview', 'post', [], selected, reader_layout=reader)
                            _, boundary = dashboard.pane_layout(width)
                            text = ' '.join(' '.join(window.line(y)[boundary+2:] for y in range(2, 37)).split())
                            self.assertIn('SEC FILING', window.line(0))
                            self.assertIn(expected, text)
                            self.assertNotIn(other, text)
                            self.assertIn(marker, text)
                            actions = window.line(37)
                            self.assertIn('[ OPEN ORIGINAL ]  [ COPY LINK ]', actions)
                            left = boundary + 2 + (len('[ OPEN ORIGINAL ]') + 2 if selected else 0)
                            self.assertTrue(window.cells[37][left][1] & curses.A_REVERSE)
            finally:
                reader.clear()

    def test_sec_parser_version_invalidates_only_sec_http_identity(self):
        filing = {**source(), '_sec_contact': CONTACT}
        public = {'id': 'public', 'type': 'rss', 'url': 'https://fixture.invalid/feed'}
        before, feed_before = dashboard.source_request_key(filing), dashboard.source_request_key(public)
        with mock.patch.object(finance_sources, 'PARSER_VERSION', 'future-parser'):
            self.assertNotEqual(before, dashboard.source_request_key(filing))
            self.assertEqual(feed_before, dashboard.source_request_key(public))

    def test_new_sec_parser_does_not_revalidate_old_generic_labels(self):
        filing = {**source(), '_sec_contact': CONTACT}
        with mock.patch.object(finance_sources, 'PARSER_VERSION', 'old-parser'):
            old_key = dashboard.source_request_key(filing)
        state = {'request_key': old_key, 'cache_available': '1', 'content_at': str(dashboard.time.time()), 'etag': '"old"'}
        with mock.patch.object(finance_sources.REQUEST_GATE, 'wait'), \
             requests(response(payload(record(items='1.01')), url=filing['url'], ETag='"new"')) as calls:
            update = dashboard.refresh_source(filing, state)
        self.assertIsNone(calls.open.call_args.args[0].get_header('If-none-match'))
        self.assertIn('Material agreement', update.items[0]['title'])


class FilingWatchlistTests(unittest.TestCase):
    def test_public_preset_has_nine_distinct_canonical_primary_sources_and_no_contact(self):
        path = Path(dashboard.__file__).with_name('sec-watchlist.toml')
        text = path.read_text()
        rows = dashboard.load_sources(path)
        expected = {'nvidia-filings': '0001045810', 'amd-filings': '0000002488',
                    'intel-filings': '0000050863', 'microsoft-filings': '0000789019',
                    'alphabet-filings': '0001652044', 'amazon-filings': '0001018724',
                    'meta-filings': '0001326801', 'oracle-filings': '0001341439',
                    'broadcom-filings': '0001730168'}
        self.assertEqual({row['id']: row['cik'] for row in rows}, expected)
        self.assertNotIn('@', text)
        for row in rows:
            self.assertEqual(row['type'], 'sec')
            self.assertEqual(row['_sec_contact'], '')
            self.assertEqual(row['url'], finance_sources.submissions_url(row['cik']))
            self.assertEqual(json.loads(row['forms']), ['10-K', '10-Q', '8-K'])
            self.assertEqual(row['refresh_minutes'], '60')
            self.assertEqual(row['retain_unread'], 'True')
            self.assertEqual(json.loads(row['exclude_categories']), [])

    def test_each_company_stays_bound_to_its_expected_cik_and_one_metadata_request(self):
        rows = dashboard.load_sources(Path(dashboard.__file__).with_name('sec-watchlist.toml'))
        for index, config in enumerate(rows):
            data = json.loads(payload(record(number=index + 1, items='1.01')))
            data['cik'], data['name'] = int(config['cik']), config['title'].split(' · ')[0]
            fetch = mock.Mock(return_value=json.dumps(data).encode())
            items = dashboard.source_items(config, fetch)
            fetch.assert_called_once_with(config['url'])
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]['source'], config['title'])
            self.assertEqual(items[0]['_sec_cik'], config['cik'])
            self.assertIn('Material agreement', items[0]['title'])
            data['cik'] = 9999999
            with self.assertRaisesRegex(ValueError, 'configured company'):
                dashboard.source_items(config, lambda _: json.dumps(data).encode())


if __name__ == '__main__':
    unittest.main()
