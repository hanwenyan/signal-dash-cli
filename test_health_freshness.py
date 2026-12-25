"""Publication-age diagnostics stay separate from fetch health and user state."""
import contextlib
import curses
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import item_content
import dashboard
from test_dashboard import GridWindow, TerminalHarness

NOW = datetime(2026, 10, 11, 16, tzinfo=timezone.utc).timestamp()


def source(age=None, **values):
    return {'id': 'feed', 'title': 'Fixture Feed', 'type': 'rss', 'refresh_minutes': '15',
            '_refreshed_at': str(NOW - 5), '_checked_at': str(NOW - 5), '_item_count': '10',
            '_newest_at': str(NOW - age) if age is not None else '', '_items': [], **values}


class FreshnessMetadataTests(unittest.TestCase):
    def test_newest_item_age_never_changes_healthy_fetch_status(self):
        current = source(300 * 86400)
        row = dashboard.source_health_item(current, NOW)
        self.assertEqual(dashboard.source_health_status(current, NOW), 'OK')
        self.assertEqual(row['_health_age'], '300d')
        self.assertEqual(row['title'], 'OK · Fixture Feed')
        self.assertNotIn('published', row, 'A diagnostic row is not a newly published article')

    def test_age_boundaries_match_existing_post_labels(self):
        for seconds, label in ((0, 'now'), (59, 'now'), (60, '1m'), (3599, '59m'),
                               (3600, '1h'), (86399, '23h'), (86400, '1d')):
            with self.subTest(seconds=seconds):
                self.assertEqual(dashboard.source_health_item(source(seconds), NOW)['_health_age'], label)

    def test_errors_updating_and_overdue_keep_latest_successful_item_age(self):
        for values, state in (({'_error': 'timeout'}, 'ERROR'), ({'_refreshing': '1'}, 'UPDATING'),
                              ({'_refreshed_at': str(NOW - 2701)}, 'OVERDUE')):
            with self.subTest(state=state):
                row = dashboard.source_health_item(source(46 * 86400, **values), NOW)
                self.assertEqual(row['_health_age'], '46d')
                self.assertTrue(row['title'].startswith(state + ' · '))

    def test_empty_fetch_does_not_inherit_an_old_cached_date(self):
        current = source(_item_count='0', _items=[{'published': '2025-12-15', 'body': 'UNRELATED'}])
        row = dashboard.source_health_item(current, NOW)
        self.assertEqual(row['_health_age'], 'empty')
        self.assertIn('not reported by last fetch', dashboard.html_to_text(row['body']))
        self.assertNotIn('cache ', row['_health_age'])

    def test_dated_and_undated_missing_metadata_are_not_fresh(self):
        for count in ('2', ''):
            with self.subTest(count=count):
                self.assertEqual(dashboard.source_health_item(source(_item_count=count), NOW)['_health_age'], 'no date')

    def test_legacy_cache_is_marked_and_uses_latest_date_not_list_position(self):
        current = source(_item_count='', _refreshed_at='', _checked_at='', _items=[
            {'published': '2025-10-11'}, {'published': '2025-12-15'}, {'published': ''}])
        row = dashboard.source_health_item(current, NOW)
        self.assertEqual(row['_health_age'], 'cache 300d')
        self.assertIn('cached; last fetch unknown', dashboard.html_to_text(row['body']))
        self.assertTrue(row['title'].startswith('NEVER'))

    def test_future_publisher_dates_are_visible_not_just_now(self):
        row = dashboard.source_health_item(source(-86400), NOW)
        self.assertEqual(row['_health_age'], 'future')
        body = dashboard.html_to_text(row['body'])
        self.assertIn('ahead of current clock', body)
        self.assertNotIn('Newest published post (last fetch): just now', body)

    def test_invalid_newest_timestamps_cannot_crash_the_health_view(self):
        for value in ('not numeric', 'nan', 'inf', '-inf', '1e100', '-1e100'):
            with self.subTest(value=value):
                row = dashboard.source_health_item(source(_newest_at=value), NOW)
                self.assertEqual(row['_health_age'], 'invalid')
                self.assertIn('invalid timestamp', dashboard.html_to_text(row['body']))

    def test_numeric_age_needs_no_local_timezone_lookup_or_date_reparse(self):
        with mock.patch.object(dashboard.time, 'localtime', side_effect=AssertionError('Local lookup')), \
             mock.patch.object(dashboard, 'relative_timestamp', side_effect=AssertionError('Date reparse')):
            self.assertEqual(dashboard.health_age(str(NOW - 300 * 86400), NOW), '300d')

    def test_local_formatter_keeps_historical_dst_and_non_hour_offsets(self):
        script = ('import dashboard, time\nfrom datetime import datetime, timezone\n'
                  'time.tzset()\n'
                  'for month in (1, 4, 7, 11):\n'
                  '    seconds=datetime(2026,month,15,12,tzinfo=timezone.utc).timestamp()\n'
                  '    expected=datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="minutes")\n'
                  '    actual=dashboard.health_timestamp(str(seconds), seconds+86400)\n'
                  '    assert expected in actual, (expected, actual)\n'
                  '    assert dashboard.health_age(str(seconds), seconds+86400)=="1d"\n')
        for zone in ('UTC', 'America/Los_Angeles', 'America/New_York', 'Australia/Lord_Howe',
                     'Pacific/Auckland', 'Asia/Kathmandu', 'Pacific/Chatham'):
            with self.subTest(zone=zone):
                result = subprocess.run([sys.executable, '-c', script], cwd=Path(dashboard.__file__).parent,
                                        env={**os.environ, 'TZ': zone}, capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_local_calendar_failure_does_not_crash_the_diagnostic(self):
        with mock.patch.object(dashboard.time, 'localtime', side_effect=OSError('Fixture conversion failure')):
            self.assertEqual(dashboard.health_timestamp(str(NOW - 86400), NOW), 'invalid timestamp')

    def test_repository_filing_and_local_date_labels_stay_accurate(self):
        for kind, description in (('huggingface', 'Newest repository created'),
                                   ('sec', 'Newest filing accepted / filed'),
                                   ('local', 'Newest published post')):
            with self.subTest(kind=kind):
                row = dashboard.source_health_item(source(5 * 86400, type=kind), NOW)
                self.assertEqual(row['_health_age'], '5d')
                self.assertIn(description, dashboard.html_to_text(row['body']))

    def test_metadata_does_not_scan_or_load_article_bodies_or_fetch(self):
        class MetadataRows(list):
            def __iter__(self):
                raise AssertionError('Latest fetch metadata must not scan the archive')
        current = source(86400, _items=MetadataRows([{'body': 'DO NOT LOAD'}]))
        with mock.patch.object(item_content, 'item_body', side_effect=AssertionError('Loaded body')), \
             mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('Network access')):
            row = dashboard.source_health_item(current, NOW)
        self.assertEqual(row['_health_age'], '1d')

    def test_304_and_failed_refresh_keep_item_dates_flags_and_private_values_out(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with mock.patch.object(dashboard.time, 'time', return_value=NOW - 60):
                dashboard.cache_items(connection, 'feed', [{'title': 'Old note', 'published': '2025-12-15'}])
            item = dashboard.cached_items(connection, 'feed')[0]
            dashboard.set_item_flag(connection, 'feed', item, 'saved', True)
            dashboard.set_item_flag(connection, 'feed', item, 'read', True)
            before = connection.execute('SELECT * FROM items').fetchall()
            with mock.patch.object(dashboard.time, 'time', return_value=NOW):
                dashboard.record_source_unchanged(connection, 'feed', dashboard.SourceRefresh(None))
            current = source(_sec_contact='PRIVATE_CONTACT_SENTINEL', _items=dashboard.cached_items(connection, 'feed'))
            dashboard.load_source_state(connection, current)
            row = dashboard.source_health_item(current, NOW)
            self.assertEqual(row['_health_age'], '300d')
            with mock.patch.object(dashboard.time, 'time', return_value=NOW + 60):
                dashboard.record_source_error(connection, 'feed', 'timeout')
            dashboard.load_source_state(connection, current)
            failed = dashboard.source_health_item(current, NOW + 60)
            self.assertEqual(failed['_health_age'], '300d')
            self.assertTrue(failed['title'].startswith('ERROR'))
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(), before)
            self.assertNotIn('PRIVATE_CONTACT_SENTINEL', json.dumps(failed))


