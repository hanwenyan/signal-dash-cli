"""Quarterly metadata must not invent release dates, fetch PDFs or lose flags."""
import contextlib
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard
import feed_sources
import financial_reports
from item_store import BodyStore, item_body
from test_dashboard import GridWindow, TerminalHarness

BASE = 'https://nvidianews.nvidia.com/news/'


def report(identity=1, year=2027, quarter='Second Quarter', **values):
    return {'ReportId': identity, 'ReportYear': year, 'ReportSubType': quarter, 'LanguageId': 1,
            'ReportDate': '06/30/2027 00:00:00', 'ReportTitle': 'CATALOGUE_TITLE_NOT_CONTENT',
            'Documents': [{'DocumentCategory': 'news', 'LanguageId': 1, 'DocumentPath': BASE + f'fixture-results-{identity}'},
                          {'DocumentCategory': 'cfo', 'DocumentPath': 'https://fixture.invalid/must-not-fetch.pdf',
                           'ThumbnailPath': 'https://fixture.invalid/must-not-fetch.png'}], **values}


def packet(*reports):
    return json.dumps({'GetFinancialReportListResult': list(reports)}).encode()


def source():
    return {'id': 'nvidia-results', 'title': 'NVIDIA · Financial Results', 'type': 'index',
            'provider': 'nvidia-results', 'url': financial_reports.RESULT_URLS['nvidia-results'],
            'group': 'Business & finance'}


class FinancialReportTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_one_bounded_metadata_fetch_without_pdf_article_media_or_account(self):
        fetch = mock.Mock(return_value=packet(report()))
        items = dashboard.source_items(source(), fetch)
        fetch.assert_called_once_with(financial_reports.RESULT_URLS['nvidia-results'])
        self.assertIn('pageSize=4', fetch.call_args.args[0])
        self.assertFalse({'image', 'images', 'video'} & items[0].keys())
        self.assertNotIn('must-not-fetch', repr(items))
        self.assertEqual(items[0]['title'], 'NVIDIA · FY2027 Q2 financial results')

    def test_period_catalogue_date_fetch_time_and_title_are_not_publication_dates(self):
        for date in ('06/30/2027 00:00:00', '2026-10-12T01:00:00Z', 'malformed', None, {'x': 3}):
            with self.subTest(date=date), mock.patch.object(dashboard.time, 'time', return_value=1791800000):
                row = dashboard.source_items(source(), lambda _: packet(report(ReportDate=date)))[0]
                self.assertEqual(row['published'], '')
                self.assertEqual(row['_financial_period'], 'FY2027 Q2')
                self.assertNotIn('CATALOGUE_TITLE', row['body'])
                self.assertIn('not publication dates', row['body'])
                self.assertFalse(dashboard.relative_timestamp(row['published']))

    def test_publisher_order_is_preserved_even_if_catalogue_dates_are_poisoned(self):
        rows = financial_reports.parse_results('nvidia-results', packet(report(1, ReportDate='1900-01-01'), report(2, ReportDate='2099-01-01')))
        self.assertEqual([row['_announcement_id'] for row in rows], ['1', '2'])

    def test_future_empty_placeholder_does_not_become_an_announcement(self):
        rows = financial_reports.parse_results('nvidia-results', packet(report(2, quarter='Third Quarter', Documents=[]), report(1)))
        self.assertEqual([row['_announcement_id'] for row in rows], ['1'])
        with self.assertRaisesRegex(ValueError, 'no results notices'):
            financial_reports.parse_results('nvidia-results', packet(report(Documents=[])))

    def test_invalid_metadata_limits_and_changed_schema_fail_the_whole_snapshot(self):
        for payload in (b'{}', b'[]', b'<html>Challenge</html>', b'{', packet(), packet(*[report(n) for n in range(1, 6)])):
            with self.subTest(payload=payload[:90]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                financial_reports.parse_results('nvidia-results', payload)
        with mock.patch.object(financial_reports, 'MAX_BYTES', 1), self.assertRaisesRegex(ValueError, '256 KiB'):
            financial_reports.parse_results('nvidia-results', packet(report()))
        with self.assertRaisesRegex(ValueError, 'unknown'):
            financial_reports.parse_results('unknown', packet(report()))

    def test_one_bad_record_does_not_silently_drop_another_results_notice(self):
        cases = (None, report(True), report(0), report(2**63), report(year=True), report(year=2101),
                 report(quarter='Annual Report'), report(quarter=None), report(LanguageId=2), report(LanguageId=True),
                 report(Documents={}), report(Documents=[None]), report(Documents=[{}] * 33))
        for bad in cases:
            with self.subTest(record=bad), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                financial_reports.parse_results('nvidia-results', packet(report(10), bad))

    def test_notice_url_allowlist_blocks_controls_traversal_credentials_ports_and_foreign_hosts(self):
        good = BASE + 'fixture-results'
        self.assertEqual(financial_reports.result_url(good + '?utm_source=test#part'), good)
        self.assertEqual(financial_reports.result_url(good + '/'), good)
        for bad in (None, 7, '', good.replace('https:', 'http:'), good.replace('nvidianews.nvidia.com', 'evil.invalid'),
                    good.replace('https://', 'https://user:pass@'), good.replace('https://', 'https://@'),
                    good.replace('.com/', '.com:443/'), good.replace('/news/', '/news/../'),
                    good.replace('/news/', '/news/%2e%2e/'), '\n' + good, good + '\x1b', good.replace('/news/', '/files/'),
                    'https://nvidianews.nvidia.com/news/' + 'x' * 257):
            with self.subTest(url=bad):
                self.assertEqual(financial_reports.result_url(bad), '')

    def test_bad_news_links_language_and_conflicts_keep_cached_notices(self):
        good = report()
        for change in ({'DocumentPath': 'https://evil.invalid/news/foo'}, {'LanguageId': True}):
            bad = copy.deepcopy(good)
            bad['Documents'][0].update(change)
            with self.assertRaisesRegex(ValueError, 'keeping cached content'):
                financial_reports.parse_results('nvidia-results', packet(report(10), bad))
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            financial_reports.parse_results('nvidia-results', packet(good, report(year=2026)))
        duplicate = financial_reports.parse_results('nvidia-results', packet(good, good))
        self.assertEqual(len(duplicate), 1)
        bad = copy.deepcopy(good)
        bad['Documents'].append({'DocumentCategory': 'news', 'LanguageId': 1, 'DocumentPath': BASE + 'other-results'})
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            financial_reports.parse_results('nvidia-results', packet(bad))

    def test_public_default_is_finance_topic_and_keeps_existing_news_source(self):
        sources = {row['id']: row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))}
        row = sources['nvidia-results']
        self.assertEqual((row['type'], row['provider'], row['group']), ('index', 'nvidia-results', 'Business & finance'))
        self.assertEqual(dashboard.refresh_interval(row), 900)
        self.assertIn('nvidia-news', sources)

    def test_cache_refresh_owns_body_period_flags_identity_and_keeps_undated_in_its_topic(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            config = source()
            first = dashboard.source_items(config, lambda _: packet(report()))
            dashboard.cache_items(connection, config['id'], first)
            original = dashboard.cached_items(connection, config['id'])[0]
            identity = original['_item_id']
            dashboard.set_item_flag(connection, config['id'], original, 'saved', True)
            dashboard.set_item_flag(connection, config['id'], original, 'read', True)
            refreshed = dashboard.source_items(config, lambda _: packet(report(2, quarter='Third Quarter'), report()))
            dashboard.cache_items(connection, config['id'], refreshed)
            with contextlib.closing(BodyStore(connection)) as bodies, contextlib.closing(dashboard.make_queue_store(connection, [config], bodies)) as store:
                rows = store.rows(source_id=config['id'])
                self.assertEqual(rows[1]['_item_id'], identity)
                self.assertEqual((rows[1]['_read'], rows[1]['_saved']), ('1', '1'))
                self.assertIn('FY2027 Q3', item_body(rows[0]))
                self.assertNotIn('FY2027 Q2', item_body(rows[0]))
                self.assertEqual(len(store.rows(view='today')), 0)
                self.assertEqual(len(store.rows(view='topic:business & finance')), 2)
                self.assertEqual(connection.execute('SELECT queue_time FROM items').fetchall(), [(None,), (None,)])

    def test_notice_renderer_and_health_are_explicit_about_missing_publication_dates(self):
        row = dashboard.source_items(source(), lambda _: packet(report()))[0]
        for width in (96, 180):
            window = GridWindow(width, 24)
            with mock.patch.multiple(dashboard.curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                dashboard.draw(window, [source()], 0, [row], 0, 0, 'Generated report', 'preview', 'post', [])
            start = dashboard.pane_layout(width)[1] + 2
            reader = ' '.join(' '.join(window.line(y)[start:].split()) for y in range(2, 21))
            self.assertIn('FY2027 Q2', reader)
            self.assertNotIn('06/30/2027', reader)
        self.assertIn('catalogue dates are not announcement dates', dashboard.source_health_item(source(), 1791800000)['body'])

    def test_real_pty_source_and_failure_keep_saved_results_notice_and_responsive_quit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, cache = root / 'sources.toml', root / 'fixture.sqlite3'
            config.write_text('[[sources]]\nid="nvidia-results"\ntitle="Results fixture"\ntype="index"\nprovider="nvidia-results"\ngroup="Business & finance"\n')
            bootstrap = ('import dashboard\ncalls=0\n'
                'def fetch(*args,**kwargs):\n    global calls\n    calls+=1\n'
                f'    return {packet(report())!r} if calls==1 else b"<html>Schema changed</html>"\n'
                'dashboard.fetch_url=fetch\ndashboard.main()\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Results fixture')
                terminal.select_source('nvidia-results')
                terminal.read_until(b'FY2027 Q2')
                terminal.write(b'\t\x1b[Cs')
                terminal.read_until(b'Saved.')
                terminal.write(b'r')
                terminal.read_until(b'keeping cached content')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
                self.assertNotIn(b'Traceback', terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                rows = dashboard.cached_items(connection, 'nvidia-results')
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['_saved'], '1')


if __name__ == '__main__':
    unittest.main()
