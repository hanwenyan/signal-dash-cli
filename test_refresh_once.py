import contextlib
import io
import json
import os
from pathlib import Path
import select
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import item_content
import item_cache
import dashboard
from cache_lease import CacheBusy, CacheLease
from item_store import BodyStore, item_body
from test_dashboard import TerminalHarness


def feed(identity='feed'):
    return {'id': identity, 'title': identity, 'type': 'rss', 'url': f'https://example.org/{identity}',
            'refresh_minutes': '5'}


def post(title):
    return {'title': title, 'url': f'https://example.org/{title}', 'body': f'<p>OWN_{title}_COMPLETE_BODY</p>',
            'published': '1970-01-01T00:08:20Z', '_kind': 'feed'}


class RefreshOnceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.cache = Path(self.directory.name) / 'cache.sqlite3'
        self.connection = dashboard.open_cache(self.cache)

    def tearDown(self):
        self.connection.close()
        self.directory.cleanup()

    def collect(self, sources, callback, now=1000, **options):
        with mock.patch.object(dashboard.time, 'time', return_value=now), \
             mock.patch.object(dashboard, 'refresh_source', side_effect=callback):
            return dashboard.refresh_once(self.connection, sources, **options)

    def test_retains_dropped_stories_and_all_flags_with_distinct_complete_bodies(self):
        source = feed()
        self.collect([source], lambda *args: dashboard.SourceRefresh([post('A'), post('B'), post('C')]))
        original = dashboard.cached_items(self.connection, 'feed')
        for flag, item in zip(('read', 'saved', 'hidden'), original):
            dashboard.set_item_flag(self.connection, 'feed', item, flag, True)
        result = self.collect([source], lambda *args: dashboard.SourceRefresh([post('D')]), now=1301)
        self.assertEqual((result['updated'], result['attempted']), (1, 1))
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 4)
        with contextlib.closing(BodyStore(self.connection)) as store:
            loaded = dashboard.cached_items(self.connection, 'feed', body_store=store)
            self.assertEqual([item['title'] for item in loaded], ['D', 'A', 'B'])
            self.assertEqual([item_body(item) for item in loaded], [post(title)['body'] for title in ('D', 'A', 'B')])
            self.assertEqual((loaded[1]['_read'], loaded[2]['_saved']), ('1', '1'))
        hidden = self.connection.execute('SELECT data, hidden FROM items WHERE hidden=1').fetchone()
        self.assertEqual((json.loads(hidden[0])['body'], hidden[1]), (post('C')['body'], 1))

    def test_not_due_does_not_start_threads_read_archive_bodies_or_download_media(self):
        source = feed()
        self.collect([source], lambda *args: dashboard.SourceRefresh([post('A')]))
        before = self.connection.total_changes
        with mock.patch.object(dashboard.time, 'time', return_value=1001), contextlib.ExitStack() as stack:
            for name in ('refresh_source', 'cached_items', 'item_body', 'BodyStore', 'load_gmail',
                         'load_comments', 'materialize_image', 'materialize_video_thumbnail', 'BackgroundWorker'):
                for module in (dashboard, item_cache, item_content):
                    if hasattr(module, name):
                        stack.enter_context(mock.patch.object(module, name, side_effect=AssertionError(name)))
            result = dashboard.refresh_once(self.connection, [source])
        self.assertEqual((result['not_due'], result['attempted']), (1, 0))
        self.assertEqual(self.connection.total_changes, before)

    def test_excludes_mail_and_local_inputs_and_never_copies_private_state_to_workers(self):
        seen = []
        source = {**feed(), '_items': [post('PRIVATE')], '_private_runtime': 'PRIVATE_BODY'}
        sources = [source, {'id': 'mail', 'type': 'gmail', 'query': 'PRIVATE_QUERY'},
                   {'id': 'local', 'type': 'local', 'image': 'PRIVATE_PATH'}]

        def request(config, state, force):
            seen.append((config, state, force))
            return dashboard.SourceRefresh([post('A')])

        with mock.patch.object(dashboard, 'load_gmail', side_effect=AssertionError('mail')), \
             mock.patch.object(dashboard, 'materialize_image', side_effect=AssertionError('image')):
            result = self.collect(sources, request)
        self.assertEqual((result['excluded'], result['attempted']), (2, 1))
        self.assertFalse(any(key.startswith('_') for key in seen[0][0]))
        self.assertFalse(seen[0][2])
        self.assertNotIn('PRIVATE_', json.dumps(result) + json.dumps(seen))

    def test_sec_contact_goes_only_to_its_request_not_output_or_database(self):
        contact = 'fixture-contact@example.org'
        sec = {'id': 'sec', 'title': 'Filings', 'type': 'sec', 'cik': '0001045810',
               'url': 'https://data.sec.gov/submissions/CIK0001045810.json', '_sec_contact': contact}
        calls = {}

        def request(config, *args):
            calls[config['id']] = config
            if config['type'] == 'sec':
                raise ValueError('PRIVATE_REQUEST ' + contact)
            return dashboard.SourceRefresh([post('A')])

        result = self.collect([sec, feed()], request)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(calls['sec']['_sec_contact'], contact)
        self.assertNotIn('_sec_contact', calls['feed'])
        serialized = json.dumps(result) + repr(self.connection.execute('SELECT * FROM source_state').fetchall())
        serialized += repr(self.connection.execute('SELECT * FROM items').fetchall())
        self.assertNotIn(contact, serialized)
        self.assertNotIn('PRIVATE_REQUEST', serialized)

    def test_304_updates_only_health_and_retains_full_content_and_flags(self):
        source = feed()
        key = dashboard.source_request_key(source)
        self.collect([source], lambda *args: dashboard.SourceRefresh([post('A')], key, '"one"'))
        item = dashboard.cached_items(self.connection, 'feed')[0]
        dashboard.set_item_flag(self.connection, 'feed', item, 'saved', True)
        before = self.connection.execute('SELECT * FROM items').fetchall()
        seen = []

        def unchanged(config, state, force):
            seen.append(state)
            return dashboard.SourceRefresh(None, key, '"two"')

        result = self.collect([source], unchanged, now=1300)
        self.assertEqual(result['unchanged'], 1)
        self.assertEqual(seen[0]['etag'], '"one"')
        self.assertEqual(self.connection.execute('SELECT * FROM items').fetchall(), before)
        self.assertEqual(self.connection.execute('SELECT refreshed_at,content_at,etag,attempt_key,failures FROM source_state').fetchone(),
                         (1300, 1000, '"two"', key, 0))

    def test_successful_empty_feed_is_revalidated_without_a_body_snapshot(self):
        source = feed()
        key = dashboard.source_request_key(source)
        self.collect([source], lambda *args: dashboard.SourceRefresh([], key, '"empty"'))
        result = self.collect([source], lambda *args: dashboard.SourceRefresh(None, key, '"empty"'), now=1300)
        self.assertEqual(result['unchanged'], 1)
        dashboard.load_source_state(self.connection, source)
        self.assertEqual((source['_cache_available'], source['_item_count']), ('1', '0'))

    def test_persisted_exponential_backoff_and_success_reset(self):
        source = feed()
        self.collect([source], lambda *args: dashboard.SourceRefresh([post('A')]))

        def fail(*args):
            raise OSError('PRIVATE_REQUEST_TOKEN')

        for now, failures, delay in ((1300, 1, 60), (1360, 2, 120), (1480, 3, 240)):
            self.assertEqual(self.collect([source], fail, now=now)['failed'], 1)
            state = self.connection.execute('SELECT failures,checked_at,error FROM source_state').fetchone()
            self.assertEqual(state[:2], (failures, now))
            self.assertNotIn('PRIVATE_', state[2])
            with mock.patch.object(dashboard, 'refresh_source', side_effect=AssertionError('backoff')), \
                 mock.patch.object(dashboard.time, 'time', return_value=now + delay - 1):
                self.assertEqual(dashboard.refresh_once(self.connection, [source])['not_due'], 1)
        self.assertEqual(self.collect([source], lambda *args: dashboard.SourceRefresh([post('B')]), now=1720)['updated'], 1)
        self.assertEqual(self.connection.execute('SELECT failures,error FROM source_state').fetchone(), (0, ''))

    def test_changed_identity_bypasses_backoff_even_without_http_validators(self):
        source = feed()
        self.collect([source], lambda *args: dashboard.SourceRefresh([post('A')]))
        self.collect([source], lambda *args: (_ for _ in ()).throw(OSError('fail')), now=1300)
        source['url'] = 'https://example.org/changed'
        result = self.collect([source], lambda *args: dashboard.SourceRefresh([post('B')]), now=1301)
        self.assertEqual(result['updated'], 1)
        self.assertEqual(self.connection.execute('SELECT request_key,attempt_key,failures FROM source_state').fetchone(),
                         ('', dashboard.source_request_key(source), 0))

    def test_bad_cache_commit_rolls_back_story_changes_while_other_source_succeeds(self):
        source = feed('bad')
        self.collect([source], lambda *args: dashboard.SourceRefresh([post('A')]))
        item = dashboard.cached_items(self.connection, 'bad')[0]
        dashboard.set_item_flag(self.connection, 'bad', item, 'saved', True)
        before = self.connection.execute('SELECT * FROM items').fetchall()
        with self.connection:
            self.connection.execute("CREATE TRIGGER fail_item BEFORE INSERT ON items WHEN NEW.source_id='bad' "
                                    "BEGIN SELECT RAISE(ABORT,'PRIVATE_DATABASE_DETAIL'); END")
        result = self.collect([source, feed('good')], lambda *args: dashboard.SourceRefresh([post('B')]), now=1300)
        self.assertEqual((result['failed'], result['updated']), (1, 1))
        self.assertEqual(self.connection.execute("SELECT * FROM items WHERE source_id='bad'").fetchall(), before)
        self.assertEqual(len(dashboard.cached_items(self.connection, 'good')), 1)
        self.assertNotIn('PRIVATE_', json.dumps(result) + str(self.connection.execute('SELECT error FROM source_state').fetchall()))

    def test_network_failure_does_not_erase_last_good_dates_content_or_flags(self):
        source = feed()
        self.collect([source], lambda *args: dashboard.SourceRefresh([post('A')]))
        before = self.connection.execute('SELECT * FROM items').fetchall()
        date = self.connection.execute('SELECT refreshed_at,newest_at,content_at FROM source_state').fetchone()
        result = self.collect([source], lambda *args: (_ for _ in ()).throw(OSError('timeout')), now=1300)
        self.assertEqual(result['failed'], 1)
        self.assertEqual(self.connection.execute('SELECT * FROM items').fetchall(), before)
        self.assertEqual(self.connection.execute('SELECT refreshed_at,newest_at,content_at FROM source_state').fetchone(), date)

    def test_at_most_three_concurrent_jobs_and_no_growing_pending_queue(self):
        active = maximum = 0
        guard = threading.Lock()
        workers = []
        original = dashboard.BackgroundWorker

        def worker(**options):
            instance = original(**options)
            workers.append(instance)
            return instance

        def request(*args):
            nonlocal active, maximum
            with guard:
                active += 1
                maximum = max(maximum, active)
            time.sleep(0.02)
            with guard:
                active -= 1
            return dashboard.SourceRefresh([post('A')])

        with mock.patch.object(dashboard, 'BackgroundWorker', side_effect=worker):
            result = self.collect([feed(str(i)) for i in range(10)], request)
        self.assertEqual((result['attempted'], result['updated']), (10, 10))
        self.assertLessEqual(maximum, 3)
        self.assertEqual(workers[0].max_pending, 3)
        self.assertTrue(all(not thread.is_alive() for thread in workers[0].threads))

    def test_deadline_returns_promptly_and_late_workers_never_write_the_database(self):
        release = threading.Event()
        workers = []
        original = dashboard.BackgroundWorker

        def worker(**options):
            instance = original(**options)
            workers.append(instance)
            return instance

        def request(*args):
            release.wait(2)
            return dashboard.SourceRefresh([post('LATE')])

        started = time.monotonic()
        try:
            with mock.patch.object(dashboard, 'BackgroundWorker', side_effect=worker):
                result = self.collect([feed(str(i)) for i in range(8)], request, timeout_seconds=0.04)
            self.assertLess(time.monotonic() - started, 0.5)
            self.assertEqual((result['attempted'], result['timed_out'], result['deferred']), (3, 3, 5))
            self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM source_state').fetchone()[0], 3)
        finally:
            release.set()
            for instance in workers:
                for thread in instance.threads:
                    thread.join(2)
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 0)

    def test_invalid_result_and_unwritable_error_state_return_partial_not_success(self):
        with mock.patch.object(dashboard, 'record_source_error', side_effect=sqlite3.OperationalError('PRIVATE_DETAIL')):
            result = self.collect([feed()], lambda *args: {'invalid': 'PRIVATE_CONTENT'})
        self.assertEqual((result['status'], result['failed']), ('partial', 1))
        self.assertFalse(result['sources'][0]['state_recorded'])
        self.assertNotIn('PRIVATE_', json.dumps(result))


