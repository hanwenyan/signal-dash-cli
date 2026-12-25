"""Owner-thread cache failures, atomic flags, and real curses recovery.

Generated feeds/disposable caches only; no accounts, network, or native media.
"""
import contextlib
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import dashboard
from refresh_errors import cache_error_message
from test_dashboard import TerminalHarness, TODAY_FIXTURE_DAY
from test_refresh_budget import LimitedWorker


SOURCE = {'id': 'feed', 'title': 'Feed', 'type': 'rss', 'url': 'https://fixture.invalid/feed'}


def post(title='Cached A', body='LAST_GOOD_A_COMPLETE_END'):
    return {'source': 'Feed', 'title': title, 'body': body,
            'url': 'https://fixture.invalid/' + title.replace(' ', '-'), '_kind': 'feed', 'published': TODAY_FIXTURE_DAY}


class CacheFailureTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.source = dict(SOURCE)
        self.old = [post(), post('Cached B', 'LAST_GOOD_B_COMPLETE_END')]
        with mock.patch.object(dashboard.time, 'time', return_value=1000):
            dashboard.cache_items(self.connection, 'feed', self.old, retain_days=30,
                http_state=dashboard.SourceRefresh(self.old, 'request', 'old-tag', 'old-date', 'attempt', 'old-digest'))
        dashboard.load_source_state(self.connection, self.source)

    def tearDown(self):
        self.connection.close()
        dashboard.clear_content_caches()

    def rows(self):
        return self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()

    def state(self):
        return self.connection.execute('SELECT refreshed_at,newest_at,content_at,request_key,etag,last_modified,feed_digest '
                                       'FROM source_state WHERE source_id="feed"').fetchone()

    def test_shared_commit_handles_complete_and_valid_unchanged_results(self):
        original = self.rows()
        self.assertFalse(dashboard.commit_source_refresh(self.connection, self.source,
            dashboard.SourceRefresh(None, 'request', 'new-tag', feed_digest='old-digest')))
        self.assertEqual(self.rows(), original)
        self.assertEqual(self.state()[4], 'new-tag')
        fresh = dashboard.prepare_cache_items('feed', [post(body='NEW_BODY_COMPLETE_END')])
        self.assertTrue(dashboard.commit_source_refresh(self.connection, self.source,
            dashboard.SourceRefresh(fresh, feed_digest='new-digest')))
        data = self.connection.execute("SELECT data FROM items WHERE json_extract(data,'$.title')='Cached A'").fetchone()[0]
        self.assertEqual(json.loads(data)['body'], 'NEW_BODY_COMPLETE_END')
        self.assertEqual(self.state()[-1], 'new-digest')

    def test_invalid_result_and_wrong_prepared_owner_never_mutate_cache(self):
        before, state = self.rows(), self.state()
        for update in ({'items': self.old}, dashboard.SourceRefresh(dashboard.prepare_cache_items('wrong', self.old))):
            with self.subTest(update=type(update).__name__), self.assertRaises((TypeError, ValueError)):
                dashboard.commit_source_refresh(self.connection, self.source, update)
            self.assertEqual((self.rows(), self.state()), (before, state))

    def test_stale_unchanged_certificate_preserves_dates_rows_and_validators(self):
        before, state = self.rows(), self.state()
        with self.assertRaises(ValueError):
            dashboard.commit_source_refresh(self.connection, self.source,
                dashboard.SourceRefresh(None, 'wrong', 'wrong-tag', feed_digest='stale-digest'))
        self.assertEqual((self.rows(), self.state()), (before, state))

    def test_late_commit_failure_retains_content_flags_and_last_good_state(self):
        rows = dashboard.cached_items(self.connection, 'feed')
        dashboard.set_item_flag(self.connection, 'feed', rows[0], 'saved', True)
        dashboard.set_item_flag(self.connection, 'feed', rows[1], 'read', True)
        before, state = self.rows(), self.state()
        with self.connection:
            self.connection.execute("CREATE TRIGGER reject_body BEFORE INSERT ON items "
                "WHEN NEW.data LIKE '%NEW_BODY%' BEGIN SELECT RAISE(ABORT,'PRIVATE_ROW_DETAILS'); END")
        fresh = dashboard.prepare_cache_items('feed', [post('Good new', 'OWN_NEW_END'), post(body='NEW_BODY_END')])
        with self.assertRaises(sqlite3.Error) as caught:
            dashboard.commit_source_refresh(self.connection, self.source, dashboard.SourceRefresh(fresh, feed_digest='new'))
        with mock.patch.object(dashboard.time, 'time', return_value=1100):
            self.assertTrue(dashboard.record_refresh_failure(self.connection, self.source,
                cache_error_message(caught.exception), 'attempt'))
        self.assertEqual((self.rows(), self.state()), (before, state))
        self.assertEqual(self.source['_checked_at'], '1100')
        self.assertEqual(self.source['_failures'], '1')
        self.assertEqual(dashboard.source_health_status(self.source), 'ERROR')
        self.assertNotIn('PRIVATE_', self.source['_error'])
        self.assertNotIn('_error_not_saved', self.source)

    def test_error_status_write_failure_is_volatile_and_does_not_reload_old_state(self):
        before, state, old_fields = self.rows(), self.state(), dict(self.source)
        self.connection.execute('PRAGMA query_only=ON')
        with mock.patch.object(dashboard.time, 'time', return_value=1100), \
                mock.patch.object(dashboard, 'load_source_state', side_effect=AssertionError('failed path reloaded state')):
            self.assertFalse(dashboard.record_refresh_failure(self.connection, self.source, 'Cache is read-only.', 'attempt'))
        self.assertEqual((self.rows(), self.state()), (before, state))
        for field in ('_content_at', '_refreshed_at', '_newest_at', '_request_key', '_etag', '_feed_digest', '_cache_available'):
            self.assertEqual(self.source[field], old_fields[field])
        self.assertEqual(self.source['_error_not_saved'], '1')
        self.assertIn('held in this session', dashboard.source_health_item(self.source, 1101)['body'])
        self.assertEqual(dashboard.cached_items(self.connection, 'feed')[0]['body'], self.old[0]['body'])

    def test_recovery_clears_volatile_error_only_after_successful_reload(self):
        self.connection.execute('PRAGMA query_only=ON')
        self.assertFalse(dashboard.record_refresh_failure(self.connection, self.source, 'Cache read-only.'))
        self.connection.execute('PRAGMA query_only=OFF')
        self.assertTrue(dashboard.commit_source_refresh(self.connection, self.source,
            dashboard.SourceRefresh(dashboard.prepare_cache_items('feed', [post(body='RECOVERED_COMPLETE_END')]))))
        dashboard.load_source_state(self.connection, self.source)
        self.assertEqual(self.source['_error'], '')
        self.assertEqual(self.source['_failures'], '0')
        self.assertNotIn('_error_not_saved', self.source)

    def test_failure_counts_cap_reset_and_handle_invalid_volatile_state(self):
        self.connection.execute('PRAGMA query_only=ON')
        for previous, expected in (('', '1'), ('bad', '1'), ('-10', '1'), ('6', '7'), ('999', '7')):
            with self.subTest(previous=previous):
                self.source.update(_failures=previous, _attempt_key='attempt')
                dashboard.record_refresh_failure(self.connection, self.source, 'Failed', 'attempt')
                self.assertEqual(self.source['_failures'], expected)
        dashboard.record_refresh_failure(self.connection, self.source, 'Failed', 'changed-request')
        self.assertEqual(self.source['_failures'], '1')
        self.assertEqual(self.source['_attempt_key'], 'changed-request')

    def test_failed_acceptance_keeps_queued_forced_followup_and_backoff(self):
        schedule, worker = dashboard.RefreshSchedule([self.source], now=0), LimitedWorker(1)
        schedule.submit_due(worker, now=0)
        schedule.request(worker, 'feed', force=True)
        worker.consume('feed')
        dashboard.record_refresh_failure(self.connection, self.source, 'Cache failed', 'attempt')
        schedule.finished('feed', 'Cache failed', now=2)
        self.assertEqual(schedule.failures['feed'], 1)
        self.assertEqual(schedule.next_due['feed'], 2)
        self.assertEqual(schedule.submit_due(worker, now=2), 1)
        self.assertTrue(worker.calls[-1][4])
        self.assertEqual(worker.calls[-1][3]['etag'], 'old-tag')
        worker.consume('feed')
        schedule.finished('feed', 'Cache failed', now=3)
        self.assertEqual(schedule.next_due['feed'], 123)

    def test_grouped_flags_only_mutate_in_memory_after_whole_sql_transaction_commits(self):
        rows = dashboard.cached_items(self.connection, 'feed')
        group = {**rows[0], '_group_items': rows}
        second = rows[1]['_item_id']
        for flag in ('read', 'saved', 'hidden'):
            with self.subTest(flag=flag):
                with self.connection:
                    self.connection.execute(f"CREATE TRIGGER reject_flag BEFORE UPDATE OF {flag} ON items "
                        "WHEN NEW.item_id='" + second + "' BEGIN SELECT RAISE(ABORT,'PRIVATE_STATE_DETAILS'); END")
                before = self.rows()
                with self.assertRaises(sqlite3.Error):
                    dashboard.set_item_flag(self.connection, 'feed', group, flag, True)
                self.assertEqual(self.rows(), before)
                self.assertTrue(all(row['_' + flag] == '0' for row in rows))
                self.assertEqual(group['_' + flag], '0')
                with self.connection:
                    self.connection.execute('DROP TRIGGER reject_flag')
        dashboard.set_item_flag(self.connection, 'feed', group, 'saved', True)
        self.assertTrue(all(row['_saved'] == '1' for row in rows))
        self.assertEqual(group['_saved'], '1')

    def test_commit_time_flag_rejection_does_not_publish_in_memory_success(self):
        rows = dashboard.cached_items(self.connection, 'feed')
        group = {**rows[0], '_group_items': rows}
        self.connection.execute('PRAGMA foreign_keys=ON')
        with self.connection:
            self.connection.execute('CREATE TABLE parents(id INTEGER PRIMARY KEY)')
            self.connection.execute('CREATE TABLE deferred_failure(parent INTEGER REFERENCES parents(id) DEFERRABLE INITIALLY DEFERRED)')
            self.connection.execute('CREATE TRIGGER reject_at_commit AFTER UPDATE OF saved ON items '
                                    'BEGIN INSERT INTO deferred_failure VALUES(123); END')
        before = self.rows()
        with self.assertRaises(sqlite3.IntegrityError):
            dashboard.set_item_flag(self.connection, 'feed', group, 'saved', True)
        self.assertEqual(self.rows(), before)
        self.assertTrue(all(row['_saved'] == '0' for row in rows))
        self.assertEqual(group['_saved'], '0')


