"""Publisher-feed integration regressions; synthetic content, no live requests."""

import contextlib
import curses
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error

import dashboard
from test_dashboard import GridWindow, TerminalHarness
from test_http_cache import headers, requests, response


INTEL_URL = 'https://www.intc.com/news-events/press-releases/rss'
MICROSOFT_URL = 'https://news.microsoft.com/source/tag/press-releases/feed/'
META_URL = 'https://investor.atmeta.com/rss/pressrelease.aspx'
INTEL = b'''<rss version="2.0"><channel><title>Fixture investor notices</title>
<item><title>INTEL_RESULT_NOTICE</title>
<link>https://example.invalid/investor/result</link>
<pubDate>Tue, 06 Oct 26 16:01:00 -0400</pubDate></item>
<item><title>INTEL_TRANSACTION_NOTICE</title>
<link>https://example.invalid/investor/transaction</link>
<pubDate>Tue, 11 Aug 26 02:36:00 -0400</pubDate></item>
</channel></rss>'''
MICROSOFT = b'''<rss version="2.0"
xmlns:content="http://purl.org/rss/1.0/modules/content/"
xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>Fixture company news</title>
<item><title>HYPERSCALER_RESULTS</title><link>https://example.invalid/company/results</link>
<pubDate>Wed, 07 Oct 2026 20:17:43 +0000</pubDate><dc:creator>Fixture publisher</dc:creator>
<category>Company News</category><category>Press releases</category>
<description>SHORT_SUMMARY_MUST_NOT_REPLACE_FULL_BODY</description>
<content:encoded><![CDATA[<p>HYPERSCALER_RESULTS_ONLY: synthetic parser fixture, not reported figures.</p>
<table><tr><th>Fixture metric</th><th>Fixture value</th></tr><tr><td>Sample revenue</td><td>42</td></tr></table>
<p>FULL_RESULTS_END</p>]]></content:encoded></item>
<item><title>Quarterly earnings release date</title><link>https://example.invalid/company/next-date</link>
<pubDate>Tue, 06 Oct 2026 20:08:22 +0000</pubDate>
<content:encoded><![CDATA[<p>SECOND_DISTINCT_BODY: scheduled call notice, not financial results.</p>]]></content:encoded></item>
<item><title>Quarterly earnings release date</title><link>https://example.invalid/company/previous-date</link>
<pubDate>Wed, 08 Jul 2026 20:08:22 +0000</pubDate>
<content:encoded><![CDATA[<p>OLDER_NOTICE_ONLY: a different quarter with its own permalink.</p>]]></content:encoded></item>
</channel></rss>'''

META = b'''<rss version="2.0"><channel><title>Fixture investor headlines</title>
<item><title>META_QUARTER_RESULTS_FIXTURE</title>
<link>https://example.invalid/meta/results-second-quarter</link>
<guid isPermaLink="true">https://example.invalid/meta/results-second-quarter</guid>
<pubDate>Wed, 29 Jul 2026 16:01:00 -0400</pubDate></item>
<item><title>META_CALL_DATE_FIXTURE</title>
<link>https://example.invalid/meta/call-date</link>
<pubDate>Thu, 02 Jul 2026 16:01:00 -0400</pubDate></item>
<item><title>META_QUARTER_RESULTS_FIXTURE</title>
<link>https://example.invalid/meta/results-first-quarter</link>
<pubDate>Wed, 29 Apr 2026 16:01:00 -0400</pubDate></item>
</channel></rss>'''


def configured_sources() -> dict[str, dict[str, str]]:
    return {source['id']: source for source in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))}