class CollectionDueTests(unittest.TestCase):
    def test_cadence_empty_cache_and_missing_snapshot(self):
        source = {**feed(), '_attempt_key': 'key', '_checked_at': '1000', '_cache_available': '1'}
        self.assertFalse(dashboard.collection_due(source, 'key', 1299))
        self.assertTrue(dashboard.collection_due(source, 'key', 1300))
        source['_cache_available'] = ''
        self.assertTrue(dashboard.collection_due(source, 'key', 1001))
        source['_cache_available'] = '1'
        self.assertTrue(dashboard.collection_due(source, 'different', 1001))

    def test_clock_rollback_invalid_dates_and_failure_counts_are_not_indefinite_skips(self):
        source = {**feed(), '_attempt_key': 'key', '_cache_available': '1'}
        for value in ('', 'nan', 'inf', '-inf', '-1', 'bad', '1001'):
            with self.subTest(value=value):
                source['_checked_at'] = value
                self.assertTrue(dashboard.collection_due(source, 'key', 1000))
        source.update(_checked_at='1000', _error='failure', _failures='bad')
        self.assertTrue(dashboard.collection_due(source, 'key', 1001))

    def test_backoff_survives_new_process_state_and_caps_at_one_hour(self):
        for count, delay in ((1, 60), (2, 120), (3, 240), (4, 480), (5, 960), (6, 1920), (7, 3600), (100, 3600)):
            source = {**feed(), '_attempt_key': 'key', '_checked_at': '1000', '_error': 'failure', '_failures': str(count)}
            self.assertFalse(dashboard.collection_due(source, 'key', 1000 + delay - 1))
            self.assertTrue(dashboard.collection_due(source, 'key', 1000 + delay))

    def test_failure_count_cap_identity_reset_and_legacy_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / 'old.sqlite3'
            with contextlib.closing(sqlite3.connect(cache)) as old, old:
                old.execute("CREATE TABLE source_state (source_id TEXT PRIMARY KEY, refreshed_at REAL, error TEXT NOT NULL DEFAULT '')")
                old.execute("INSERT INTO source_state VALUES ('feed',1000,'OLD_ERROR')")
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT refreshed_at,error,attempt_key,failures FROM source_state').fetchone(),
                                 (1000, 'OLD_ERROR', '', 0))
                for _ in range(10):
                    dashboard.record_source_error(connection, 'feed', 'failure', 'first')
                self.assertEqual(connection.execute('SELECT failures FROM source_state').fetchone()[0], 7)
                dashboard.record_source_error(connection, 'feed', 'failure', 'changed')
                self.assertEqual(connection.execute('SELECT failures,attempt_key FROM source_state').fetchone(), (1, 'changed'))