class CacheErrorHintTests(unittest.TestCase):
    def test_sqlite_codes_include_extended_codes_and_never_echo_private_details(self):
        for code, text in ((sqlite3.SQLITE_BUSY, 'busy'), (sqlite3.SQLITE_LOCKED, 'busy'),
                (sqlite3.SQLITE_READONLY | 256, 'read-only'), (sqlite3.SQLITE_FULL, 'storage is full'),
                (sqlite3.SQLITE_IOERR | 256, 'storage write failed'), (sqlite3.SQLITE_CONSTRAINT, 'update failed'),
                (None, 'update failed'), ('bad', 'update failed')):
            with self.subTest(code=code):
                error = sqlite3.OperationalError('PRIVATE_ROW_URL_CREDENTIALS')
                error.sqlite_errorcode = code
                message = cache_error_message(error)
                self.assertIn(text, message)
                self.assertIn('r Retry', message)
                self.assertNotIn('PRIVATE_', message)

    def test_invalid_snapshot_and_storage_hints_offer_the_right_recovery(self):
        self.assertIn('r Reload', cache_error_message(ValueError('PRIVATE_BODY')))
        self.assertIn('r Reload', cache_error_message(TypeError('PRIVATE_BODY')))
        self.assertNotIn('PRIVATE_', cache_error_message(OSError('PRIVATE_PATH')))
        hint = cache_error_message(sqlite3.OperationalError('fail'), retry='Retry the item action.')
        self.assertIn('Retry the item action.', hint)
        self.assertNotIn('r Retry', hint)