class InvestorFeedTests(unittest.TestCase):
    def tearDown(self) -> None:
        dashboard.clear_content_caches()

    def test_defaults_use_advertised_feeds_without_keyword_exclusions(self) -> None:
        configured = configured_sources()
        for identity, url in (('intel-investor', INTEL_URL), ('microsoft-press', MICROSOFT_URL),
                              ('meta-investor', META_URL)):
            with self.subTest(source=identity):
                source = configured[identity]
                self.assertEqual((source['type'], source['url']), ('rss', url))
                self.assertEqual(dashboard.refresh_interval(source), 900)
                for field in dashboard.FILTER_FIELDS:
                    self.assertEqual(json.loads(source[field]), [])

    def test_meta_headlines_keep_publisher_dates_identity_and_article_controls(self) -> None:
        source = configured_sources()['meta-investor']
        fetch = mock.Mock(return_value=META)
        results, call_date, previous = dashboard.source_items(source, fetch)
        fetch.assert_called_once_with(META_URL)
        self.assertTrue(all(item['body'] == '' and item['source'] == source['title']
                            for item in (results, call_date, previous)))
        self.assertEqual(dashboard.timestamp_seconds(results['published']),
                         datetime(2026, 7, 29, 20, 1, tzinfo=timezone.utc).timestamp())
        self.assertEqual(results['title'], previous['title'])
        self.assertNotEqual(dashboard.item_id(source['id'], results),
                            dashboard.item_id(source['id'], previous))
        self.assertEqual(len(dashboard.deduplicate_items([results, previous])), 2)
        self.assertEqual(dashboard.reader_tabs(results, 'post', 'rss'), '[ARTICLE]')
        self.assertIn('Headline-only feed', str(dashboard.preview_lines(results, 90)))

    def test_quiet_meta_feed_reports_fetch_health_separately_from_publication_age(self) -> None:
        source = configured_sources()['meta-investor']
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            dashboard.cache_items(connection, source['id'], dashboard.source_items(source, lambda _: META), 30)
            dashboard.load_source_state(connection, source)
            source['_items'] = dashboard.cached_items(connection, source['id'])
            self.assertEqual(dashboard.source_health_status(source), 'OK')
            self.assertLess(float(source['_newest_at']), float(source['_checked_at']))
            health = dashboard.html_to_text(dashboard.source_health_item(source, dashboard.time.time())['body'])
            self.assertIn('Newest published post', health)
            self.assertIn('A quiet feed is not a fetch failure', health)
            self.assertIn('does not guarantee full topic coverage', health)

    def test_meta_304_retains_headlines_read_save_hide_flags_without_parsing(self) -> None:
        source = configured_sources()['meta-investor']
        with requests(response(META, url=META_URL, ETag='"fixture-meta"')):
            initial = dashboard.refresh_source(source)
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            dashboard.cache_items(connection, source['id'], initial.items, 30, initial)
            saved, hidden, _ = dashboard.cached_items(connection, source['id'])
            dashboard.set_item_flag(connection, source['id'], saved, 'read', True)
            dashboard.set_item_flag(connection, source['id'], saved, 'saved', True)
            dashboard.set_item_flag(connection, source['id'], hidden, 'hidden', True)
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            dashboard.load_source_state(connection, source)
            state = {field: source.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}
            unchanged = urllib.error.HTTPError(META_URL, 304, 'Not Modified',
                                               headers(ETag='"fixture-meta"'), io.BytesIO())
            body = unchanged.fp
            with requests(unchanged) as opener, mock.patch.object(dashboard.ET, 'fromstring') as parse:
                update = dashboard.refresh_source(source, state)
                self.assertEqual(opener.open.call_args.args[0].get_header('If-none-match'), '"fixture-meta"')
                parse.assert_not_called()
            self.assertIsNone(update.items)
            self.assertTrue(body.closed)
            dashboard.record_source_unchanged(connection, source['id'], update)
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)
            remaining = dashboard.cached_items(connection, source['id'])
            self.assertEqual((remaining[0]['_read'], remaining[0]['_saved']), ('1', '1'))
            self.assertNotIn(hidden['_item_id'], {item['_item_id'] for item in remaining})

    def test_meta_reader_clears_previous_results_body_at_both_widths(self) -> None:
        configured = configured_sources()
        layout = dashboard.ReaderLayout()
        for width in (180, 96):
            for identity, payload, expected, absent in (
                ('microsoft-press', MICROSOFT, 'HYPERSCALER_RESULTS_ONLY', 'META_QUARTER_RESULTS_FIXTURE'),
                ('meta-investor', META, 'Headline-only feed', 'HYPERSCALER_RESULTS_ONLY'),
                ('microsoft-press', MICROSOFT, 'HYPERSCALER_RESULTS_ONLY', 'Headline-only feed'),
            ):
                items = dashboard.source_items(configured[identity], lambda _: payload)
                source = {**configured[identity], '_items': items}
                window = GridWindow(width, 34)
                with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                    dashboard.draw(window, [source], 0, items, 0, 0, '', 'preview', 'post', [],
                                   reader_action=1, reader_layout=layout)
                _, items_end = dashboard.pane_layout(width)
                reader = '\n'.join(window.line(row)[items_end + 2:] for row in range(2, 31))
                self.assertIn(expected, reader)
                self.assertNotIn(absent, reader)
                self.assertIn('COPY LINK', '\n'.join(window.line(row) for row in range(34)))

    def test_real_curses_meta_headlines_navigation_and_saved_state_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / 'dashboard.toml', Path(directory) / 'cache.sqlite3'
            config.write_text(f'[[sources]]\nid="meta-investor"\ntitle="Meta Investor Fixture"\n'
                              f'type="rss"\nurl="{META_URL}"\nrefresh_minutes=15\n')
            bootstrap = ('import dashboard\n'
                         f'dashboard.fetch_url=lambda url, **kwargs: {META!r}\n'
                         'dashboard.main()\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Meta Investor Fixture')
                terminal.select_source('meta-investor')
                terminal.read_until(b'META_QUARTER_RESULTS_FIXTURE')
                terminal.read_until(b'Headline-only feed')
                terminal.write(b'\t\x1b[B')
                terminal.read_until(b'META_CALL_DATE_FIXTURE')
                terminal.write(b'\x1b[C\x1b[C\x1b[Ds')
                terminal.read_until(b'Saved')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(len(dashboard.cached_items(connection, 'meta-investor')), 3)
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM items WHERE saved=1').fetchone()[0], 1)

    def test_headline_only_investor_notices_keep_real_two_digit_year_dates(self) -> None:
        source = configured_sources()['intel-investor']
        fetch = mock.Mock(return_value=INTEL)
        result, transaction = dashboard.source_items(source, fetch)
        fetch.assert_called_once_with(INTEL_URL)
        self.assertEqual((result['body'], transaction['body']), ('', ''))
        self.assertEqual(result['source'], source['title'])
        self.assertEqual(dashboard.timestamp_seconds(result['published']),
                         datetime(2026, 10, 6, 20, 1, tzinfo=timezone.utc).timestamp())
        self.assertIn('Headline-only feed', str(dashboard.preview_lines(result, 90)))
        self.assertNotIn('HYPERSCALER_RESULTS_ONLY', str(dashboard.preview_lines(transaction, 90)))

    def test_full_company_body_categories_author_and_end_marker_are_preserved(self) -> None:
        source = configured_sources()['microsoft-press']
        fetch = mock.Mock(return_value=MICROSOFT)
        result, notice, older = dashboard.source_items(source, fetch)
        fetch.assert_called_once_with(MICROSOFT_URL)
        self.assertIn('FULL_RESULTS_END', result['body'])
        self.assertNotIn('SHORT_SUMMARY_MUST_NOT_REPLACE_FULL_BODY', result['body'])
        self.assertEqual(json.loads(result['categories']), ['Company News', 'Press releases'])
        self.assertEqual(result['author'], 'Fixture publisher')
        self.assertIn('SECOND_DISTINCT_BODY', notice['body'])
        self.assertNotIn('HYPERSCALER_RESULTS_ONLY', notice['body'])
        self.assertIn('OLDER_NOTICE_ONLY', older['body'])
        self.assertTrue(all(item['source'] == source['title'] for item in (result, notice, older)))

    def test_repeated_earnings_notice_titles_do_not_collapse_different_quarters(self) -> None:
        source = configured_sources()['microsoft-press']
        _, notice, older = dashboard.source_items(source, lambda _: MICROSOFT)
        self.assertEqual(notice['title'], older['title'])
        self.assertNotEqual(dashboard.item_id(source['id'], notice), dashboard.item_id(source['id'], older))
        self.assertEqual(len(dashboard.deduplicate_items([notice, older])), 2)

    def test_reader_replaces_full_results_with_headline_only_content_at_both_widths(self) -> None:
        configured = configured_sources()
        microsoft = dashboard.source_items(configured['microsoft-press'], lambda _: MICROSOFT)
        intel = dashboard.source_items(configured['intel-investor'], lambda _: INTEL)
        layout = dashboard.ReaderLayout()
        for width in (180, 96):
            for identity, items, expected, absent in (
                ('microsoft-press', microsoft, 'HYPERSCALER_RESULTS_ONLY', 'Headline-only feed'),
                ('intel-investor', intel, 'Headline-only feed', 'HYPERSCALER_RESULTS_ONLY'),
                ('microsoft-press', microsoft[1:], 'SECOND_DISTINCT_BODY', 'HYPERSCALER_RESULTS_ONLY'),
            ):
                with self.subTest(width=width, source=identity, item=expected):
                    window = GridWindow(width, 34)
                    source = {**configured[identity], '_items': items, '_checked_at': '1', '_error': ''}
                    with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                        dashboard.draw(window, [source], 0, items, 0, 0, 'Synthetic feed check',
                                       'preview', 'post', [], reader_action=1, reader_layout=layout)
                    _, items_end = dashboard.pane_layout(width)
                    reader = '\n'.join(window.line(row)[items_end + 2:] for row in range(2, 31))
                    self.assertIn(expected, reader)
                    self.assertNotIn(absent, reader)
                    self.assertIn('COPY LINK', '\n'.join(window.line(row) for row in range(34)))

    def test_conditional_refresh_preserves_full_body_and_read_save_flags(self) -> None:
        source = configured_sources()['microsoft-press']
        with requests(response(MICROSOFT, url=MICROSOFT_URL, ETag='"fixture-one"',
                               Last_Modified='Fri, 09 Oct 2026 15:44:03 GMT')):
            initial = dashboard.refresh_source(source)
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            dashboard.cache_items(connection, source['id'], initial.items, 30, initial)
            saved = dashboard.cached_items(connection, source['id'])[0]
            dashboard.set_item_flag(connection, source['id'], saved, 'read', True)
            dashboard.set_item_flag(connection, source['id'], saved, 'saved', True)
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            dashboard.load_source_state(connection, source)
            state = {field: source.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}
            body = io.BytesIO()
            unchanged = urllib.error.HTTPError(MICROSOFT_URL, 304, 'Not Modified', headers(), body)
            with requests(unchanged) as opener, mock.patch.object(dashboard.ET, 'fromstring',
                    side_effect=AssertionError('unchanged feed parsed again')):
                update = dashboard.refresh_source(source, state)
            self.assertEqual(opener.open.call_args.args[0].get_header('If-none-match'), '"fixture-one"')
            self.assertIsNone(update.items)
            self.assertTrue(body.closed)
            dashboard.record_source_unchanged(connection, source['id'], update)
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)
            saved = dashboard.cached_items(connection, source['id'])[0]
            self.assertEqual((saved['_read'], saved['_saved']), ('1', '1'))
            self.assertIn('FULL_RESULTS_END', saved['body'])

    def test_feed_error_preserves_both_publishers_and_successful_refresh_preserves_flags(self) -> None:
        configured = configured_sources()
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            for identity, payload in (('intel-investor', INTEL), ('microsoft-press', MICROSOFT)):
                source = configured[identity]
                items = dashboard.source_items(source, lambda _: payload)
                dashboard.cache_items(connection, identity, items, 30)
                saved = dashboard.cached_items(connection, identity)[0]
                dashboard.set_item_flag(connection, identity, saved, 'read', True)
                dashboard.set_item_flag(connection, identity, saved, 'saved', True)
            before = connection.execute('SELECT * FROM items ORDER BY source_id, item_id').fetchall()
            with requests(response(b'<html>Unavailable</html>', url=INTEL_URL)), self.assertRaises(ValueError):
                dashboard.refresh_source(configured['intel-investor'])
            dashboard.record_source_error(connection, 'intel-investor', 'Fixture upstream failure')
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY source_id, item_id').fetchall(), before)
            updated = dashboard.source_items(configured['microsoft-press'], lambda _: MICROSOFT)
            dashboard.cache_items(connection, 'microsoft-press', updated, 30)
            saved = dashboard.cached_items(connection, 'microsoft-press')[0]
            self.assertEqual((saved['_read'], saved['_saved']), ('1', '1'))
            self.assertEqual(len(dashboard.cached_items(connection, 'intel-investor')), 2)

    def test_real_curses_uses_both_feeds_and_reader_navigation_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / 'dashboard.toml', Path(directory) / 'cache.sqlite3'
            config.write_text(f'[[sources]]\nid="intel-investor"\ntitle="Intel Investor Fixture"\n'
                              f'type="rss"\nurl="{INTEL_URL}"\nrefresh_minutes=15\n'
                              f'[[sources]]\nid="microsoft-press"\ntitle="Microsoft Press Fixture"\n'
                              f'type="rss"\nurl="{MICROSOFT_URL}"\nrefresh_minutes=15\n')
            bootstrap = ('import dashboard\n'
                         f'payloads={{{INTEL_URL!r}:{INTEL!r},{MICROSOFT_URL!r}:{MICROSOFT!r}}}\n'
                         'dashboard.fetch_url=lambda url, **kwargs: payloads[url]\n'
                         'dashboard.main()\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                # curses may reuse the existing "Refresh" prefix rather than
                # transmit a whole status line. Wait for its new batch suffix.
                terminal.read_until(b'2 sources checked; 2 updated.')
                terminal.select_source('microsoft-press')
                terminal.read_until(b'HYPERSCALER_RESULTS_ONLY')
                terminal.write(b'\t\x1b[B')
                terminal.read_until(b'SECOND_DISTINCT_BODY')
                terminal.write(b'\x1b[C\x1b[C\x1b[C')
                terminal.read_until(b'COPY LINK')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(len(dashboard.cached_items(connection, 'intel-investor')), 2)
                microsoft = dashboard.cached_items(connection, 'microsoft-press')
                self.assertEqual(len(microsoft), 3)
                self.assertIn('FULL_RESULTS_END', microsoft[0]['body'])


if __name__ == '__main__':
    unittest.main()
