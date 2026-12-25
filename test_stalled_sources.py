"""A source that has been failing for days is named, not only counted."""
import unittest
import urllib.error
from unittest import mock

import dashboard

NOW = 1791676800.0
DAY = 86400


def source(title='Publisher', days=0.0, error='HTTP Error 404', **extra):
    return {'id': title.casefold(), 'title': title, 'type': 'rss', 'url': 'https://fixture.invalid/feed', 'refresh_minutes': '15',
            '_error': error, '_refreshed_at': str(NOW - days * DAY), '_checked_at': str(NOW - 5), '_items': [], **extra}


class StalledSourceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(dashboard.time, 'time', return_value=NOW))

    def test_only_failing_unpaused_sources_past_the_threshold_count(self):
        self.assertEqual(dashboard.stalled_days(source(days=2.9)), 0)
        self.assertEqual(dashboard.stalled_days(source(days=3)), 3)
        self.assertEqual(dashboard.stalled_days(source(days=40, error='')), 0)
        self.assertEqual(dashboard.stalled_days(source(days=40, paused='True')), 0)
        for value in ('', None, 'nan', 'inf', 'x', str(NOW + DAY)):
            self.assertEqual(dashboard.stalled_days(source(_refreshed_at=value)), 0)

    def test_status_names_the_longest_silent_source_only_when_wide(self):
        sources = [source('Recent', 4), source('通义千问', 40), source('Fine', 0, error='')]
        self.assertEqual(dashboard.warning_label(sources, 150), '2 source warnings (通义千问 silent 40d) · i Health')
        self.assertEqual(dashboard.warning_label(sources, 100), '2 source warnings · i Health')
        self.assertEqual(dashboard.warning_label([source('Brief', 1)], 150), '1 source warning · i Health')
        self.assertEqual(dashboard.warning_label([source('Fine', 0, error='')], 150), '')

    def test_health_explains_a_long_failure_and_the_reddit_shutdown(self):
        body = dashboard.html_to_text(dashboard.source_health_item(source(days=12), NOW)['body'])
        self.assertIn('Not updating for 12 days.', body)
        self.assertNotIn('Reddit', body)
        reddit = source(days=12, url='https://www.reddit.com/r/owned/.rss')
        body = dashboard.html_to_text(dashboard.source_health_item(reddit, NOW)['body'])
        self.assertIn('paused = true', body)
        self.assertNotIn('publisher probably changed', body)
        fresh = dashboard.html_to_text(dashboard.source_health_item(source(days=1), NOW)['body'])
        self.assertNotIn('Not updating', fresh)


if __name__ == '__main__':
    unittest.main()
