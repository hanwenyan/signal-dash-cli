"""Optional article checks must not be confused with feed or event coverage."""
from contextlib import closing
import copy
import curses
import json
import sqlite3
import unittest
from unittest import mock

import dashboard
import financial_articles as articles
from test_dashboard import GridWindow
from test_financial_articles import MISTRAL, NOW, post


def raw(*outcomes):
    values = {}
    for number, (age, ok) in enumerate(outcomes):
        item = post(number)
        values[item['url'], '0' * 64] = {'url': item['url'], 'title': '0' * 64, 'label': '',
                                        'checked': NOW - age, 'ok': ok}
    return articles._dump(values)


def source(cache='', **extra):
    return {**MISTRAL, '_finance_articles': cache, '_refreshed_at': str(NOW - 60),
            '_checked_at': str(NOW - 60), '_newest_at': str(NOW - 86400), '_newest_published': '2026-10-15',
            '_item_count': '1', '_items': [], 'refresh_minutes': '360', **extra}


class ArticleHealthTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def text(self, current, now=NOW):
        return dashboard.html_to_text(dashboard.source_health_item(current, now)['body'])

    def test_feed_ok_and_failed_article_checks_have_separate_first_page_statuses(self):
        current = source(raw((60, True), (120, False)))
        row = dashboard.source_health_item(current, NOW)
        text = dashboard.html_to_text(row['body'])
        self.assertTrue(row['title'].startswith('OK'))
        self.assertIn('Status: OK', text)
        self.assertIn('Extra financial checks: 1 unavailable.', text)
        self.assertNotIn('Last error:', text)
        self.assertIn('not every post or retained item hint', text)

    def test_due_counts_follow_distinct_success_and_failure_retry_boundaries(self):
        current = source(raw((articles.CACHE_SECONDS - 1, True), (articles.CACHE_SECONDS, True),
                             (articles.FAILURE_SECONDS - 1, False), (articles.FAILURE_SECONDS, False)))
        text = self.text(current)
        self.assertIn('2 unavailable.', text)
        self.assertIn('Rechecks due in the stored cache: 2.', text)
        self.assertIn('2-page cap', text)
        self.assertIn('6-hour failure retry delay', text)

    def test_missing_corrupt_and_oversized_cache_are_unknown_not_complete_or_errors(self):
        for cache in ('', '{', '[]', 'X' * (articles.MAX_CACHE_BYTES + 1),
                      json.dumps({'version': 'obsolete', 'entries': []}),
                      json.dumps({'version': '1', 'entries': [None] * 65})):
            with self.subTest(length=len(cache)):
                text = self.text(source(cache))
                self.assertIn('no usable stored results', text)
                self.assertIn('recheck schedule: not recorded', text)
                self.assertNotIn('Rechecks due in the stored cache: 0', text)

    def test_future_check_times_do_not_claim_a_fresh_or_due_retry_schedule(self):
        text = self.text(source(raw((-3600, True), (articles.FAILURE_SECONDS, False))))
        self.assertIn('Extra financial checks: timing unknown.', text)
        self.assertIn('Check the clock', text)
        self.assertNotIn('Rechecks due in the stored cache:', text)

    def test_corrupt_clock_or_huge_integer_timestamps_cannot_crash_optional_diagnostics(self):
        current = source(raw((1, True)))
        for now in (None, 'invalid', float('nan'), float('inf'), -1, True, 1 << 2048):
            with self.subTest(kind=type(now).__name__):
                summary, details = articles.health(current, now)
                self.assertIn('timing unknown', summary)
        value = json.loads(current['_finance_articles'])
        value['entries'][0]['checked'] = 1 << 2048
        malformed = json.dumps(value)
        self.assertEqual(articles._load(malformed, NOW), {})
        self.assertIn('no usable stored results', self.text(source(malformed)))

    def test_disabled_checks_and_unsupported_sources_do_not_parse_or_enable_extra_work(self):
        with mock.patch.object(articles, '_load', side_effect=AssertionError('must not inspect unused cache')):
            text = self.text(source('PRIVATE_CACHE', financial_articles='False'))
            self.assertIn('Extra financial checks: off.', text)
            self.assertIn('manual refresh does not enable', text)
            for current in ({**source(), 'url': 'https://fixture.invalid/feed'},
                            {**source(), 'type': 'gmail'}, {**source(), 'group': 'Daily brief'}):
                self.assertIsNone(articles.health(current, NOW))

    def test_maximum_cache_count_remains_a_cache_count_not_a_coverage_percentage(self):
        text = self.text(source(raw(*[(60, True)] * 64)))
        self.assertIn('Extra financial checks: 64 stored results.', text)
        self.assertIn('at most 64 stored checks', text)
        self.assertNotIn('%', text)
        self.assertNotIn('64/64', text)

    def test_diagnostics_do_not_fetch_media_change_cache_flags_or_expose_private_fields(self):
        with closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, MISTRAL['id'], [post()], 30)
            selected = dashboard.cached_items(connection, MISTRAL['id'])[0]
            for flag in ('read', 'saved', 'hidden'):
                dashboard.set_item_flag(connection, MISTRAL['id'], selected, flag, True)
            before = connection.execute('SELECT * FROM items').fetchall()
            current = source(raw((60, False)), _sec_contact='PRIVATE_CONTACT', credentials='PRIVATE_PATH')
            original = copy.deepcopy(current)
            with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('no requests')), \
                 mock.patch.object(articles, 'fetch_article', side_effect=AssertionError('no article reads')):
                connection.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY if action in
                    (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE) else sqlite3.SQLITE_OK)
                try:
                    text = self.text(current)
                finally:
                    connection.set_authorizer(None)
            self.assertEqual(current, original)
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(), before)
            self.assertNotIn('PRIVATE_', text)
            self.assertNotIn('fixture-', text)

    def test_warning_and_controls_are_visible_at_96_120_and_180_columns(self):
        for width in (96, 120, 180):
            with self.subTest(width=width), \
                 mock.patch.object(dashboard.time, 'time', return_value=NOW), \
                 mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                sources = [source(raw((60, False)))]
                dashboard.add_combined_views(sources)
                selected = next(index for index, row in enumerate(sources) if row.get('view') == 'health')
                rows = sources[selected]['_items']
                grid = GridWindow(width, 24)
                dashboard.draw(grid, sources, selected, rows, 0, 0, 'Owned scene', 'items', 'post', [])
                left = dashboard.pane_layout(width)[1] + 2
                reader = '\n'.join(grid.line(row)[left:] for row in range(2, 22))
                self.assertIn('Extra financial checks: 1 unavailable.', reader)
                self.assertIn('r Refresh', grid.line(23))
                self.assertIn('i Health', grid.line(23))
                self.assertIn('q Quit', grid.line(23))


if __name__ == '__main__':
    unittest.main()