class CacheLeaseTests(unittest.TestCase):
    def test_second_owner_cannot_enter_then_exit_releases_without_deleting_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / 'cache.sqlite3'
            with CacheLease(cache):
                with self.assertRaises(CacheBusy):
                    with CacheLease(cache):
                        self.fail('second owner entered')
            lock = cache.with_name(cache.name + '.lock')
            self.assertTrue(lock.exists())
            self.assertEqual(lock.stat().st_mode & 0o777, 0o600)
            with CacheLease(cache):
                pass

    def test_exception_and_reentry_do_not_leak_the_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            lease = CacheLease(Path(directory) / 'cache.sqlite3')
            with self.assertRaises(ValueError):
                with lease:
                    with self.assertRaises(RuntimeError):
                        lease.__enter__()
                    raise ValueError('fixture')
            self.assertIsNone(lease.fd)
            with lease:
                pass

    def test_cache_symlink_alias_resolves_to_same_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target, alias = root / 'cache.sqlite3', root / 'alias.sqlite3'
            alias.symlink_to(target)
            with CacheLease(target), self.assertRaises(CacheBusy):
                with CacheLease(alias):
                    self.fail('alias admitted second owner')

    def test_symlink_lock_is_rejected_without_overwriting_its_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target, cache = root / 'keep.txt', root / 'cache.sqlite3'
            target.write_text('KEEP_ORIGINAL')
            cache.with_name(cache.name + '.lock').symlink_to(target)
            with self.assertRaises(OSError):
                with CacheLease(cache):
                    self.fail('symlink accepted')
            self.assertEqual(target.read_text(), 'KEEP_ORIGINAL')

    def test_memory_cache_does_not_create_a_lock(self):
        with CacheLease(':memory:') as lease:
            self.assertIsNone(lease.fd)
            self.assertIsNone(lease.path)

    def test_nonregular_lock_cannot_block_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / 'cache.sqlite3'
            os.mkfifo(cache.with_name(cache.name + '.lock'))
            with self.assertRaises(OSError):
                with CacheLease(cache):
                    self.fail('FIFO accepted')

    def test_interrupt_during_lock_closes_the_descriptor(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / 'cache.sqlite3'
            with mock.patch('cache_lease.fcntl.flock', side_effect=KeyboardInterrupt()), \
                 mock.patch('cache_lease.os.close', wraps=os.close) as close:
                with self.assertRaises(KeyboardInterrupt):
                    with CacheLease(cache):
                        self.fail('interrupted lock entered')
                close.assert_called_once()
            with CacheLease(cache):
                pass

    def test_crashed_owner_does_not_leave_a_stale_pid_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / 'cache.sqlite3'
            bootstrap = 'from cache_lease import CacheLease\nimport sys,time\nwith CacheLease(sys.argv[1]):\n print("READY",flush=True)\n time.sleep(20)\n'
            with subprocess.Popen([sys.executable, '-c', bootstrap, str(cache)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  cwd=Path(dashboard.__file__).parent) as process:
                try:
                    self.assertTrue(select.select([process.stdout], [], [], 3)[0])
                    self.assertEqual(process.stdout.readline().strip(), b'READY')
                    with self.assertRaises(CacheBusy):
                        with CacheLease(cache):
                            self.fail('live owner not respected')
                finally:
                    process.kill()
                    process.wait(3)
            with CacheLease(cache):
                pass


class RefreshOnceCliTests(unittest.TestCase):
    def test_reader_setup_failure_closes_cache_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / 'cache.sqlite3'
            connection = dashboard.open_cache(cache)
            try:
                with mock.patch.object(dashboard, 'open_cache', return_value=connection), \
                     mock.patch.object(dashboard, 'BodyStore', side_effect=ValueError('controlled setup failure')), \
                     self.assertRaisesRegex(ValueError, 'controlled setup failure'):
                    dashboard.run_cached_ui([feed()], cache)
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute('SELECT 1')
            finally:
                connection.close()

    def test_rejects_conflicting_modes_or_unknown_private_source_before_cache_access(self):
        cases = (['--source', 'feed'], ['--refresh-once', '--check-sources'], ['--refresh-once', '--self-test'],
                 ['--refresh-once', '--diagnose-input'], ['--refresh-once', '--feed', 'https://example.org/feed'],
                 ['--refresh-once', '--json', 'fixture.json'], ['--refresh-once', '--source', 'unknown'],
                 ['--refresh-once', '--source', 'mail'], ['--refresh-once', '--cache', ':memory:'])
        for arguments in cases:
            with self.subTest(arguments=arguments), mock.patch.object(sys, 'argv', ['dashboard.py', *arguments]), \
                 mock.patch.object(dashboard, 'load_sources', return_value=[feed(), {'id': 'mail', 'type': 'gmail'}]), \
                 mock.patch.object(dashboard, 'open_cache') as opened, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as result:
                    dashboard.main()
                self.assertEqual(result.exception.code, 2)
                opened.assert_not_called()

    def test_subset_collects_only_selected_feed_no_ui_or_accounts(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / 'cache.sqlite3'
            output, seen = io.StringIO(), []

            def request(source, *args):
                seen.append(source['id'])
                return dashboard.SourceRefresh([post('A')])

            with mock.patch.object(sys, 'argv', ['dashboard.py', '--refresh-once', '--source', 'two', '--cache', str(cache)]), \
                 mock.patch.object(dashboard, 'load_sources', return_value=[feed('one'), feed('two'), {'id': 'mail', 'type': 'gmail'}]), \
                 mock.patch.object(dashboard, 'refresh_source', side_effect=request), \
                 mock.patch.object(dashboard.curses, 'wrapper', side_effect=AssertionError('UI')), \
                 mock.patch.object(dashboard, 'load_gmail', side_effect=AssertionError('mail')), contextlib.redirect_stdout(output):
                dashboard.main()
            self.assertEqual(seen, ['two'])
            self.assertEqual(json.loads(output.getvalue())['updated'], 1)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT source_id FROM items').fetchall(), [('two',)])

    def test_bad_config_cache_and_interrupt_return_structured_redacted_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / 'cache.sqlite3'
            for target, error, code, status in (('load_sources', ValueError('PRIVATE_CONTACT'), 2, 'error'),
                                                ('open_cache', sqlite3.OperationalError('PRIVATE_PATH'), 2, 'error'),
                                                ('refresh_once', KeyboardInterrupt(), 130, 'interrupted')):
                with self.subTest(target=target), mock.patch.object(sys, 'argv', ['dashboard.py', '--refresh-once', '--cache', str(cache)]), \
                     contextlib.ExitStack() as stack, contextlib.redirect_stdout(io.StringIO()) as output:
                    if target != 'load_sources':
                        stack.enter_context(mock.patch.object(dashboard, 'load_sources', return_value=[feed()]))
                    stack.enter_context(mock.patch.object(dashboard, target, side_effect=error))
                    with self.assertRaises(SystemExit) as result:
                        dashboard.main()
                    self.assertEqual(result.exception.code, code)
                    self.assertEqual(json.loads(output.getvalue())['status'], status)
                    self.assertNotIn('PRIVATE_', output.getvalue())
                with CacheLease(cache):
                    pass

    def test_partial_exit_keeps_successful_sources_and_never_logs_request_details(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / 'cache.sqlite3'
            output = io.StringIO()

            def request(source, *args):
                if source['id'] == 'bad':
                    raise OSError('PRIVATE_URL_WITH_CREDENTIALS')
                return dashboard.SourceRefresh([post('A')])

            with mock.patch.object(sys, 'argv', ['dashboard.py', '--refresh-once', '--cache', str(cache)]), \
                 mock.patch.object(dashboard, 'load_sources', return_value=[feed('bad'), feed('good')]), \
                 mock.patch.object(dashboard, 'refresh_source', side_effect=request), contextlib.redirect_stdout(output):
                with self.assertRaises(SystemExit) as result:
                    dashboard.main()
            self.assertEqual(result.exception.code, 1)
            report = json.loads(output.getvalue())
            self.assertEqual((report['status'], report['updated'], report['failed']), ('partial', 1, 1))
            self.assertNotIn('PRIVATE_', output.getvalue())
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT source_id FROM items').fetchall(), [('good',)])

    def test_ui_failure_identity_and_backoff_are_honored_by_the_next_collector(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, cache = root / 'config.toml', root / 'cache.sqlite3'
            config.write_text('[[sources]]\nid="feed"\ntitle="Feed"\ntype="rss"\nurl="https://example.org/feed"\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'feed', [post('A')], retain_days=30)
            failed = ('import dashboard\ndef fetch(*args): raise OSError("SIMULATED_SOURCE_FAILURE")\n'
                      'dashboard.source_items=fetch\ndashboard.main()\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=failed) as terminal:
                terminal.read_until(b'refresh failed')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
            blocked = ('import dashboard\ndef fetch(*args): raise AssertionError("MUST_HONOR_BACKOFF")\n'
                       'dashboard.refresh_source=fetch\ndashboard.main()\n')
            result = subprocess.run([sys.executable, '-c', blocked, '--refresh-once', '--config', str(config), '--cache', str(cache)],
                                    capture_output=True, text=True, timeout=5, cwd=Path(dashboard.__file__).parent)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual((report['not_due'], report['attempted']), (1, 0))
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                item = dashboard.cached_items(connection, 'feed')[0]
                self.assertEqual(item['body'], post('A')['body'])
                source = dashboard.load_sources(config)[0]
                self.assertEqual(connection.execute('SELECT attempt_key,failures FROM source_state').fetchone(),
                                 (dashboard.source_request_key(source), 1))

    def test_real_cli_runs_without_terminal_then_reuses_304_and_cadence_across_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, cache = root / 'config.toml', root / 'cache.sqlite3'
            config.write_text('[[sources]]\nid="feed"\ntitle="Feed"\ntype="rss"\nurl="https://example.org/feed"\nrefresh_minutes=1\n')
            xml = b'<rss><channel><item><title>OWN_STORY</title><link>https://example.org/story</link><description>OWN_FULL_BODY</description></item></channel></rss>'
            common = ('import dashboard\n'
                      f'XML={xml!r}\n'
                      'def fetch(url,headers=None,response_metadata=None,**options):\n'
                      ' response_metadata.update(etag="\\\"version\\\"",reusable="1")\n'
                      ' if headers.get("If-None-Match"): raise dashboard.SourceNotModified\n'
                      ' return XML\n'
                      'dashboard.fetch_url=fetch\n')
            reports = []
            for now in (1000, 1060, 1061):
                bootstrap = common + f'dashboard.time.time=lambda:{now}\ndashboard.main()\n'
                result = subprocess.run([sys.executable, '-W', 'error::ResourceWarning', '-c', bootstrap,
                                         '--refresh-once', '--config', str(config), '--cache', str(cache)],
                                        capture_output=True, text=True, timeout=5, env={**os.environ, 'TERM': 'dumb'},
                                        cwd=Path(dashboard.__file__).parent)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, '')
                reports.append(json.loads(result.stdout))
                if now == 1000:
                    with contextlib.closing(dashboard.open_cache(cache)) as connection:
                        item = dashboard.cached_items(connection, 'feed')[0]
                        dashboard.set_item_flag(connection, 'feed', item, 'saved', True)
            self.assertEqual((reports[0]['updated'], reports[1]['unchanged'], reports[2]['not_due']), (1, 1, 1))
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                item = dashboard.cached_items(connection, 'feed')[0]
                self.assertEqual((item['title'], item['body'], item['_saved']), ('OWN_STORY', 'OWN_FULL_BODY', '1'))

    def test_running_ui_and_collector_exclude_each_other_before_cache_or_network_access(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, cache = root / 'config.toml', root / 'cache.sqlite3'
            config.write_text('[[sources]]\nid="feed"\ntitle="Feed"\ntype="rss"\nurl="https://example.org/feed"\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'feed', [post('A')], retain_days=30)
            bootstrap = 'import dashboard,time\ndashboard.source_items=lambda *args: (time.sleep(5) or [])\ndashboard.main()\n'
            blocked = 'import dashboard\ndashboard.open_cache=lambda *args: (_ for _ in ()).throw(AssertionError("CACHE_MUST_NOT_OPEN"))\ndashboard.main()\n'
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'q Quit')
                result = subprocess.run([sys.executable, '-c', blocked, '--refresh-once', '--config', str(config), '--cache', str(cache)],
                                        capture_output=True, text=True, timeout=5, cwd=Path(dashboard.__file__).parent)
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertEqual(json.loads(result.stdout), {'mode': 'refresh-once', 'status': 'busy', 'attempted': 0})
                self.assertEqual(result.stderr, '')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
            with CacheLease(cache):
                result = subprocess.run([sys.executable, '-c', blocked, '--config', str(config), '--cache', str(cache)],
                                        capture_output=True, text=True, timeout=5, cwd=Path(dashboard.__file__).parent)
            self.assertEqual(result.returncode, 3)
            self.assertIn('Cache is in use', result.stderr)
            self.assertNotIn('CACHE_MUST_NOT_OPEN', result.stderr)


if __name__ == '__main__':
    unittest.main()
