"""Last-snapshot date evidence, never coverage inferred from retained history."""
from contextlib import closing
import curses
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import item_content
import item_cache
import dashboard
from test_dashboard import GridWindow, TerminalHarness


NOW = datetime(2026, 10, 16, 12, tzinfo=timezone.utc).timestamp()
COLUMNS = ('oldest_at', 'oldest_published', 'dated_count')


def post(number, published='2026-10-15T12:00:00Z'):
    return {'title': f'Post {number}', 'body': f'OWN_{number}_COMPLETE_END',
            'url': f'https://fixture.invalid/{number}', 'published': published}


class SnapshotWindowStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory(prefix='signal-dash-window-'))
        self.path = Path(self.directory)/'owned.sqlite3'
        self.connection = dashboard.open_cache(self.path)
        self.addCleanup(lambda: self.connection.close())
        self.addCleanup(dashboard.clear_content_caches)
        self.source = {'id': 'feed', 'title': 'Feed', 'type': 'rss', 'refresh_minutes': '30'}

    def seed(self, rows):
        with mock.patch.object(dashboard.time, 'time', lambda: NOW):
            dashboard.cache_items(self.connection, 'feed', rows, retain_days=60)

    def loaded(self):
        source = dict(self.source)
        dashboard.load_source_state(self.connection, source)
        return source

    def window(self):
        row = self.loaded()
        return tuple(row.get('_'+name, '') for name in COLUMNS)

    def test_preparation_reuses_projection_dates_and_preserves_complete_original_records(self):
        rows = [post(0, '2026-10-14'), post(1, '2026-10-15T12:00:00.25Z'),
                post(2, '1970-01-01T00:00:00Z'), post(3, '1960-01-01'),
                post(4, 'not a date'), post(5, '')]
        with mock.patch.object(item_cache, 'timestamp_seconds', wraps=dashboard.timestamp_seconds) as parse:
            prepared = dashboard.prepare_cache_items('feed', rows)
        self.assertEqual(parse.call_count, len(rows))
        self.assertEqual(prepared.oldest_at, datetime(1960, 1, 1, tzinfo=timezone.utc).timestamp())
        self.assertEqual(prepared.oldest_published, '1960-01-01')
        self.assertEqual(prepared.dated_count, 4)
        self.assertEqual(prepared.newest_published, '2026-10-15T12:00:00.25Z')
        self.assertEqual(list(prepared), rows)

    def test_empty_and_undated_snapshots_are_known_zero_not_legacy_unknown(self):
        for rows in ([], [post(1, ''), post(2, 'invalid')]):
            with self.subTest(items=len(rows)):
                self.seed(rows)
                self.assertEqual(self.window(), ('', '', '0'))
                self.assertEqual(self.loaded()['_item_count'], str(len(rows)))

    def test_large_valid_date_comments_are_not_copied_into_health_labels_or_body_truncated(self):
        for value, expected in (('Wed, 01 Jan 2020 00:00:00 +0000 ('+'x'*100000+')', ''),
                                ('2020-01-01', '2020-01-01')):
            with self.subTest(label=expected):
                rows = [post('long', value)]
                prepared = dashboard.prepare_cache_items('feed', rows)
                self.assertEqual(list(prepared), rows)
                self.assertEqual(prepared.dated_count, 1)
                self.assertEqual(prepared.oldest_at, datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp())
                self.assertEqual(prepared.oldest_published, expected)
                self.assertEqual(prepared.newest_published, expected)
                self.seed(rows)
                self.assertEqual(json.loads(self.connection.execute('SELECT data FROM items WHERE item_id=?',
                    (prepared.rows[0].identity,)).fetchone()[0]), rows[0])
                source = self.loaded()
                self.assertEqual(source['_date_available'], '1')
                self.assertEqual(source['_dated_count'], '1')
                self.assertLessEqual(len(source['_newest_published']), 128)
                self.assertLessEqual(len(source['_oldest_published']), 128)
        padded = [post('padded', '2020-01-01'+' '*100000)]
        prepared = dashboard.prepare_cache_items('feed', padded)
        self.assertEqual(list(prepared), padded)
        self.assertEqual(prepared.dated_count, 0, 'Diagnostic labels must not normalize an invalid source date')
        self.assertIsNone(prepared.oldest_at)

    def test_last_snapshot_excludes_old_protected_history_and_preserves_all_flags(self):
        self.seed([post(number, '2010-01-01') for number in range(8)])
        with self.connection:
            self.connection.execute('UPDATE items SET read=position%2,saved=(position/2)%2,hidden=(position/4)%2').close()
        old = self.connection.execute('SELECT source_id,item_id,data,read,saved,hidden FROM items ORDER BY item_id').fetchall()
        self.seed([post('new-1', '2026-10-14'), post('new-2', '2026-10-15T12:00:00Z'), post('undated', '')])
        self.assertEqual(self.window(), (str(datetime(2026, 10, 14, tzinfo=timezone.utc).timestamp()), '2026-10-14', '2'))
        self.assertEqual(self.loaded()['_item_count'], '3')
        for row in old:
            self.assertEqual(self.connection.execute('SELECT source_id,item_id,data,read,saved,hidden FROM items WHERE item_id=?',
                                                    (row[1],)).fetchone(), row)
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 11)

    def test_304_identical_response_and_failed_refresh_keep_last_window(self):
        rows = [post(1, '2026-10-14'), post(2, '')]
        self.seed(rows)
        before = self.window()
        original = self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
        dashboard.record_source_unchanged(self.connection, 'feed', dashboard.SourceRefresh(None))
        self.assertEqual(self.window(), before)
        dashboard.record_source_error(self.connection, 'feed', 'controlled failure')
        self.assertEqual(self.window(), before)
        self.seed(rows)
        self.assertEqual(self.window(), before)
        # Cache timestamps/positions legitimately change, content and flags do not.
        self.assertEqual([(row[0], row[1], row[3], row[4], row[5]) for row in self.connection.execute('SELECT * FROM items ORDER BY item_id')],
                         [(row[0], row[1], row[3], row[4], row[5]) for row in original])

    def test_flag_changes_keep_evidence_but_external_content_mutation_invalidates_it(self):
        self.seed([post(1), post(2, '')])
        original = self.window()
        item = dashboard.cached_items(self.connection, 'feed')[0]
        for flag in ('read', 'saved', 'hidden'):
            dashboard.set_item_flag(self.connection, 'feed', item, flag, True)
            self.assertEqual(self.window(), original)
        with self.connection:
            self.connection.execute('UPDATE items SET data=? WHERE item_id=?',
                                    (json.dumps(post(1, '2000-01-01')), item['_item_id'])).close()
        self.assertEqual(self.window(), ('', '', ''))
        self.assertIn('full refresh', self.loaded()['_date_notice'])

    def test_legacy_upgrade_preserves_rows_and_never_invents_a_window_or_forces_fetch(self):
        self.seed([post(1), post(2, '')])
        for column in COLUMNS:
            if column in {row[1] for row in self.connection.execute('PRAGMA table_info(source_state)')}:
                with self.connection:
                    self.connection.execute('ALTER TABLE source_state DROP COLUMN '+column).close()
        old_columns = [row[1] for row in self.connection.execute('PRAGMA table_info(source_state)')]
        old = self.connection.execute('SELECT * FROM source_state').fetchall()
        items = self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and table == 'items' and column in {'data', 'summary'}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            with self.connection:
                dashboard._initialize_cache(self.connection)
        finally:
            self.connection.set_authorizer(None)
        columns = {row[1] for row in self.connection.execute('PRAGMA table_info(source_state)')}
        self.assertTrue(set(COLUMNS).issubset(columns))
        self.assertEqual(self.connection.execute('SELECT '+','.join(old_columns)+' FROM source_state').fetchall(), old)
        self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), items)
        self.assertEqual(self.window(), ('', '', ''))
        self.assertEqual(self.loaded()['_date_available'], '1', 'Unknown optional diagnostics must not force a full fetch')
        dashboard.record_source_unchanged(self.connection, 'feed', dashboard.SourceRefresh(None))
        self.assertEqual(self.window(), ('', '', ''))
        self.assertEqual(self.loaded()['_cache_available'], '1')

    def test_failed_commit_rolls_back_rows_and_window_together(self):
        self.seed([post(1), post(2, '')])
        before = self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
        window = self.window()
        with self.connection:
            self.connection.execute("CREATE TEMP TRIGGER reject_window BEFORE INSERT ON source_state BEGIN SELECT RAISE(ABORT,'owned fixture'); END").close()
        with self.assertRaises(sqlite3.IntegrityError):
            self.seed([post('new', '2026-10-01')])
        self.assertEqual(self.window(), window)
        self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)

    def test_interrupted_legacy_upgrade_rolls_back_all_three_optional_columns(self):
        self.seed([post(1), post(2, '')])
        for column in COLUMNS:
            if column in {row[1] for row in self.connection.execute('PRAGMA table_info(source_state)')}:
                with self.connection:
                    self.connection.execute('ALTER TABLE source_state DROP COLUMN '+column).close()
        schema = self.connection.execute("SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
        original = self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
        state = self.connection.execute('SELECT * FROM source_state').fetchall()
        attempts = []
        def authorize(action, database, table, *_):
            if action == sqlite3.SQLITE_ALTER_TABLE and table == 'source_state':
                attempts.append(table)
                if len(attempts) == 3:
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                with self.connection:
                    self.connection.execute('BEGIN').close()  # Same ownership boundary as open_cache.
                    dashboard._initialize_cache(self.connection)
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(len(attempts), 3)
        self.assertFalse(self.connection.in_transaction)
        self.assertEqual(self.connection.execute("SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall(), schema)
        self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), original)
        self.assertEqual(self.connection.execute('SELECT * FROM source_state').fetchall(), state)
        with closing(dashboard.open_cache(self.path)) as reopened:
            self.assertTrue(set(COLUMNS).issubset({row[1] for row in reopened.execute('PRAGMA table_info(source_state)')}))
            self.assertEqual(reopened.execute('SELECT dated_count FROM source_state').fetchone(), (None,))


class SnapshotWindowHealthTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def source(self, **values):
        return {'id': 'feed', 'title': 'Expert Feed', 'type': 'rss', 'refresh_minutes': '30',
                '_checked_at': str(NOW-1), '_refreshed_at': str(NOW-1), '_items': [], '_item_count': '20',
                '_newest_at': str(NOW-3600), '_newest_published': '2026-10-16T11:00:00Z',
                '_oldest_at': str(NOW-2*86400), '_oldest_published': '2026-10-14T12:00:00Z',
                '_dated_count': '20', **values}

    def test_window_uses_metadata_not_retained_history_or_article_reads(self):
        class NoScan(list):
            def __iter__(self):raise AssertionError('archive scan')
        source = self.source(_items=NoScan([post('old', '2000-01-01')]))
        with mock.patch.object(item_content, 'item_body', side_effect=AssertionError('body read')), \
             mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network')):
            row = dashboard.source_health_item(source, NOW)
        body = dashboard.html_to_text(row['body'])
        self.assertIn('Dated items (last fetch): 20/20', body)
        self.assertIn('Oldest supplied date (last fetch): 2d ago', body)
        self.assertNotIn('2000-01-01', body)
        self.assertEqual(row['_health_age'], '1h')
        self.assertTrue(row['title'].startswith('OK'))

    def test_just_now_labels_skip_unused_local_calendar_work_but_future_dates_do_not(self):
        with mock.patch.object(dashboard.time, 'localtime', side_effect=AssertionError('unused calendar lookup')):
            self.assertEqual(dashboard.health_timestamp(str(NOW), NOW), 'just now')
            self.assertEqual(dashboard.health_timestamp(str(NOW-59), NOW), 'just now')
        with mock.patch.object(dashboard.time, 'localtime', wraps=dashboard.time.localtime) as local:
            self.assertIn('ahead of current clock', dashboard.health_timestamp(str(NOW+1), NOW))
            local.assert_called_once()

    def test_day_precision_mixed_dates_empty_and_unknown_do_not_claim_completeness(self):
        day = self.source(_oldest_published='2026-10-14',
                          _oldest_at=str(datetime(2026, 10, 14, tzinfo=timezone.utc).timestamp()), _dated_count='12')
        body = dashboard.html_to_text(dashboard.source_health_item(day, NOW)['body'])
        self.assertIn('Dated items (last fetch): 12/20', body)
        self.assertIn('2026-10-14; no time supplied', body)
        self.assertIn('does not guarantee full topic coverage', body)
        for source in (self.source(_dated_count=''), self.source(_dated_count='', _oldest_at='', _oldest_published='')):
            body = dashboard.html_to_text(dashboard.source_health_item(source, NOW)['body'])
            self.assertIn('Supplied date window: not recorded', body)
            self.assertNotIn('Oldest supplied date (last fetch): 2d', body)
        for total in ('0', '20'):
            body = dashboard.html_to_text(dashboard.source_health_item(
                self.source(_dated_count='0', _item_count=total, _oldest_at='', _oldest_published=''), NOW)['body'])
            self.assertIn('Dated items (last fetch): 0/'+total, body)

    def test_corrupt_and_future_metadata_are_safe_and_never_change_fetch_status(self):
        for values in ({'_dated_count': '-1'}, {'_dated_count': '21'}, {'_dated_count': 'nan'},
                       {'_item_count': 'bad'}, {'_oldest_at': 'nan'}, {'_oldest_at': 'inf'}, {'_oldest_at': ''}):
            with self.subTest(values=values):
                row = dashboard.source_health_item(self.source(**values), NOW)
                self.assertIn('invalid', dashboard.html_to_text(row['body']))
                self.assertTrue(row['title'].startswith('OK'))
        future = self.source(_oldest_at=str(NOW+86400), _oldest_published='2026-10-17T12:00:00Z')
        self.assertIn('ahead of current clock', dashboard.html_to_text(dashboard.source_health_item(future, NOW)['body']))

    def test_health_layout_keeps_existing_newest_column_controls_and_scrollable_details(self):
        for width, height in ((96, 12), (96, 34), (180, 34)):
            physical = self.source()
            rows = dashboard.view_items('health', [physical], NOW)
            health = {'id': '__health__', 'title': 'Source health', 'type': 'combined', 'view': 'health', '_items': rows}
            window = GridWindow(width, height)
            with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True), \
                 mock.patch.object(dashboard.time, 'time', lambda: NOW):
                dashboard.draw(window, [physical, health], 1, rows, 0, 0, 'Owned window fixture', 'preview', 'post', [])
            self.assertIn('NEWEST', window.line(0))
            self.assertIn('q Quit', window.line(height-1))
            self.assertEqual(rows[0]['_health_age'], '1h')
            if width == 180:
                cells = '\n'.join(window.line(row) for row in range(height))
                self.assertIn('Dated items (last fetch): 20/20', cells)
                self.assertIn('Oldest supplied date (last fetch): 2d ago', cells)


