"""Patched-runtime concurrency, durability, legacy fallback and safe diagnostics."""
import contextlib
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
from test_dashboard import TerminalHarness

import cache_backend
import dashboard


class FakeConnection:
    def __init__(self, mode='delete', disk=True, supported=True):
        self.mode, self.disk, self.supported, self.calls = mode, disk, supported, []

    def execute(self, sql):
        self.calls.append(sql)
        if sql == 'PRAGMA database_list':
            return [(0, 'main', '/fixture.sqlite3' if self.disk else '')]
        if sql.startswith('PRAGMA journal_mode='):
            if self.supported:
                self.mode = sql.split('=')[1].lower()
            return self
        return self

    def fetchone(self):
        sql = self.calls[-1]
        if sql.startswith('PRAGMA journal_mode'):
            return (self.mode,)
        if sql == 'PRAGMA synchronous':
            return (2,)
        if sql == 'PRAGMA wal_autocheckpoint':
            return (1000,)
        raise AssertionError(sql)


class CacheBackendPolicyTests(unittest.TestCase):
    def test_fixed_releases_and_backports_not_python_version_control_wal(self):
        for version, expected in (((3, 51, 2), False), ((3, 51, 3), True), ((3, 53, 4), True),
                ((3, 50, 6), False), ((3, 50, 7), True), ((3, 50, 8), True),
                ((3, 44, 5), False), ((3, 44, 6), True), ((3, 44, 7), True),
                ((3, 49, 1), False), ((3, 45, 99), False), ((3, 52, 0), True)):
            with self.subTest(version=version):
                self.assertEqual(cache_backend.wal_reset_fixed(version), expected)

    def test_unknown_or_malformed_versions_do_not_enable_wal(self):
        for version in ('3.51.3', (3, 51), (True, 51, 3), (3, '51', 3), (0, 0, 0), []):
            with self.subTest(version=version):
                self.assertFalse(cache_backend.wal_reset_fixed(version))

    def test_patched_file_uses_wal_full_sync_and_default_checkpoint(self):
        connection = FakeConnection()
        with mock.patch.object(cache_backend, 'wal_reset_fixed', return_value=True):
            cache_backend.configure(connection)
        self.assertEqual(connection.mode, 'wal')
        self.assertIn('PRAGMA synchronous=FULL', connection.calls)
        self.assertIn('PRAGMA wal_autocheckpoint=1000', connection.calls)
        self.assertFalse(any('EXCLUSIVE' in call or 'NORMAL' in call for call in connection.calls))

    def test_unpatched_runtime_downgrades_existing_wal_before_writes(self):
        connection = FakeConnection('wal')
        with mock.patch.object(cache_backend, 'wal_reset_fixed', return_value=False):
            cache_backend.configure(connection)
            info = cache_backend.describe(connection)
        self.assertEqual(info['journal'], 'delete')
        self.assertIn('background reads can delay writes', info['notice'])
        self.assertNotIn('PRAGMA journal_mode=WAL', connection.calls)

    def test_unpatched_runtime_cannot_silently_keep_an_unsafe_wal_mode(self):
        connection = FakeConnection('wal', supported=False)
        with mock.patch.object(cache_backend, 'wal_reset_fixed', return_value=False), self.assertRaises(sqlite3.Error):
            cache_backend.configure(connection)

    def test_unsupported_wal_has_a_visible_nonfatal_fallback(self):
        connection = FakeConnection(supported=False)
        with mock.patch.object(cache_backend, 'wal_reset_fixed', return_value=True):
            cache_backend.configure(connection)
            info = cache_backend.describe(connection)
        self.assertEqual(info['journal'], 'delete')
        self.assertIn('WAL is unavailable', info['notice'])

    def test_private_memory_keeps_its_existing_mode_without_disk_pragmas(self):
        connection = FakeConnection('memory', disk=False)
        cache_backend.configure(connection)
        self.assertEqual(connection.calls, ['PRAGMA database_list'])

    def test_readonly_diagnostic_warns_about_actual_unsafe_wal_not_rollback(self):
        connection = FakeConnection('wal')
        with mock.patch.object(cache_backend, 'wal_reset_fixed', return_value=False):
            info = cache_backend.describe(connection)
        self.assertIn('cache uses WAL', info['notice'])
        self.assertIn('before writable use', info['notice'])
        self.assertNotIn('Rollback journaling keeps', info['notice'])

    def test_connection_closes_if_mode_configuration_fails(self):
        connection = mock.Mock()
        with mock.patch.object(dashboard.sqlite3, 'connect', return_value=connection), \
                mock.patch.object(cache_backend, 'configure', side_effect=sqlite3.OperationalError('controlled failure')), \
                self.assertRaises(sqlite3.Error):
            dashboard.open_cache(Path('/unused-fixture.sqlite3'))
        connection.close.assert_called_once()


class CacheBackendFileTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.cache = self.root / 'cache.sqlite3'
        self.connection = dashboard.open_cache(self.cache)
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        dashboard.cache_items(self.connection, 'feed', [{'source':'Feed','title':'A','url':'https://fixture.invalid/a',
            'body':'OLD_COMPLETE_END','_kind':'feed'}], retain_days=30)

    def test_file_mode_matches_runtime_guard_and_reopens_without_changing_rows(self):
        info = cache_backend.describe(self.connection)
        self.assertEqual(info['journal'], 'wal' if cache_backend.wal_reset_fixed() else 'delete')
        self.assertEqual((info['synchronous'], info['automatic_checkpoint_pages']), (2, 1000))
        before = self.connection.execute('SELECT * FROM items').fetchall()
        with contextlib.closing(dashboard.open_cache(self.cache)) as other:
            self.assertEqual(other.execute('SELECT * FROM items').fetchall(), before)
            self.assertEqual(cache_backend.describe(other)['journal'], info['journal'])

    def test_existing_cache_conversion_preserves_body_flags_and_source_state(self):
        # Exercise an existing rollback-journal file, not a fresh empty schema.
        self.connection.close()
        with contextlib.closing(sqlite3.connect(self.cache)) as raw:
            raw.execute('PRAGMA journal_mode=DELETE')
            with raw:
                raw.execute('UPDATE items SET saved=1, read=1')
            before = raw.execute('SELECT * FROM items').fetchall()
            state = raw.execute('SELECT * FROM source_state').fetchall()
        with contextlib.closing(dashboard.open_cache(self.cache)) as reopened:
            self.assertEqual(reopened.execute('SELECT * FROM items').fetchall(), before)
            self.assertEqual(reopened.execute('SELECT * FROM source_state').fetchall(), state)

    def test_metadata_inspection_never_changes_content_or_needs_source_config(self):
        before = self.connection.execute('SELECT * FROM items').fetchall()
        state = self.connection.execute('SELECT * FROM source_state').fetchall()
        result = subprocess.run([sys.executable, str(Path(dashboard.__file__)), '--check-cache', '--cache', str(self.cache),
            '--config', str(self.root / 'missing-private-config.toml')], capture_output=True, text=True, timeout=3)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report['mode'], report['status']), ('check-cache', 'ok'))
        self.assertNotIn('OLD_COMPLETE_END', result.stdout)
        self.assertNotIn(str(self.cache), result.stdout)
        self.assertEqual(self.connection.execute('SELECT * FROM items').fetchall(), before)
        self.assertEqual(self.connection.execute('SELECT * FROM source_state').fetchall(), state)
        self.assertFalse(Path(str(self.cache)+'.lock').exists())

    def test_missing_cache_is_not_created_and_failure_has_no_path_or_traceback(self):
        missing = self.root / 'private-missing.sqlite3'
        result = subprocess.run([sys.executable, str(Path(dashboard.__file__)), '--check-cache', '--cache', str(missing)],
                                capture_output=True, text=True, timeout=3)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)['reason'], 'cache_unavailable')
        self.assertFalse(missing.exists())
        self.assertNotIn(str(missing), result.stdout + result.stderr)
        self.assertNotIn('Traceback', result.stdout + result.stderr)

    def test_diagnostic_rejects_collection_and_other_modes_without_mutating_rows(self):
        before = self.connection.execute('SELECT * FROM items').fetchall()
        for option in ('--refresh-once','--check-sources','--self-test','--diagnose-input'):
            with self.subTest(option=option):
                result = subprocess.run([sys.executable, str(Path(dashboard.__file__)), '--check-cache', option,
                    '--cache', str(self.cache)], capture_output=True, text=True, timeout=3)
                self.assertEqual(result.returncode, 2)
        self.assertEqual(self.connection.execute('SELECT * FROM items').fetchall(), before)

    @unittest.skipUnless(cache_backend.wal_reset_fixed(), 'WAL deliberately disabled on this unpatched SQLite runtime')
    def test_held_reader_keeps_snapshot_while_refresh_and_flag_commit_atomically(self):
        with contextlib.closing(sqlite3.connect(self.cache.as_uri()+'?mode=ro', uri=True, timeout=.05)) as reader:
            reader.execute('PRAGMA query_only=ON')
            reader.execute('BEGIN')
            old = reader.execute('SELECT * FROM items').fetchall()
            item = dashboard.cached_items(self.connection, 'feed')[0]
            dashboard.set_item_flag(self.connection, 'feed', item, 'saved', True)
            dashboard.commit_source_refresh(self.connection, {'id':'feed','type':'rss'},
                dashboard.SourceRefresh([{'source':'Feed','title':'A','url':'https://fixture.invalid/a',
                    'body':'NEW_COMPLETE_END','_kind':'feed'}]))
            self.assertEqual(reader.execute('SELECT * FROM items').fetchall(), old)
            data, saved = self.connection.execute('SELECT data,saved FROM items').fetchone()
            self.assertEqual((json.loads(data)['body'], saved), ('NEW_COMPLETE_END',1))
            reader.rollback()
            self.assertEqual(reader.execute('SELECT data,saved FROM items').fetchone(), (data,saved))

    @unittest.skipUnless(cache_backend.wal_reset_fixed(), 'WAL deliberately disabled on this unpatched SQLite runtime')
    def test_gated_reader_thread_does_not_block_writer_and_closes_its_own_connection(self):
        started, release, closed = threading.Event(), threading.Event(), threading.Event()
        errors, observed = [], []
        def read():
            try:
                with contextlib.closing(sqlite3.connect(self.cache.as_uri()+'?mode=ro', uri=True, timeout=.05)) as connection:
                    connection.execute('PRAGMA query_only=ON')
                    def gated(data):
                        started.set()
                        if not release.wait(2):
                            raise RuntimeError('reader gate timed out')
                        observed.append(data)
                        return 1
                    connection.create_function('gated', 1, gated)
                    with contextlib.closing(connection.execute('SELECT gated(data) FROM items')) as cursor:
                        cursor.fetchall()
            except Exception as error:
                errors.append(error)
            finally:
                closed.set()
        thread = threading.Thread(target=read)
        thread.start()
        try:
            self.assertTrue(started.wait(2))
            dashboard.set_item_flag(self.connection,'feed',dashboard.cached_items(self.connection,'feed')[0],'saved',True)
            self.assertEqual(self.connection.execute('SELECT saved FROM items').fetchone(), (1,))
        finally:
            release.set()
            thread.join(2)
        self.assertTrue(closed.is_set())
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertIn('OLD_COMPLETE_END', observed[0])

    def test_actual_curses_reader_probe_uses_safe_mode_and_preserves_complete_state(self):
        result = subprocess.run([sys.executable, '-W', 'error::ResourceWarning',
            str(Path(dashboard.__file__).parent/'benchmarks/cache_readers.py')], capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        expected = cache_backend.wal_reset_fixed()
        self.assertEqual(report['input_responded_before_reader_release'], expected)
        self.assertEqual(report['source_committed_before_reader_release'], expected)
        self.assertTrue(report['held_reader_kept_original_snapshot'])
        self.assertTrue(report['complete_new_bodies_and_saved_flag'])

    def test_finite_checkpoint_probe_preserves_content_or_declines_unpatched_runtime(self):
        result = subprocess.run([sys.executable, '-W', 'error::ResourceWarning',
            str(Path(dashboard.__file__).parent/'benchmarks/cache_checkpoint.py'), '--updates', '8', '--body-kib', '4'],
            capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['wal_supported'], cache_backend.wal_reset_fixed())
        if report['wal_supported']:
            self.assertEqual(report['wal_bytes_after_checkpoint'], 0)
            self.assertFalse(any(report['sidecars_after_clean_close'].values()))
            self.assertTrue(report['complete_latest_body_and_saved_flag'])

    @unittest.skipUnless(cache_backend.wal_reset_fixed(), 'background checkpoints require a patched SQLite runtime')
    def test_checkpoint_backlog_is_one_and_writes_continue_during_a_gated_job(self):
        entered, release = threading.Event(), threading.Event()
        calls = []
        def gated(connection):
            calls.append(threading.get_ident())
            entered.set()
            if not release.wait(2):
                raise RuntimeError('controlled checkpoint gate timed out')
            return connection.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()
        manager = cache_backend.Checkpoints(self.connection, checkpoint=gated)
        try:
            self.assertTrue(manager.active)
            self.assertEqual(self.connection.execute('PRAGMA wal_autocheckpoint').fetchone(), (0,))
            manager.threshold = 1
            manager.tick(now=0)
            self.assertTrue(entered.wait(2))
            for number in range(100):
                manager.tick(now=number+1)
                self.assertLessEqual(manager.requests.qsize(), 1)
            self.assertTrue(manager.pending)
            self.assertEqual(len(calls), 1)
            dashboard.set_item_flag(self.connection, 'feed', dashboard.cached_items(self.connection, 'feed')[0], 'saved', True)
            self.assertEqual(self.connection.execute('SELECT saved FROM items').fetchone(), (1,))
        finally:
            release.set()
            manager.close()
        self.assertFalse(manager.thread.is_alive())
        self.assertIsNone(manager.worker_connection)
        self.assertEqual(self.connection.execute('PRAGMA wal_autocheckpoint').fetchone(), (1000,))
        self.assertEqual(self.connection.execute('PRAGMA synchronous').fetchone(), (2,))
        self.assertNotEqual(calls[0], threading.get_ident())

    @unittest.skipUnless(cache_backend.wal_reset_fixed(), 'background checkpoints require a patched SQLite runtime')
    def test_checkpoint_failure_restores_automatic_policy_and_hides_private_errors(self):
        def fail(connection):
            raise RuntimeError('PRIVATE_CACHE_PATH_AND_ROW')
        manager = cache_backend.Checkpoints(self.connection, checkpoint=fail)
        manager.threshold = 1
        manager.tick(now=0)
        deadline = time.monotonic()+2
        while manager.results.empty() and time.monotonic()<deadline:
            time.sleep(.002)
        self.assertFalse(manager.results.empty())
        manager.tick(now=2)
        self.assertFalse(manager.active)
        self.assertFalse(manager.thread.is_alive())
        self.assertIn('automatic checkpointing restored', manager.notice)
        self.assertNotIn('PRIVATE_', manager.notice)
        self.assertEqual(self.connection.execute('PRAGMA wal_autocheckpoint').fetchone(), (1000,))
        self.assertEqual(dashboard.cached_items(self.connection, 'feed')[0]['body'], 'OLD_COMPLETE_END')

    @unittest.skipUnless(cache_backend.wal_reset_fixed(), 'background checkpoints require a patched SQLite runtime')
    def test_failed_checkpoint_start_keeps_automatic_checkpoints_enabled(self):
        with mock.patch.object(cache_backend.sqlite3, 'connect', side_effect=sqlite3.OperationalError('controlled open failure')):
            manager = cache_backend.Checkpoints(self.connection)
        self.assertFalse(manager.active)
        self.assertIn('automatic checkpoints remain enabled', manager.notice)
        self.assertFalse(manager.thread.is_alive())
        self.assertEqual(self.connection.execute('PRAGMA wal_autocheckpoint').fetchone(), (1000,))

    def test_compatibility_and_memory_modes_never_disable_automatic_checkpointing(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as memory:
            manager = cache_backend.Checkpoints(memory)
            self.assertFalse(manager.active)
            self.assertIsNone(manager.thread)
            self.assertEqual(memory.execute('PRAGMA wal_autocheckpoint').fetchone(), (1000,))
            manager.close()

    @unittest.skipUnless(cache_backend.wal_reset_fixed(), 'background checkpoints require a patched SQLite runtime')
    def test_busy_checkpoint_retries_without_new_writes_and_never_builds_a_backlog(self):
        calls=[]
        def checkpoint(connection):
            calls.append(1)
            return (1,-1,-1) if len(calls)==1 else (0,10,10)
        manager=cache_backend.Checkpoints(self.connection,checkpoint=checkpoint)
        try:
            manager.threshold=1
            manager.tick(now=0)
            for now in (1,3):
                deadline=time.monotonic()+2
                while manager.results.empty() and time.monotonic()<deadline: time.sleep(.002)
                self.assertFalse(manager.results.empty())
                manager.tick(now=now)
                if now==1:
                    self.assertTrue(manager.incomplete)
                    self.assertTrue(manager.needs_poll(now=2))
                    manager.tick(now=2)
                    self.assertTrue(manager.pending)
            self.assertEqual(len(calls),2)
            self.assertFalse(manager.incomplete)
        finally:
            manager.close()

    @unittest.skipUnless(cache_backend.wal_reset_fixed(), 'background checkpoints require a patched SQLite runtime')
    def test_real_curses_navigation_continues_while_the_automatic_checkpoint_owner_is_busy(self):
        # A multi-item fixture is JSON input, not a single static local-config
        # record. Keep Today empty without relying on local-source exclusions.
        fixture=self.root/'posts.json'
        items=[{'source':'Checkpoint fixture','title':key,'body':'OWN_'+key+'_END',
                'url':'https://fixture.invalid/'+key,'published':'1970-01-01T00:00:00Z'} for key in 'AB']
        fixture.write_text(json.dumps(items))
        dashboard.cache_items(self.connection,'json',items)
        bootstrap=f'''import dashboard,time
from pathlib import Path
root=Path({str(self.root)!r})
original=dashboard.commit_source_refresh
def gated(connection,source,update):
    (root/'writer-started').write_text('started')
    deadline=time.monotonic()+6
    while not (root/'writer-release').exists() and time.monotonic()<deadline: time.sleep(.005)
    assert (root/'writer-release').exists(),'controlled writer gate timed out'
    return original(connection,source,update)
def forbidden(*args,**kwargs): raise AssertionError('UI must not add a second checkpoint/writer owner')
dashboard.commit_source_refresh=gated
dashboard.cache_backend.Checkpoints=forbidden
dashboard.main()
'''
        with TerminalHarness('--json',str(fixture),'--cache',str(self.cache),bootstrap=bootstrap) as terminal:
            terminal.read_until(b'No matching items')
            terminal.select_source('json')
            terminal.read_until(b'OWN_A_END')
            terminal.write(b'r')
            deadline=time.monotonic()+2
            while not (self.root/'writer-started').exists() and time.monotonic()<deadline:
                if select.select([terminal.master],[],[],.01)[0]:
                    terminal.output.extend(os.read(terminal.master,65536))
            self.assertTrue((self.root/'writer-started').exists())
            terminal.write(b'\tjs')
            terminal.read_until(b'OWN_B_END')
            terminal.read_until(b'Writing changes')
            self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone(),(0,))
            self.assertFalse((self.root/'writer-release').exists())
            terminal.write(b'i')
            terminal.read_until(b'Cache journal: WAL')
            (self.root/'writer-release').write_text('release')
            terminal.read_until(b'Saved.')
            terminal.write(b'q')
            self.assertEqual(terminal.wait(),0,bytes(terminal.output[-1000:]))
            self.assertNotIn(b'Traceback',terminal.output)
        self.assertEqual(self.connection.execute("SELECT saved FROM items WHERE json_extract(data,'$.title')='B'").fetchone(),(1,))
        if not cache_backend.wal_reset_fixed():
            manager = cache_backend.Checkpoints(self.connection)
            self.assertFalse(manager.active)
            self.assertIsNone(manager.thread)
            self.assertEqual(self.connection.execute('PRAGMA wal_autocheckpoint').fetchone(), (1000,))
            manager.close()


if __name__ == '__main__':
    unittest.main()