class FreshnessInteractionTests(unittest.TestCase):
    def test_health_draw_reserves_age_column_at_all_supported_widths_and_small_height(self):
        fixtures = [source(300 * 86400, title='Quiet Feed ' * 15),
                    source(3600, id='second', title='Recent Feed'),
                    source(id='empty', title='Empty', _item_count='0'),
                    source(id='undated', title='No Date', _item_count='2')]
        rows = dashboard.view_items('health', fixtures, NOW)
        health = {'id': '__health__', 'title': 'Source health', 'type': 'combined', 'view': 'health', '_items': rows}
        for width in (96, 120, 180):
            for height in (12, 34):
                window = GridWindow(width, height)
                with self.subTest(width=width, height=height), \
                     mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True), \
                     mock.patch.object(dashboard.time, 'time', return_value=NOW):
                    dashboard.draw(window, [*fixtures, health], len(fixtures), rows, 0, 0, 'Fixture', 'items', 'post', [])
                _, split = dashboard.pane_layout(width)
                start, _ = dashboard.pane_layout(width)
                self.assertIn('NEWEST', window.line(0)[start + 2:split])
                for row, label in ((2, '300d'), (3, '1h'), (4, 'empty'), (5, 'no date')):
                    self.assertTrue(window.line(row)[start + 2:split - 1].rstrip().endswith(label))
                self.assertIn('OK', window.line(2)[start + 2:split - 1])
                self.assertIn('q Quit', window.line(height - 1))

    def test_search_heading_keeps_query_and_newest_column(self):
        rows = dashboard.view_items('health', [source(86400)], NOW)
        health = {'id': '__health__', 'title': 'Source health', 'type': 'combined', 'view': 'health', '_items': rows}
        window = GridWindow(180, 34)
        with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
            dashboard.draw(window, [health], 0, rows, 0, 0, 'Fixture', 'items', 'post', [], search_query='quiet')
        self.assertIn('/quiet', window.line(0))
        self.assertIn('NEWEST', window.line(0))

    def test_normal_story_age_and_reader_actions_are_unchanged(self):
        item = {'title': 'Story', 'published': '2026-10-11T15:00:00Z', 'body': 'OWN STORY BODY',
                'url': 'https://example.com/story'}
        current = source(_items=[item])
        window = GridWindow(120, 34)
        with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True), \
             mock.patch.object(dashboard.time, 'time', return_value=NOW):
            dashboard.draw(window, [current], 0, [item], 0, 0, 'Fixture', 'preview', 'post', [], reader_action=1)
        self.assertNotIn('NEWEST', window.line(0))
        self.assertIn('1h', window.line(2))
        self.assertIn('OWN STORY BODY', '\n'.join(window.line(row) for row in range(2, 31)))
        self.assertIn('OPEN ORIGINAL', window.line(31))
        self.assertIn('COPY LINK', window.line(31))

    def test_real_curses_health_retry_returns_to_same_saved_story(self):
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / 'dashboard.toml', Path(directory) / 'cache.sqlite3'
            config.write_text('[[sources]]\nid="feed"\ntitle="Quiet Fixture"\ntype="rss"\nurl="https://example.com/feed"\n')
            old_date = datetime.fromtimestamp(time.time() - 300 * 86400, timezone.utc).isoformat()
            fixture = [{'title': 'QUIET_STORY', 'body': 'OWN_QUIET_BODY', 'published': old_date}]
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'feed', fixture)
                item = dashboard.cached_items(connection, 'feed')[0]
                dashboard.set_item_flag(connection, 'feed', item, 'saved', True)
            bootstrap = ('import dashboard\ncalls=0\n'
                         'def fetch(source, fetch=None):\n    global calls\n    calls+=1\n'
                         f'    if calls == 1:\n        return {fixture!r}\n'
                         '    raise ValueError("FIXTURE_REFRESH_FAILED")\n'
                         'dashboard.source_items=fetch\ndashboard.main()\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'q Quit')
                terminal.select_source('feed')
                terminal.write(b'r')
                # curses may reuse the "Refresh" prefix of its in-flight
                # status; verify the complete success suffix instead.
                terminal.read_until(b'Quiet Fixture: 1 items.')
                terminal.output.clear()
                terminal.write(b'i')
                terminal.read_until(b'NEWEST')
                terminal.read_until(b'300d')
                terminal.output.clear()
                terminal.write(b'r')
                terminal.read_until(b'FIXTURE_REFRESH_FAILED')
                terminal.output.clear()
                terminal.write(b'i')
                terminal.read_until(b'OWN_QUIET_BODY')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(sqlite3.connect(cache)) as connection:
                rows = connection.execute('SELECT data, saved, hidden FROM items').fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0][1:], (1, 0))
                self.assertIn('OWN_QUIET_BODY', rows[0][0])


if __name__ == '__main__':
    unittest.main()
