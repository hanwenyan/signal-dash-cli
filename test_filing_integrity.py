"""Conflicting selected SEC accessions must not look like a complete refresh."""
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard
import finance_sources
from test_dashboard import TerminalHarness
from test_finance_sources import CIK, CONTACT, payload, record, source, submissions
from test_http_cache import requests, response


class FilingIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.environment = mock.patch.dict(dashboard.os.environ, {finance_sources.CONTACT_ENV: CONTACT})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.gate = mock.patch.object(finance_sources.REQUEST_GATE, 'wait')
        self.gate.start()
        self.addCleanup(self.gate.stop)
        self.addCleanup(dashboard.clear_content_caches)

    def test_identical_duplicates_coalesce_without_reordering_unique_filings(self):
        first, second = record(), record(number=2)
        expected = finance_sources.parse_submissions(CIK, payload(first, second))
        actual = finance_sources.parse_submissions(CIK, payload(first, first, second, second, first))
        self.assertEqual(actual, expected)

    def test_conflicting_selected_metadata_cannot_depend_on_duplicate_order(self):
        changes = ({'form':'10-Q'}, {'primaryDocument':'renamed.htm'},
                   {'filingDate':'2026-10-10'}, {'reportDate':'2026-09-29'},
                   {'acceptanceDateTime':'2026-10-09T21:15:00Z'},
                   {'items':'1.05'}, {'primaryDocDescription':'DIFFERENT_DOCUMENT_DESCRIPTION'})
        for change in changes:
            for rows in ((record(),record(**change)), (record(**change),record())):
                with self.subTest(change=change, first=rows[0]), \
                     self.assertRaisesRegex(ValueError, 'conflicting.*keeping cached content'):
                    finance_sources.parse_submissions(CIK, payload(*rows))

    def test_bad_metadata_in_a_later_duplicate_is_not_skipped(self):
        for change in ({'filingDate':'2026-02-30'}, {'reportDate':'not a date'},
                       {'items':{'invalid':'value'}}, {'items':'1.05<script>'}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                finance_sources.parse_submissions(CIK, payload(record(), record(**change)))

    def test_conflict_is_checked_even_beyond_the_output_limit(self):
        rows = (record(number=2, acceptanceDateTime='2026-10-09T23:00:00Z'),
                record(), record(items='1.05'))
        with self.assertRaisesRegex(ValueError, 'conflicting.*keeping cached content'):
            finance_sources.parse_submissions(CIK, payload(*rows), limit='1')

    def test_ignored_columns_and_unselected_form_noise_do_not_create_false_conflicts(self):
        data = submissions(record(), record())
        data['filings']['recent']['unconsumedFutureField'] = ['one','two']
        self.assertEqual(len(finance_sources.parse_submissions(CIK, json.dumps(data).encode())),1)
        self.assertEqual(finance_sources.parse_submissions(CIK, payload(
            record('4'),record('4', primaryDocDescription='IGNORED_OWNERSHIP_CHANGE'))),[])

    def test_rejected_snapshot_retains_items_flags_and_good_receipt_then_recovers(self):
        config = source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with requests(response(payload(),url=config['url'],ETag='"good"')):
                first = dashboard.refresh_source(config)
            dashboard.commit_source_refresh(connection,config,first)
            cached = dashboard.cached_items(connection,config['id'])[0]
            for flag in ('read','saved','hidden'):
                dashboard.set_item_flag(connection,config['id'],cached,flag,True)
            before = connection.execute('SELECT * FROM items').fetchall()
            receipt_sql = ('SELECT request_key,etag,last_modified,content_at,feed_digest,newest_published '
                           'FROM source_state WHERE source_id=?')
            good_receipt = connection.execute(receipt_sql,(config['id'],)).fetchone()
            with requests(response(payload(record(),record(items='1.05')),url=config['url'],ETag='"bad"')) as calls, \
                 mock.patch.object(dashboard,'collection_due',return_value=True):
                failed = dashboard.refresh_once(connection,[config],timeout_seconds=2)
            self.assertEqual((failed['failed'],failed['updated']),(1,0))
            self.assertEqual(calls.open.call_count,1)
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)
            self.assertEqual(connection.execute(receipt_sql,(config['id'],)).fetchone(),good_receipt)
            dashboard.load_source_state(connection,config)
            self.assertEqual(dashboard.source_health_status(config),'ERROR')
            self.assertIn('cached content retained',config['_error'])
            with requests(response(payload(record(items='1.05')),url=config['url'],ETag='"fixed"')), \
                 mock.patch.object(dashboard,'collection_due',return_value=True):
                recovered = dashboard.refresh_once(connection,[config],timeout_seconds=2)
            self.assertEqual((recovered['failed'],recovered['updated']),(0,1))
            identity,stored,read,saved,hidden = connection.execute(
                'SELECT item_id,data,read,saved,hidden FROM items WHERE source_id=?',
                (config['id'],)).fetchone()
            self.assertEqual(identity,cached['_item_id'])
            self.assertEqual((read,saved,hidden),(1,1,1))
            self.assertIn('Material cyber incident',json.loads(stored)['title'])
            self.assertEqual(dashboard.cached_items(connection,config['id']),[])  # Still hidden.
            dashboard.load_source_state(connection,config)
            self.assertEqual(config['_etag'],'"fixed"')
            self.assertFalse(config['_error'])

    def test_previous_parser_receipt_cannot_skip_the_new_integrity_check(self):
        config = source()
        data = payload(record(),record(items='1.05'))
        with mock.patch.object(finance_sources,'PARSER_VERSION','3'):
            old_key = dashboard.source_request_key(config)
        state = {'request_key':old_key,'etag':'"legacy"','cache_available':'1',
                 'content_at':str(dashboard.time.time())}
        public = {'id':'public','type':'rss','url':'https://fixture.invalid/feed'}
        release = {'id':'mistral','type':'index','provider':'mistral-api','url':dashboard.feed_sources.index_url('mistral-api')}
        unaffected = [dashboard.source_request_key(row) for row in (public,release)]
        with mock.patch.object(finance_sources,'PARSER_VERSION','3'):
            self.assertEqual([dashboard.source_request_key(row) for row in (public,release)],unaffected)
        with requests(response(data,url=config['url'])) as calls, \
             self.assertRaisesRegex(ValueError, 'conflicting.*keeping cached content'):
            dashboard.refresh_source(config,state)
        self.assertIsNone(calls.open.call_args.args[0].get_header('If-none-match'))
        self.assertNotEqual(dashboard.source_request_key(config),old_key)

    def test_actual_controller_keeps_saved_filing_and_quits_after_conflicting_refresh(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-filing-integrity-') as directory:
            root = Path(directory)
            config,cache = root/'sources.toml',root/'cache.sqlite3'
            config.write_text('[sec]\ncontact="reader@example.com"\n[[sources]]\nid="filings"\n'
                              'title="Filings fixture"\ntype="sec"\ncik="0001045810"\ngroup=""\n')
            bootstrap = (
                'import dashboard,os\n'
                f'os.environ[dashboard.finance_sources.CONTACT_ENV]={CONTACT!r}\n'
                'calls=0\n'
                'def fetch(*args,**kwargs):\n'
                '    global calls\n    calls+=1\n'
                f'    return {payload()!r} if calls==1 else {payload(record(),record(items="1.05"))!r}\n'
                'dashboard.fetch_url=fetch\n'
                'dashboard.finance_sources.REQUEST_GATE.wait=lambda:None\n'
                'dashboard.main()\n'
                'print("FILING_INTEGRITY_REQUESTS="+str(calls))\n'
            )
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Filings fixture')
                terminal.select_source('filings')
                terminal.read_until(b'DOCUMENT_DESCRIPTION_1')
                terminal.write(b'\t\x1b[Cs')
                terminal.read_until(b'Saved.')
                terminal.write(b'r')
                terminal.read_until(b'conflicting SEC filing metadata')
                terminal.write(b'q')
                terminal.read_until(b'FILING_INTEGRITY_REQUESTS=')
                self.assertEqual(terminal.wait(),0)
                self.assertNotIn(b'Traceback',terminal.output)
                self.assertIn(b'FILING_INTEGRITY_REQUESTS=2',terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                rows = dashboard.cached_items(connection,'filings')
                self.assertEqual(len(rows),1)
                self.assertEqual(rows[0]['_saved'],'1')
                self.assertIn('Results of operations',rows[0]['title'])
                self.assertNotIn('Material cyber incident',rows[0]['body'])


if __name__ == '__main__':
    unittest.main()