class SnapshotWindowTerminalTests(unittest.TestCase):
    def test_owned_health_retry_updates_snapshot_not_old_saved_history_and_closes_workers(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-window-ui-') as directory:
            root = Path(directory)
            config, cache = root/'config.toml', root/'cache.sqlite3'
            config.write_text('[[sources]]\nid="feed"\ntitle="Expert Feed"\ntype="rss"\ngroup=""\nurl="https://fixture.invalid/feed"\n')
            with closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'feed', [post('saved', '2020-01-01')], retain_days=60)
                dashboard.set_item_flag(connection, 'feed', dashboard.cached_items(connection, 'feed')[0], 'saved', True)
            bootstrap = '''
import dashboard
workers,seen=[],set()
initialize,draw,schedule=dashboard.BackgroundWorker.__init__,dashboard.draw,dashboard.RefreshSchedule
def init(self,*args,**kwargs):
    initialize(self,*args,**kwargs)
    workers.append(self)
def deferred(*args,**kwargs):
    result=schedule(*args,**kwargs)
    result.next_due=dict.fromkeys(result.next_due,float('inf'))
    return result
def fetch(*args,**kwargs):
    return b'<rss><channel><item><title>Fresh</title><link>https://fixture.invalid/fresh</link><pubDate>Thu, 15 Oct 2026 12:00:00 GMT</pubDate><description>OWN_FRESH_END</description></item><item><title>Undated</title><link>https://fixture.invalid/undated</link><description>OWN_UNDATED_END</description></item></channel></rss>'
def frame(*args,**kwargs):
    result=draw(*args,**kwargs)
    source=args[1][args[2]]
    if source.get('view')=='health' and args[3]:
        height,width=args[0].getmaxyx()
        cells=b'\\n'.join(args[0].instr(row,0,width-1) for row in range(height))
        for label,marker in (('1/1','WINDOW_BEFORE'),('1/2','WINDOW_AFTER')):
            if ('Dated items (last fetch): '+label).encode() in cells and marker not in seen:
                seen.add(marker)
                print(marker,flush=True)
    return result
dashboard.BackgroundWorker.__init__,dashboard.RefreshSchedule=init,deferred
dashboard.fetch_url,dashboard.draw=fetch,frame
dashboard.main()
for worker in workers:
    for thread in worker.threads:thread.join(2)
assert all(worker.closed for worker in workers)
assert not any(thread.is_alive() for worker in workers for thread in worker.threads)
print('WINDOW_CLOSED',flush=True)
'''
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'SOURCES')
                terminal.select_source('feed')
                terminal.write(b'i')
                terminal.read_until(b'WINDOW_BEFORE')
                terminal.write(b'r')
                terminal.read_until(b'WINDOW_AFTER')
                terminal.write(b'q')
                terminal.read_until(b'WINDOW_CLOSED')
                self.assertEqual(terminal.wait(), 0)
            with closing(dashboard.open_cache(cache)) as connection:
                values = connection.execute('SELECT item_count,dated_count,oldest_published FROM source_state WHERE source_id=\'feed\'').fetchone()
                self.assertEqual(values, (2, 1, 'Thu, 15 Oct 2026 12:00:00 GMT'))
                saved = connection.execute('SELECT data,saved,hidden FROM items WHERE saved=1').fetchone()
                self.assertIsNotNone(saved)
                self.assertIn('OWN_saved_COMPLETE_END', saved[0])
                self.assertEqual(saved[1:], (1, 0))


if __name__ == '__main__':
    unittest.main()
