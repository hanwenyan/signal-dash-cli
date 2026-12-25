"""SEC metadata and integration regressions; no live SEC requests or user cache."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

import dashboard
import finance_sources
from test_dashboard import TerminalHarness
from test_http_cache import headers, requests, response

CIK = '0001045810'
CONTACT = 'reader@example.com'


def record(form='8-K', number=1, **updates):
    return {
        'accessionNumber': f'0001045810-26-{number:06d}', 'form': form,
        'filingDate': '2026-10-09', 'reportDate': '2026-09-30',
        'acceptanceDateTime': '2026-10-09T20:15:00Z', 'primaryDocument': f'report{number}.htm',
        'items': '2.02,9.01' if isinstance(form, str) and form.startswith('8-K') else '',
        'primaryDocDescription': f'DOCUMENT_DESCRIPTION_{number}', **updates,
    }


def submissions(*records, name='EXAMPLE COMPANY'):
    records = records or (record(),)
    return {'cik': 1045810, 'name': name, 'filings': {'recent': {
        key: [row[key] for row in records] for key in records[0]
    }, 'files': [{'name': 'older-data.json'}]}}


def payload(*records, **options):
    return json.dumps(submissions(*records, **options)).encode()


def source():
    return {'id': 'filings', 'title': 'Company Filings', 'type': 'sec', 'cik': CIK,
            'url': finance_sources.submissions_url(CIK), 'limit': '30',
            'forms': json.dumps(finance_sources.DEFAULT_FORMS)}


class FilingParserTests(unittest.TestCase):
    def test_financial_forms_include_amendments_but_not_ownership_and_proxy_noise(self):
        items = finance_sources.parse_submissions(CIK, payload(
            record('4', 1), record('144', 2), record('DEF 14A', 3),
            record('10-Q', 4), record('8-K', 5), record('10-K/A', 6),
            record('20-F', 7), record('6-K/A', 8), record('40-F', 9),
        ))
        self.assertEqual(len(items), 6)
        self.assertTrue(any('(amended)' in item['title'] for item in items))
        self.assertTrue(any('Results of operations' in item['title'] for item in items))
        self.assertTrue(all(item['_kind'] == 'filing' for item in items))
        self.assertTrue(all('does not establish AI relevance' in item['body'] for item in items))

    def test_sort_and_limit_apply_after_filtering_not_before(self):
        rows = [record('4', number) for number in range(1, 31)]
        rows.extend([record('10-Q', 31, acceptanceDateTime='2026-10-09T21:00:00+01:00'),
                     record('8-K', 32, acceptanceDateTime='2026-10-09T20:30:00Z')])
        items = finance_sources.parse_submissions(CIK, payload(*rows), ['8-K', '10-Q'], '1')
        self.assertEqual(items[0]['_sec_accession'], rows[-1]['accessionNumber'])
        self.assertEqual(items[0]['published'], '2026-10-09T20:30:00+00:00')

    def test_reader_metadata_does_not_repeat_company_and_form_already_in_title(self):
        item = finance_sources.parse_submissions(CIK, payload())[0]
        self.assertIn('EXAMPLE COMPANY · 8-K', item['title'])
        self.assertNotIn('Company:', item['body'])
        self.assertNotIn('Form:', item['body'])
        self.assertIn('Filing date: 2026-10-09', item['body'])
        self.assertIn('SEC accepted: 2026-10-09T20:15:00+00:00', item['body'])

    def test_row_descriptions_dates_and_items_do_not_leak_to_siblings(self):
        first, second = finance_sources.parse_submissions(CIK, payload(
            record('8-K', 1, items='1.01', reportDate='2026-10-08'),
            record('10-Q', 2, reportDate='2026-09-30'),
        ))
        self.assertIn('DOCUMENT_DESCRIPTION_1', first['body'])
        self.assertNotIn('DOCUMENT_DESCRIPTION_1', second['body'])
        self.assertNotIn('Reported items: 1.01', second['body'])
        self.assertIn('2026-09-30', second['body'])
        self.assertNotIn('Results of operations', first['title'])

    def test_day_only_metadata_never_invents_acceptance_or_event_time(self):
        for accepted in ('', '2026-10-09T20:15:00', 'not a timestamp'):
            with self.subTest(accepted=accepted):
                item = finance_sources.parse_submissions(CIK, payload(record(acceptanceDateTime=accepted)))[0]
                self.assertEqual(item['published'], '2026-10-09')
                self.assertEqual(item['_sec_date_kind'], 'filed')
                self.assertIn('Acceptance time unavailable', item['body'])
                self.assertNotIn('SEC accepted:', item['body'])
        data = submissions()
        for key in ('acceptanceDateTime', 'reportDate', 'items', 'primaryDocDescription'):
            del data['filings']['recent'][key]
        self.assertEqual(len(finance_sources.parse_submissions(CIK, json.dumps(data).encode())), 1)

    def test_invalid_columns_dates_identity_and_document_paths_fail_visibly(self):
        examples = [[], {}, {'cik': 1, 'name': 'Wrong company'}, submissions()]
        examples[-1]['filings']['recent']['reportDate'] = []
        for changes in (
            {'accessionNumber': '../../unsafe'}, {'primaryDocument': '../private.htm'},
            {'primaryDocument': 'https://evil.example/file'}, {'primaryDocument': 'x.htm?secret'},
            {'filingDate': '2026-02-30'}, {'reportDate': '2026-13-01'},
            {'items': '2.02<script>'}, {'form': None},
        ):
            examples.append(submissions(record(**changes)))
        for data in examples:
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                finance_sources.parse_submissions(CIK, json.dumps(data).encode())
        with self.assertRaisesRegex(ValueError, 'valid submission metadata'):
            finance_sources.parse_submissions(CIK, b'<html>Access denied</html>')

    def test_empty_and_no_matching_reports_are_valid_snapshots(self):
        data = submissions()
        data['filings']['recent'] = {key: [] for key in data['filings']['recent']}
        self.assertEqual(finance_sources.parse_submissions(CIK, json.dumps(data).encode()), [])
        self.assertEqual(finance_sources.parse_submissions(CIK, payload(record('4'))), [])

    def test_metadata_is_escaped_and_does_not_create_image_requests(self):
        item = finance_sources.parse_submissions(CIK, payload(record(
            primaryDocDescription='<img src="https://example.com/tracker">\x1b[2J & text'),
            name='COMPANY\x1b[2J',
        ))[0]
        self.assertNotIn('\x1b', item['title'] + item['body'])
        self.assertIn('&lt;img', item['body'])
        self.assertEqual(dashboard.html_images(item['body']), ())
        self.assertTrue(item['url'].startswith('https://www.sec.gov/Archives/edgar/data/1045810/'))

    def test_duplicate_accessions_and_metadata_changes_keep_one_identity(self):
        self.assertEqual(len(finance_sources.parse_submissions(CIK, payload(record(), record()))), 1)
        first = finance_sources.parse_submissions(CIK, payload())[0]
        second = finance_sources.parse_submissions(CIK, payload(record(primaryDocument='renamed.htm'), name='RENAMED COMPANY'))[0]
        self.assertEqual(dashboard.item_id('filings', first), dashboard.item_id('filings', second))
        self.assertNotEqual(dashboard.item_id('other-source', first), dashboard.item_id('filings', first))
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            dashboard.cache_items(connection, 'filings', [first], retain_days=30)
            cached = dashboard.cached_items(connection, 'filings')[0]
            dashboard.set_item_flag(connection, 'filings', cached, 'saved', True)
            dashboard.set_item_flag(connection, 'filings', cached, 'read', True)
            dashboard.cache_items(connection, 'filings', [second], retain_days=30)
            result = dashboard.cached_items(connection, 'filings')
            self.assertEqual(len(result), 1)
            self.assertEqual((result[0]['_saved'], result[0]['_read']), ('1', '1'))

    def test_payload_and_rows_are_bounded_and_only_one_metadata_url_is_fetched(self):
        with mock.patch.object(finance_sources, 'MAX_SUBMISSION_BYTES', 2), self.assertRaisesRegex(ValueError, '2 MiB'):
            finance_sources.parse_submissions(CIK, payload())
        with mock.patch.object(finance_sources, 'MAX_SUBMISSION_ROWS', 1), self.assertRaisesRegex(ValueError, 'too large'):
            finance_sources.parse_submissions(CIK, payload(record(), record(number=2)))
        fetch = mock.Mock(return_value=payload())
        finance_sources.load_filings(CIK, ['8-K'], '30', fetch)
        fetch.assert_called_once_with(finance_sources.submissions_url(CIK))


class FilingIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.environment = mock.patch.dict(os.environ, {finance_sources.CONTACT_ENV: CONTACT})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.gate = mock.patch.object(finance_sources.REQUEST_GATE, 'wait')
        self.gate.start()
        self.addCleanup(self.gate.stop)

    def test_config_normalizes_cik_and_never_accepts_custom_sec_urls(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'dashboard.toml'
            config.write_text('[[sources]]\nid="filings"\ntype="sec"\ncik=1045810\n'
                              'forms=["10-Q", "8-K"]\nlimit=50\nurl="https://evil.example"\n')
            loaded = dashboard.load_sources(config)[0]
            self.assertEqual(loaded['url'], finance_sources.submissions_url(CIK))
            self.assertEqual(loaded['cik'], CIK)
            self.assertEqual(json.loads(loaded['forms']), ['10-Q', '8-K'])
            self.assertEqual(loaded['limit'], '50')
        for value in (0, -1, True, '', '../secret', '1045810?query', '1' * 11):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'cik'):
                finance_sources.submissions_url(value)
        for value in ('0', '101', '1.5', 'True'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'limit'):
                finance_sources.filing_limit(value)
        for value in ([], ['4'], '8-K', ['8-K/A'], [1]):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'forms'):
                finance_sources.form_types(value)

    def test_private_contact_is_scoped_to_sec_sources_without_mutating_environment(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {}, clear=True):
            config = Path(directory) / 'dashboard.local.toml'
            config.write_text('[sec]\ncontact="reader@example.com"\n'
                              '[[sources]]\nid="filings"\ntype="sec"\ncik=1045810\n'
                              '[[sources]]\nid="public"\ntype="rss"\nurl="https://example.com/feed"\n')
            filings, public = dashboard.load_sources(config)
            self.assertEqual(filings['_sec_contact'], CONTACT)
            self.assertNotIn('_sec_contact', public)
            self.assertNotIn(finance_sources.CONTACT_ENV, os.environ)
            with mock.patch.object(dashboard, 'fetch_url', return_value=payload()) as fetch:
                dashboard.fetch_source_metadata(filings, filings['url'])
                self.assertIn(CONTACT, fetch.call_args.kwargs['headers']['User-Agent'])
                self.assertFalse(fetch.call_args.kwargs['allow_redirects'])
                dashboard.fetch_source_metadata(public, public['url'])
                self.assertNotIn('headers', fetch.call_args.kwargs)

    def test_separate_private_configs_have_independent_contact_and_request_identity(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {}, clear=True):
            sources = []
            for index, contact in enumerate((CONTACT, 'another@example.com')):
                config = Path(directory) / f'private-{index}.toml'
                config.write_text(f'[sec]\ncontact="{contact}"\n'
                                  '[[sources]]\nid="filings"\ntype="sec"\ncik=1045810\n')
                sources.append(dashboard.load_sources(config)[0])
            self.assertNotEqual(*(dashboard.source_request_key(value) for value in sources))
            self.assertIn(CONTACT, finance_sources.sec_user_agent(sources[0]['_sec_contact']))
            self.assertIn('another@example.com', finance_sources.sec_user_agent(sources[1]['_sec_contact']))

    def test_environment_override_wins_and_invalid_override_never_falls_back(self):
        private = {**source(), '_sec_contact': 'private@example.com'}
        with mock.patch.dict(os.environ, {finance_sources.CONTACT_ENV: CONTACT}):
            self.assertEqual(finance_sources.sec_user_agent(private['_sec_contact']), f'SignalDashCLI/0.1 ({CONTACT})')
        for contact in ('', 'bad@example.com\r\nX-Private: secret'):
            with self.subTest(contact=contact), mock.patch.dict(os.environ, {finance_sources.CONTACT_ENV: contact}), \
                 mock.patch.object(dashboard, 'fetch_url') as fetch:
                with self.assertRaisesRegex(ValueError, finance_sources.CONTACT_ENV) as error:
                    dashboard.refresh_source(private)
                self.assertNotIn('private@example.com', str(error.exception))
                if contact:
                    self.assertNotIn(contact, str(error.exception))
                fetch.assert_not_called()

    def test_invalid_private_contact_fails_before_network_and_gate_without_echoing_value(self):
        for contact in ('private-contact', 'bad@example.com\nX-Private: secret', None, ['private@example.com']):
            with self.subTest(contact=contact), mock.patch.dict(os.environ, {}, clear=True), \
                 mock.patch.object(dashboard, 'fetch_url') as fetch:
                private = {**source(), '_sec_contact': contact}
                with self.assertRaisesRegex(ValueError, 'private config') as error:
                    dashboard.refresh_source(private)
                self.assertNotIn(str(contact), str(error.exception))
                fetch.assert_not_called()
                finance_sources.REQUEST_GATE.wait.assert_not_called()

    def test_invalid_sec_config_shape_reports_only_the_field_name(self):
        for setting in ('sec="private@example.com"', 'sec=["private@example.com"]',
                        '[sec]\ncontact=["private@example.com"]', '[sec]\ncontact=true'):
            with self.subTest(setting=setting), tempfile.TemporaryDirectory() as directory:
                config = Path(directory) / 'dashboard.local.toml'
                config.write_text(setting + '\n[[sources]]\nid="public"\ntype="rss"\nurl="https://example.com/feed"\n')
                with self.assertRaisesRegex(ValueError, r'\[sec\].contact') as error:
                    dashboard.load_sources(config)
                self.assertNotIn('private@example.com', str(error.exception))

    def test_private_contact_is_not_in_cached_items_http_state_or_health(self):
        private = {**source(), '_sec_contact': CONTACT}
        with mock.patch.dict(os.environ, {}, clear=True), requests(response(payload(), url=private['url'], ETag='"one"')):
            update = dashboard.refresh_source(private)
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            dashboard.cache_items(connection, 'filings', update.items, retain_days=30, http_state=update)
            dashboard.load_source_state(connection, private)
            private['_items'] = dashboard.cached_items(connection, 'filings')
            self.assertNotIn(CONTACT, '\n'.join(connection.iterdump()))
            self.assertNotIn(CONTACT, dashboard.source_health_item(private, time.time())['body'])

    def test_background_job_keeps_sec_contact_but_not_ui_state_or_cached_bodies(self):
        private = {**source(), '_sec_contact': CONTACT, '_items': [{'body': 'PRIVATE_BODY'}], '_error': 'Old error'}
        public = {'id': 'public', 'type': 'rss', 'url': 'https://example.com/feed', '_sec_contact': CONTACT}
        worker = mock.Mock()
        worker.submit.return_value = True
        schedule = dashboard.RefreshSchedule([private, public], now=0)
        self.assertTrue(schedule.request(worker, private['id']))
        config = worker.submit.call_args.args[2]
        self.assertEqual(config['_sec_contact'], CONTACT)
        self.assertNotIn('_items', config)
        self.assertNotIn('_error', config)
        self.assertTrue(schedule.request(worker, public['id']))
        self.assertNotIn('_sec_contact', worker.submit.call_args.args[2])

    def test_missing_or_unsafe_contact_fails_before_network_without_disclosing_it(self):
        for contact in ('', 'bad@example.com\r\nAuthorization: secret', 'https://private.example', 'personal-no-at-sign'):
            with self.subTest(contact=contact), mock.patch.dict(os.environ, {finance_sources.CONTACT_ENV: contact}), \
                 mock.patch.object(dashboard, 'fetch_url') as fetch:
                for function in (dashboard.source_items, dashboard.refresh_source):
                    with self.assertRaisesRegex(ValueError, finance_sources.CONTACT_ENV) as error:
                        function(source())
                    if contact:
                        self.assertNotIn(contact, str(error.exception))
                fetch.assert_not_called()

    def test_only_sec_gets_contact_header_redirect_restriction_and_size_limit(self):
        with mock.patch.object(dashboard, 'fetch_url', return_value=payload()) as fetch:
            self.assertEqual(dashboard.source_items(source())[0]['source'], 'Company Filings')
            options = fetch.call_args.kwargs
            self.assertEqual(options['max_bytes'], finance_sources.MAX_SUBMISSION_BYTES)
            self.assertFalse(options['allow_redirects'])
            self.assertIn(CONTACT, options['headers']['User-Agent'])
            dashboard.fetch_source_metadata({'type': 'index'}, 'https://example.com/public')
            self.assertNotIn('headers', fetch.call_args.kwargs)
            self.assertNotIn('allow_redirects', fetch.call_args.kwargs)

    def test_contact_is_never_sent_to_a_noncanonical_endpoint(self):
        with mock.patch.object(dashboard, 'fetch_url') as fetch:
            for url in ('https://evil.example', 'http://data.sec.gov/submissions/CIK0001045810.json',
                        'https://data.sec.gov/submissions/CIK0000002488.json'):
                with self.subTest(url=url), self.assertRaisesRegex(ValueError, 'configured company endpoint'):
                    dashboard.fetch_source_metadata(source(), url)
            fetch.assert_not_called()

    def test_request_binding_changes_with_contact_company_and_report_filter(self):
        key = dashboard.source_request_key(source())
        self.assertNotIn(CONTACT, key)
        with mock.patch.dict(os.environ, {finance_sources.CONTACT_ENV: 'another@example.com'}):
            self.assertNotEqual(dashboard.source_request_key(source()), key)
        for update in ({'cik': '0000002488'}, {'forms': '["10-Q"]'}, {'limit': '5'}):
            self.assertNotEqual(dashboard.source_request_key({**source(), **update}), key)

    def test_full_and_304_requests_keep_contact_private_and_skip_reparsing(self):
        initial = response(payload(), url=source()['url'], ETag='"one"')
        with requests(initial):
            update = dashboard.refresh_source(source())
            handler = dashboard.urllib.request.build_opener.call_args.args[0]
            self.assertFalse(handler.allow_redirects)
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            dashboard.cache_items(connection, 'filings', update.items, retain_days=30, http_state=update)
            self.assertNotIn(CONTACT, '\n'.join(connection.iterdump()))
        state = {'request_key': update.request_key, 'etag': update.etag,
                 'content_at': str(time.time()), 'cache_available': '1'}
        unchanged = urllib.error.HTTPError(source()['url'], 304, 'Not Modified', headers(), io.BytesIO())
        with requests(unchanged) as opener, mock.patch.object(finance_sources, 'parse_submissions') as parse:
            result = dashboard.refresh_source(source(), state)
            self.assertIsNone(result.items)
            parse.assert_not_called()
            self.assertIn(CONTACT, opener.open.call_args.args[0].get_header('User-agent'))
            self.assertEqual(opener.open.call_args.args[0].get_header('If-none-match'), '"one"')

    def test_unconditional_304_recovery_keeps_the_declared_header(self):
        state = {'request_key': dashboard.source_request_key(source()), 'etag': '"old"',
                 'content_at': str(time.time()), 'cache_available': '1'}
        changed = urllib.error.HTTPError(source()['url'], 304, 'Not Modified', headers(ETag='"new"'), io.BytesIO())
        with requests(changed, response(payload(), url=source()['url'])) as opener:
            result = dashboard.refresh_source(source(), state)
            self.assertEqual(len(result.items), 1)
            for call in opener.open.call_args_list:
                self.assertIn(CONTACT, call.args[0].get_header('User-agent'))
            self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))

    def test_redirect_denial_closes_response_before_any_target_lookup(self):
        body = io.BytesIO(b'redirect')
        request = urllib.request.Request(source()['url'], headers={'User-Agent': finance_sources.sec_user_agent()})
        with mock.patch.object(dashboard, 'validate_public_http_url') as validate:
            with self.assertRaisesRegex(ValueError, 'does not allow redirects'):
                dashboard.PublicRedirectHandler(False).redirect_request(request, body, 302, 'Moved', {}, 'https://evil.example')
            validate.assert_not_called()
        self.assertTrue(body.closed)

    def test_source_uses_polling_history_and_explicit_filing_reader_labels(self):
        schedule = dashboard.RefreshSchedule([source()], now=0)
        worker = mock.Mock()
        worker.submit.return_value = True
        self.assertEqual(schedule.submit_due(worker, now=0), 1)
        schedule.finished('filings', 'bad metadata', now=0)
        self.assertEqual(schedule.next_due['filings'], 60)
        self.assertIn('sec', dashboard.HISTORY_SOURCE_TYPES)
        item = finance_sources.parse_submissions(CIK, payload())[0]
        self.assertEqual(dashboard.reader_tabs(item, 'post'), '[SEC FILING]')
        self.assertIn('accepted ', dashboard.preview_lines(item, 60)[0][0])
        day_only = finance_sources.parse_submissions(CIK, payload(record(acceptanceDateTime='')))[0]
        self.assertIn('filed ', dashboard.preview_lines(day_only, 60)[0][0])
        health = dashboard.source_health_item({**source(), '_items': [item]}, time.time())['body']
        self.assertIn('Newest filing accepted / filed', health)
        self.assertIn('private-company funding', health)
        self.assertNotIn(CONTACT, health)

    def test_default_investor_feed_is_primary_and_does_not_require_sec_setup(self):
        with mock.patch.dict(os.environ, {finance_sources.CONTACT_ENV: ''}):
            configured = {item['id']: item for item in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))}
        self.assertEqual(configured['amd-investor']['url'], 'https://ir.amd.com/news-events/press-releases/rss')
        self.assertTrue(all(item['type'] != 'sec' for item in configured.values()))

    def test_real_curses_refresh_failure_keeps_cached_filing_and_saved_state(self):
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / 'dashboard.toml', Path(directory) / 'cache.sqlite3'
            config.write_text(f'[sec]\ncontact="{CONTACT}"\n'
                              '[[sources]]\nid="filings"\ntitle="Company Filings"\ntype="sec"\ncik=1045810\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                old = finance_sources.parse_submissions(CIK, payload(record(number=900), name='CACHED_COMPANY'))[0]
                dashboard.cache_items(connection, 'filings', [old], retain_days=30)
                dashboard.set_item_flag(connection, 'filings', dashboard.cached_items(connection, 'filings')[0], 'saved', True)
            bootstrap = ('import dashboard, os, finance_sources\n'
                         'os.environ.pop(finance_sources.CONTACT_ENV, None)\n'
                         'finance_sources.REQUEST_GATE.wait=lambda: None\n'
                         'calls=0\n'
                         'def fetch(*args, **kwargs):\n'
                         '    global calls\n    calls+=1\n'
                         f'    assert {CONTACT!r} in kwargs["headers"]["User-Agent"]\n'
                         f'    return {payload(name="LIVE_COMPANY")!r} if calls == 1 else b"Access denied"\n'
                         'dashboard.fetch_url=fetch\ndashboard.main()\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Company Filings')
                terminal.select_source('filings')
                terminal.read_until(b'LIVE_COMPANY')
                terminal.read_until(b'SEC FILING')
                terminal.write(b'\tr')
                terminal.read_until(b'valid submission metadata')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
                self.assertNotIn(CONTACT.encode(), terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                rows = dashboard.cached_items(connection, 'filings')
                self.assertEqual(len(rows), 2)
                self.assertEqual(next(item for item in rows if 'CACHED_COMPANY' in item['title'])['_saved'], '1')
                self.assertNotIn(CONTACT, '\n'.join(connection.iterdump()))


class RequestGateTests(unittest.TestCase):
    def test_gate_spaces_requests_and_does_not_catch_up_in_a_burst(self):
        gate = finance_sources.RequestGate()
        with mock.patch.object(finance_sources.time, 'monotonic', side_effect=[10,10,10,10.5,10.5,11,30,30,30,30.5]), \
             mock.patch.object(finance_sources.time, 'sleep') as sleep:
            for _ in range(5):
                gate.wait()
        self.assertEqual(sleep.call_args_list, [mock.call(0.5), mock.call(0.5), mock.call(0.5)])


if __name__ == '__main__':
    unittest.main()
