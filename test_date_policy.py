"""Publication precision, timezone independence and Today boundaries; offline only."""
import curses
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import dashboard
import date_rules
import queue_search
import queue_store
from item_store import BodyStore, item_body
from test_dashboard import GridWindow

NOW = datetime(2026, 10, 11, 16, tzinfo=timezone.utc).timestamp()
MIDNIGHT = datetime(2026, 10, 12, tzinfo=timezone.utc).timestamp()


def story(title, published='', **values):
    return {'title': title, 'published': published, 'body': f'{title}_OWN_COMPLETE_END', **values}


class PublicationDateTests(unittest.TestCase):
    def test_naive_dates_and_datetimes_use_utc_ordering_not_local_timezone(self):
        script = '''import dashboard, json, time
from datetime import datetime, timezone
time.tzset()
now = datetime(2026,10,11,16,tzinfo=timezone.utc)
values = ['2026-10-10','2026-10-10T16:00:00','Sat, 10 Oct 2026 16:00:00',
          '2026-10-10T09:00:00-07:00','2026-03-08T02:30:00',
          '2026-11-01T01:30:00','1969-12-31T23:59:00Z','1970-01-01']
print(json.dumps([(value,dashboard.timestamp_seconds(value),dashboard.relative_timestamp(value,now)) for value in values]))
'''
        results = []
        for zone in ('UTC', 'America/Los_Angeles', 'Asia/Tokyo', 'Pacific/Auckland'):
            with self.subTest(zone=zone):
                result = subprocess.run([sys.executable, '-c', script], cwd=Path(dashboard.__file__).parent,
                                        env={**os.environ, 'TZ': zone}, capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                results.append(json.loads(result.stdout))
        self.assertTrue(all(result == results[0] for result in results))
        self.assertEqual(results[0][0][1:], [NOW - 40 * 3600, '1d'])
        self.assertEqual(results[0][1][1], results[0][2][1])
        self.assertEqual(results[0][2][1], results[0][3][1])
        self.assertEqual(results[0][-2][1], -60)
        self.assertEqual(results[0][-1][1], 0)

    def test_explicit_offsets_and_dst_fold_are_real_distinct_instants(self):
        self.assertEqual(date_rules.seconds('2026-10-11T21:45:00+05:45'), NOW)
        first = date_rules.seconds('2026-11-01T01:30:00-07:00')
        second = date_rules.seconds('2026-11-01T01:30:00-08:00')
        self.assertEqual(second - first, 3600)

    def test_invalid_or_missing_dates_remain_unknown_and_do_not_crash(self):
        for value in ('', None, 0, 'bad', '2026-02-30', '10000-01-01', '0000-01-01',
                      '2026-10-11T25:00:00Z', '2026-10-11T16:00:00+25:00'):
            with self.subTest(value=value):
                self.assertIsNone(date_rules.seconds(value))
                self.assertFalse(date_rules.in_today(value, None, NOW))

    def test_day_only_labels_never_invent_hours_for_an_unknown_time(self):
        now = datetime.fromtimestamp(NOW, timezone.utc)
        for value, expected in (('2026-10-11', 'now'), ('2026-10-10', '1d'),
                                ('2026-08-13', '59d'), ('2026-10-12', 'now')):
            with self.subTest(value=value):
                self.assertEqual(dashboard.relative_timestamp(value, now), expected)
                self.assertEqual(dashboard.relative_timestamp(value, now.replace(tzinfo=None)), expected)
        self.assertEqual(dashboard.relative_timestamp('2026-10-11T15:00:00Z', now), '1h')

    def test_today_includes_overlapping_days_but_not_a_day_ending_at_cutoff(self):
        value = '2026-10-10'
        stamp = date_rules.seconds(value)
        end = date_rules.until(value, stamp)
        self.assertEqual(end - stamp, 86400)
        self.assertTrue(date_rules.in_today(value, stamp, end - .001))
        self.assertFalse(date_rules.in_today(value, stamp, end))
        exact = value + 'T00:00:00Z'
        self.assertTrue(date_rules.in_today(exact, stamp, stamp))
        self.assertFalse(date_rules.in_today(exact, stamp, stamp + .001))


class DayQueueTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.connection = dashboard.open_cache(Path(self.directory.name) / 'fixture.sqlite3')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.sources = [
            {'id': 'a', 'title': 'A', 'type': 'rss', 'exclude_title_terms': '["noise"]'},
            {'id': 'b', 'title': 'B', 'type': 'rss'},
            {'id': 'local', 'title': 'Local', 'type': 'local'},
        ]
        dashboard.cache_items(self.connection, 'a', [story('Yesterday', '2026-10-10'),
            story('Old', '2026-10-09'), story('Exact old', '2026-10-10T12:00:00Z'),
            story('Exact cutoff', '2026-10-10T16:00:00Z'), story('Missing'),
            story('Noise day', '2026-10-10'), story('Future day', '2026-10-12')])
        dashboard.cache_items(self.connection, 'local', [story('Local day', '2026-10-11')])
        with mock.patch.object(queue_store.time, 'time', return_value=NOW):
            self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.addCleanup(dashboard.clear_content_caches)

    def expected(self, now):
        sources = [{**source, '_items': dashboard.cached_items(self.connection, source['id'])} for source in self.sources]
        for source in sources:
            dashboard.apply_source_filters(source)
        return dashboard.view_items('today', sources, now)

    def test_page_badge_and_oracle_agree_across_exact_and_day_boundaries_and_clock_rollback(self):
        rows = self.store.rows(view='today')
        source_rows = self.store.rows(source_id='a')
        original = source_rows[0]
        source_token = source_rows.token
        self.assertEqual({row['title'] for row in rows}, {'Yesterday', 'Exact cutoff', 'Future day'})
        self.assertIn('Missing', [row['title'] for row in self.store.rows(view='unread')])
        for now in (NOW, NOW + .001, MIDNIGHT - .001, MIDNIGHT, MIDNIGHT + .001, NOW, NOW - 86400):
            with self.subTest(now=now):
                self.store.tick(now)
                expected = self.expected(now)
                self.assertEqual([row['title'] for row in rows], [row['title'] for row in expected])
                self.assertEqual((len(rows), rows.unread_count), (len(expected), len(expected)))
                self.assertEqual(source_rows.token, source_token)
                self.assertIs(source_rows[0], original)

    def test_duplicate_day_member_expires_without_stale_representative_or_unread_badge(self):
        shared = 'https://fixture.invalid/shared'
        dashboard.cache_items(self.connection, 'a', [story('Day member', '2026-10-10', url=shared)])
        dashboard.cache_items(self.connection, 'b', [story('Exact member', '2026-10-11T02:00:00Z', url=shared)])
        with self.connection:
            self.connection.execute("UPDATE items SET read=1 WHERE source_id='b'")
        rows = self.store.rows(view='today')
        self.assertEqual((len(rows), rows.unread_count), (1, 1))
        self.assertEqual(rows[0]['_dedupe_count'], '2')
        self.store.tick(MIDNIGHT)
        self.assertEqual((len(rows), rows.unread_count), (1, 0))
        self.assertEqual(item_body(rows[0]), 'Exact member_OWN_COMPLETE_END')
        self.assertNotIn('_dedupe_count', rows[0])

    def test_saved_filter_exception_and_read_hide_deltas_match_full_counts(self):
        self.store.set_include_filtered(True)
        noise = next(row for row in self.store.rows(source_id='a') if row['title'] == 'Noise day')
        snapshot = self.store.flag_snapshot(noise)
        dashboard.set_item_flag(self.connection, 'a', noise, 'saved', True)
        self.store.flags_changed(snapshot)
        self.store.set_include_filtered(False)
        self.assertIn('Noise day', [row['title'] for row in self.store.rows(view='today')])
        self.store.tick(MIDNIGHT)
        self.assertEqual(item_body(self.store.rows(view='saved')[0]), 'Noise day_OWN_COMPLETE_END')
        for flag in ('read', 'hidden'):
            snapshot = self.store.flag_snapshot(noise)
            dashboard.set_item_flag(self.connection, 'a', noise, flag, True)
            self.store.flags_changed(snapshot)
            self.assertEqual(self.store.counts(), self.store._count_values())

    def test_day_boundary_restarts_today_search_not_an_unchanged_source_search(self):
        search = queue_search.QueueSearch(extract_text=dashboard.search_body_text,
            deduplicate=dashboard.deduplicate_items, worker_factory=dashboard.BackgroundWorker)
        self.addCleanup(search.close)
        rows = self.store.rows(view='today')
        def finish():
            search.update(rows, 'yesterday_own_complete_end')
            deadline = time.monotonic() + 5
            while search.pending and time.monotonic() < deadline:
                time.sleep(.005)
                search.update(rows, 'yesterday_own_complete_end')
            self.assertFalse(search.pending)
            self.assertFalse(search.error)
            return [row['title'] for row in search.items]
        self.assertEqual(finish(), ['Yesterday'])
        source_token = self.store.rows(source_id='a').search_token
        self.store.tick(MIDNIGHT)
        self.assertEqual(finish(), [])
        self.assertEqual(self.store.rows(source_id='a').search_token, source_token)


class DayHealthTests(unittest.TestCase):
    def test_health_preserves_day_precision_and_renders_age_and_actions_at_both_widths(self):
        current = {'id': 'feed', 'title': 'Day-only Feed', 'type': 'index', '_items': [],
                   '_refreshed_at': str(NOW), '_newest_at': str(date_rules.seconds('2026-10-10')),
                   '_newest_published': '2026-10-10', '_item_count': '2'}
        row = dashboard.source_health_item(current, NOW)
        self.assertEqual(row['_health_age'], '1d')
        body = dashboard.html_to_text(row['body'])
        self.assertIn('publisher day: 2026-10-10; no time supplied', body)
        self.assertNotIn('2026-10-10T', body)
        for width in (96, 180):
            window = GridWindow(width, 40)
            health = {'id': '__health__', 'title': 'Source health', 'type': 'combined', 'view': 'health'}
            with self.subTest(width=width), mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                dashboard.draw(window, [health], 0, [row], 0, 0, 'Fixture', 'items', 'post', [])
            self.assertIn('1d', window.line(2))
            split = dashboard.pane_layout(width)[1]
            reader = ' '.join(' '.join(window.line(index)[split + 2:].split()) for index in range(2, 37))
            self.assertIn('no time supplied', reader)

    def test_future_day_and_legacy_cached_days_never_look_hour_precise(self):
        source = {'id': 'feed', 'title': 'Fixture', 'type': 'rss', '_items': [], '_item_count': '1',
                  '_newest_at': str(date_rules.seconds('2026-10-12')), '_newest_published': '2026-10-12'}
        self.assertEqual(dashboard.source_health_item(source, NOW)['_health_age'], 'future')
        legacy = {**source, '_item_count': '', '_newest_at': '', '_newest_published': '',
                  '_items': [story('Day', '2026-10-10'), story('Missing')]}
        row = dashboard.source_health_item(legacy, NOW)
        self.assertEqual(row['_health_age'], 'cache 1d')
        self.assertIn('no time supplied', dashboard.html_to_text(row['body']))


if __name__ == '__main__':
    unittest.main()