class CacheFailureInputTests(unittest.TestCase):
    def seed(self, root, *, reject=False, neighbor=False):
        cache, config = root / 'cache.sqlite3', root / 'config.toml'
        sources = [SOURCE]
        if neighbor:
            sources += [{'id': 'good', 'title': 'Neighbor', 'type': 'rss', 'url': 'https://fixture.invalid/good'}]
        config.write_text('\n'.join(f'[[sources]]\nid="{src["id"]}"\ntitle="{src["title"]}"\ntype="rss"\nurl="{src["url"]}"\n' for src in sources))
        with contextlib.closing(dashboard.open_cache(cache)) as connection:
            dashboard.cache_items(connection, 'feed', [post(), post('Cached B', 'LAST_GOOD_B_COMPLETE_END')], retain_days=30,
                                  http_state=dashboard.SourceRefresh([], feed_digest='old-digest'))
            if reject:
                with connection:
                    connection.execute("CREATE TRIGGER reject_fresh_rows BEFORE INSERT ON items "
                        "WHEN NEW.source_id='feed' AND NEW.data LIKE '%NEW_BODY%' "
                        "BEGIN SELECT RAISE(ABORT,'PRIVATE_CACHE_DETAILS'); END")
        return cache, config

    def finish(self, terminal):
        terminal.write(b'q')
        self.assertEqual(terminal.wait(), 0, bytes(terminal.output[-1000:]))
        self.assertNotIn(b'Traceback', terminal.output)
        self.assertNotIn(b'PRIVATE_', terminal.output)

    def wait_file(self, path, terminal):
        deadline = time.monotonic() + 2
        while not path.exists() and terminal.process.poll() is None and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertTrue(path.exists(), f'controlled gate missing: {path.name}')

    def test_real_curses_failed_commit_keeps_reader_flags_and_manual_retry_usable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache, config = self.seed(root, reject=True)
            bootstrap = '''import dashboard,time
from test_dashboard import TODAY_FIXTURE_DAY
def fetch(*args,**kwargs):
    time.sleep(.05)
    rows = ''.join('<item><title>Cached '+key+'</title><link>https://fixture.invalid/Cached-'+key+
                   '</link><pubDate>'+TODAY_FIXTURE_DAY+'</pubDate><description>NEW_BODY_'+key+'_COMPLETE_END</description></item>'
                   for key in 'AB')
    return ('<rss><channel>'+rows+'</channel></rss>').encode()
dashboard.fetch_url=fetch
dashboard.main()
'''
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'LAST_GOOD_A_COMPLETE_END')
                terminal.read_until(b'Cache update failed')
                self.assertIsNone(terminal.process.poll())
                with contextlib.closing(sqlite3.connect(cache)) as connection:
                    self.assertNotIn('NEW_BODY', str(connection.execute('SELECT data FROM items').fetchall()))
                terminal.write(b's')
                terminal.read_until(b'Saved.')
                terminal.write(b'\tj')
                terminal.read_until(b'LAST_GOOD_B_COMPLETE_END')
                with contextlib.closing(sqlite3.connect(cache)) as connection:
                    with connection:
                        connection.execute('DROP TRIGGER reject_fresh_rows')
                terminal.write(b'r')
                terminal.read_until(b'NEW_BODY_B_COMPLETE_END')
                self.finish(terminal)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                data, saved = connection.execute("SELECT data,saved FROM items WHERE json_extract(data,'$.title')='Cached A'").fetchone()
                self.assertEqual((json.loads(data)['body'], saved), ('NEW_BODY_A_COMPLETE_END', 1))
                self.assertEqual(connection.execute('SELECT error,failures FROM source_state').fetchone(), ('', 0))

    def test_real_curses_readonly_cache_preserves_flags_navigation_and_session_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache, config = self.seed(root)
            bootstrap = f'''import dashboard,time
from pathlib import Path
flag_log=Path({str(root / 'flags.log')!r})
original_flag=dashboard.set_item_flag
def track_flag(connection,identity,item,flag,value):
    with flag_log.open('a') as log: log.write(flag+'\\n')
    return original_flag(connection,identity,item,flag,value)
dashboard.set_item_flag=track_flag
original=dashboard.open_cache
def readonly(*args,**kwargs):
    connection=original(*args,**kwargs)
    connection.execute('PRAGMA query_only=ON')
    return connection
dashboard.open_cache=readonly
def fetch(*args,**kwargs):
    time.sleep(.05)
    return b'<rss><channel><item><title>New post</title><link>https://fixture.invalid/new</link><description>NEW_COMPLETE_END</description></item></channel></rss>'
dashboard.fetch_url=fetch
dashboard.main()
'''
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Cache is read-only')
                terminal.write(b'msx')
                terminal.read_until(b'Item state not saved')
                terminal.write(b'\tj')
                terminal.read_until(b'LAST_GOOD_B_COMPLETE_END')
                self.assertEqual((root / 'flags.log').read_text().splitlines(), ['read', 'saved', 'hidden', 'read'])
                terminal.write(b'i')
                terminal.read_until(b'held in this session')
                self.finish(terminal)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT SUM(read),SUM(saved),SUM(hidden) FROM items').fetchone(), (0, 0, 0))
                self.assertEqual(connection.execute('SELECT error,failures FROM source_state').fetchone(), ('', 0))

    def test_real_curses_stale_certificate_is_an_error_not_a_crash(self):
        with tempfile.TemporaryDirectory() as directory:
            cache, config = self.seed(Path(directory))
            bootstrap = '''import dashboard,time
from test_dashboard import TODAY_FIXTURE_DAY
calls=0
def refresh(source,state=None,force=False):
    global calls
    calls+=1
    time.sleep(.05)
    if calls==1: return dashboard.SourceRefresh(None,feed_digest='stale-certificate')
    assert force, 'manual reload lost force'
    return dashboard.SourceRefresh([{'source':'Feed','title':'Cached A','url':'https://fixture.invalid/Cached-A',
                                    'body':'RECOVERED_COMPLETE_END','_kind':'feed','published':TODAY_FIXTURE_DAY}])
dashboard.refresh_source=refresh
dashboard.main()
'''
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'LAST_GOOD_A_COMPLETE_END')
                terminal.read_until(b'r Reload')
                terminal.write(b'r')
                terminal.read_until(b'RECOVERED_COMPLETE_END')
                self.finish(terminal)

    def test_real_curses_other_source_commits_after_one_source_cache_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            cache, config = self.seed(Path(directory), reject=True, neighbor=True)
            bootstrap = '''import dashboard,time
def fetch(url,**kwargs):
    time.sleep(.05 if url.endswith('/feed') else .15)
    title,body,link=('Cached A','NEW_BODY_A_COMPLETE_END','Cached-A') if url.endswith('/feed') else ('Neighbor C','NEIGHBOR_COMPLETE_END','neighbor')
    return ('<rss><channel><item><title>'+title+'</title><link>https://fixture.invalid/'+link+'</link><description>'+body+'</description></item></channel></rss>').encode()
dashboard.fetch_url=fetch
dashboard.main()
'''
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Cache update failed')
                terminal.read_until(b'Refresh complete: 2 sources checked; 1 updated.')
                self.finish(terminal)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertIn('LAST_GOOD_A_COMPLETE_END', str(connection.execute("SELECT data FROM items WHERE source_id='feed'").fetchall()))
                self.assertEqual(json.loads(connection.execute("SELECT data FROM items WHERE source_id='good'").fetchone()[0])['body'], 'NEIGHBOR_COMPLETE_END')

    def test_real_curses_queued_forced_followup_survives_failed_acceptance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache, config = self.seed(root)
            bootstrap = f'''import dashboard,time
from pathlib import Path
root=Path({str(root)!r})
calls=0
def refresh(source,state=None,force=False):
    global calls
    calls+=1
    label='first' if calls==1 else 'followup'
    (root/(label+'-started')).write_text('started')
    deadline=time.monotonic()+7
    while not (root/(label+'-release')).exists() and time.monotonic()<deadline: time.sleep(.005)
    assert (root/(label+'-release')).exists(), 'controlled fetch gate timed out'
    if calls==1: return dashboard.SourceRefresh(None,feed_digest='stale-certificate')
    assert force, 'queued manual reload lost force'
    return dashboard.SourceRefresh([{{'source':'Feed','title':'Cached A','url':'https://fixture.invalid/Cached-A',
                                    'body':'FOLLOWUP_COMPLETE_END','_kind':'feed','published':{TODAY_FIXTURE_DAY!r}}}])
dashboard.refresh_source=refresh
dashboard.main()
'''
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'LAST_GOOD_A_COMPLETE_END')
                self.wait_file(root / 'first-started', terminal)
                terminal.write(b'r')
                terminal.read_until(b'Queued 1 source')
                (root / 'first-release').write_text('release')
                terminal.read_until(b'r Reload')
                self.wait_file(root / 'followup-started', terminal)
                terminal.write(b's')
                terminal.read_until(b'Saved.')
                (root / 'followup-release').write_text('release')
                terminal.read_until(b'FOLLOWUP_COMPLETE_END')
                self.finish(terminal)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute("SELECT saved FROM items WHERE json_extract(data,'$.title')='Cached A'").fetchone(), (1,))
                self.assertEqual(connection.execute('SELECT error,failures FROM source_state').fetchone(), ('', 0))


if __name__ == '__main__':
    unittest.main()
