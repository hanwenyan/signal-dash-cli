"""Complete prepared imports must remain visible without a restart/repair pass."""
import contextlib
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore, item_body
from test_prepared_cache import SOURCE, post
from test_release_review import notes
from test_api_archives import source as api_source
from test_dashboard import TerminalHarness

NOW = 1791936000


def body_last(row):
    return {**{key:value for key,value in row.items() if key != 'body'}, 'body':row['body']}


class MetadataCommitTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.clock = mock.patch.object(dashboard.time, 'time', return_value=NOW)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def original(self):
        return post('Release', 'OWN_COMPLETE_RELEASE_END', date='2026-10-13T12:00:00Z')

    def assert_ready(self, identity, prepared):
        row = self.connection.execute('SELECT data,summary,summary_version,queue_version FROM items '
                                      'WHERE source_id=? AND item_id=?', (identity,prepared.rows[0].identity)).fetchone()
        self.assertEqual(row, (prepared.rows[0].data, prepared.rows[0].summary,
                               dashboard.ITEM_SUMMARY_VERSION, dashboard.queue_store.PROJECTION_VERSION))

    def test_reordered_body_field_keeps_the_post_in_warm_source_unread_today_and_saved_queues(self):
        original = self.original()
        dashboard.cache_items(self.connection, 'feed', [original], 30)
        selected = dashboard.cached_items(self.connection, 'feed')[0]
        dashboard.set_item_flag(self.connection, 'feed', selected, 'saved', True)
        prepared = dashboard.prepare_cache_items('feed', [body_last(original)])
        self.assertNotEqual(prepared.rows[0].data, json.dumps(original))
        self.assertEqual(prepared.rows[0].summary, self.connection.execute('SELECT summary FROM items').fetchone()[0])
        with contextlib.closing(BodyStore(self.connection)) as bodies, \
                contextlib.closing(dashboard.make_queue_store(self.connection, [dict(SOURCE)], bodies)) as store:
            store.tick(NOW)
            before = copy.deepcopy(store.counts())
            self.assertEqual(len(store.rows(source_id='feed')), 1)
            snapshot = store.source_snapshot('feed', prepared)
            dashboard.cache_items(self.connection, 'feed', prepared, 30)
            store.source_changed(snapshot)
            # No explicit ensure_item_summaries: the atomic import must finish
            # with the exact metadata already prepared by its worker.
            self.assert_ready('feed', prepared)
            self.assertEqual(store.counts(), before)
            for options in ({'source_id':'feed'}, {'view':'unread'}, {'view':'today'}, {'view':'saved'}):
                rows = store.rows(**options)
                self.assertEqual(len(rows), 1)
                self.assertEqual(item_body(rows[0]), original['body'])

    def test_older_derived_version_restoration_keeps_a_full_fingerprint_change_visible(self):
        provider = 'gemini-api'
        incoming = notes(provider)
        dashboard.cache_items(self.connection, provider, incoming, 30)
        selected = dashboard.cached_items(self.connection, provider)[0]
        dashboard.set_item_flag(self.connection, provider, selected, 'read', True)
        with contextlib.closing(BodyStore(self.connection)) as bodies, \
                contextlib.closing(dashboard.make_queue_store(self.connection, [api_source(provider)], bodies)) as store:
            store.counts()
            old_summary = self.connection.execute('SELECT summary FROM items WHERE item_id=?', (selected['_item_id'],)).fetchone()[0]
            with self.connection:
                self.connection.execute("UPDATE items SET data=json_set(data,'$._note_digest',?) WHERE item_id=?",
                                        ('d' * 64, selected['_item_id']))
                self.connection.execute('UPDATE items SET summary=?,summary_version=?,queue_version=1 WHERE item_id=?',
                                        (old_summary, dashboard.ITEM_SUMMARY_VERSION, selected['_item_id']))
            prepared = dashboard.prepare_cache_items(provider, incoming)
            dashboard.cache_items(self.connection, provider, prepared, 30)
            self.assert_ready(provider, prepared)
            rows = store.rows(view='unread')
            self.assertEqual(len(rows), len(incoming))
            self.assertEqual(rows[0]['_read'], '0')
            self.assertIn('OWN_0_END', item_body(rows[0]))

    def test_a_trigger_that_rejects_repaired_metadata_rolls_back_content_flags_and_provenance(self):
        original = self.original()
        dashboard.cache_items(self.connection, 'feed', [original], 30,
                              dashboard.SourceRefresh([], feed_digest='known-good', etag='"known-good"'))
        dashboard.set_item_flag(self.connection, 'feed', dashboard.cached_items(self.connection, 'feed')[0], 'saved', True)
        before = (self.connection.execute('SELECT * FROM items').fetchall(),
                  self.connection.execute('SELECT * FROM source_state').fetchall())
        with self.connection:
            self.connection.execute('''CREATE TRIGGER reject_current_metadata AFTER UPDATE OF summary ON items
                WHEN NEW.position < 0 AND NEW.summary IS NOT NULL
                BEGIN UPDATE items SET summary=NULL,summary_version=0,queue_version=0
                    WHERE source_id=NEW.source_id AND item_id=NEW.item_id; END''')
        prepared = dashboard.prepare_cache_items('feed', [body_last(original)])
        with self.assertRaisesRegex(ValueError, 'prepared metadata.*keeping cached content'):
            dashboard.cache_items(self.connection, 'feed', prepared, 30,
                                  dashboard.SourceRefresh(prepared, feed_digest='replacement'))
        self.assertEqual((self.connection.execute('SELECT * FROM items').fetchall(),
                          self.connection.execute('SELECT * FROM source_state').fetchall()), before)

    def test_repair_uses_prepared_columns_without_json_html_or_original_body_loading(self):
        original = self.original()
        dashboard.cache_items(self.connection, 'feed', [original], 30)
        prepared = dashboard.prepare_cache_items('feed', [body_last(original)])
        with contextlib.ExitStack() as stack:
            for owner, name in ((dashboard.json,'loads'), (dashboard.json,'dumps'), (dashboard,'item_summary'),
                                (dashboard,'enrich_media'), (dashboard.queue_store,'projection'), (BodyStore,'read')):
                stack.enter_context(mock.patch.object(owner,name,side_effect=AssertionError(name+' on input loop')))
            dashboard.cache_items(self.connection, 'feed', prepared, 30)
        self.assert_ready('feed', prepared)

    def test_small_snapshot_check_is_bounded_and_does_not_repair_protected_history(self):
        for count in (0, 2048):
            with self.subTest(history=count), contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                if count:
                    dashboard.cache_items(connection, 'feed', [post(str(i)) for i in range(count)], 30)
                    with connection:
                        connection.execute('UPDATE items SET saved=1,summary=NULL,summary_version=0,queue_version=0')
                before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
                prepared = dashboard.prepare_cache_items('feed', [post(f'New {i}') for i in range(3)])
                statements, steps = [], [0]
                connection.set_trace_callback(statements.append)
                connection.set_progress_handler(lambda: steps.__setitem__(0,steps[0]+1) or 0, 1)
                changes = connection.total_changes
                try:
                    dashboard.cache_items(connection, 'feed', prepared, 30)
                finally:
                    connection.set_trace_callback(None)
                    connection.set_progress_handler(None, 0)
                self.assertLess(steps[0], 2000)
                self.assertEqual(connection.total_changes-changes, len(prepared)+1+int(bool(count)))
                self.assertEqual(connection.execute('SELECT * FROM items WHERE saved=1 ORDER BY item_id').fetchall(), before)
                checks = [sql for sql in statements if sql.lstrip().startswith('SELECT item_id FROM items INDEXED')]
                self.assertEqual(len(checks), 1)
                self.assertFalse(any(sql.lstrip().upper().startswith('SELECT ') and 'DATA' in sql.upper() for sql in statements))
                plan = connection.execute('EXPLAIN QUERY PLAN '+checks[0]).fetchall()
                self.assertIn('items_source_position (source_id=? AND position>? AND position<?)', str(plan))

    def test_hidden_saved_current_records_are_ready_before_they_are_unhidden(self):
        original = self.original()
        dashboard.cache_items(self.connection, 'feed', [original], 30)
        selected = dashboard.cached_items(self.connection, 'feed')[0]
        for flag in ('read','saved','hidden'):
            dashboard.set_item_flag(self.connection, 'feed', selected, flag, True)
        prepared = dashboard.prepare_cache_items('feed', [body_last(original)])
        dashboard.cache_items(self.connection, 'feed', prepared, 30)
        self.assert_ready('feed', prepared)
        self.assertEqual(self.connection.execute('SELECT read,saved,hidden FROM items').fetchone(), (1,1,1))
        dashboard.set_item_flag(self.connection, 'feed', selected, 'hidden', False)
        with contextlib.closing(BodyStore(self.connection)) as bodies, \
                contextlib.closing(dashboard.make_queue_store(self.connection, [dict(SOURCE)], bodies)) as store:
            row = store.rows(source_id='feed')[0]
            self.assertEqual((row['_read'],row['_saved'],item_body(row)), ('1','1',original['body']))

    def test_repeated_identity_uses_last_prepared_metadata_without_false_invalidation_writes(self):
        original = self.original()
        dashboard.cache_items(self.connection, 'feed', [original], 30)
        prepared = dashboard.prepare_cache_items('feed', [body_last(original), original, body_last(original)])
        changes = self.connection.total_changes
        dashboard.cache_items(self.connection, 'feed', prepared, 30)
        self.assert_ready('feed', prepared)
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone(), (1,))
        # Three upserts, one publication invalidation and one state write.
        self.assertEqual(self.connection.total_changes-changes, 5)

    def test_empty_snapshot_skips_the_metadata_check_and_keeps_protected_history(self):
        original = self.original()
        dashboard.cache_items(self.connection, 'feed', [original], 30)
        selected = dashboard.cached_items(self.connection, 'feed')[0]
        dashboard.set_item_flag(self.connection, 'feed', selected, 'saved', True)
        before = self.connection.execute('SELECT * FROM items').fetchall()
        statements = []
        self.connection.set_trace_callback(statements.append)
        try:
            dashboard.cache_items(self.connection, 'feed', dashboard.prepare_cache_items('feed', []), 30)
        finally:
            self.connection.set_trace_callback(None)
        self.assertEqual(self.connection.execute('SELECT * FROM items').fetchall(), before)
        self.assertFalse(any(sql.lstrip().startswith('SELECT item_id FROM items INDEXED') for sql in statements))

    def test_a_late_state_failure_rolls_back_the_successful_metadata_repair(self):
        original = self.original()
        dashboard.cache_items(self.connection, 'feed', [original], 30,
                              dashboard.SourceRefresh([], feed_digest='known-good'))
        before = (self.connection.execute('SELECT * FROM items').fetchall(),
                  self.connection.execute('SELECT * FROM source_state').fetchall())
        self.connection.execute("CREATE TRIGGER reject_snapshot BEFORE INSERT ON source_state "
                                "BEGIN SELECT RAISE(ABORT,'controlled state failure'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'controlled state failure'):
            dashboard.cache_items(self.connection, 'feed', dashboard.prepare_cache_items('feed',[body_last(original)]), 30)
        self.assertEqual((self.connection.execute('SELECT * FROM items').fetchall(),
                          self.connection.execute('SELECT * FROM source_state').fetchall()), before)

    def test_older_raw_only_writers_still_invalidate_metadata_until_explicitly_repaired(self):
        original = self.original()
        dashboard.cache_items(self.connection, 'feed', [original], 30)
        with self.connection:
            self.connection.execute('UPDATE items SET data=?', (json.dumps({**original,'body':'RAW_WRITER_OWN_END'}),))
        self.assertEqual(self.connection.execute('SELECT summary,summary_version,queue_version FROM items').fetchone(), (None,0,0))
        dashboard.ensure_item_summaries(self.connection, 'feed')
        with contextlib.closing(BodyStore(self.connection)) as bodies, \
                contextlib.closing(dashboard.make_queue_store(self.connection, [dict(SOURCE)], bodies)) as store:
            self.assertEqual(item_body(store.rows(source_id='feed')[0]), 'RAW_WRITER_OWN_END')

    def test_real_pty_source_refresh_keeps_the_same_body_readable_and_commits_ready_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, cache, gate, started = (root/name for name in ('config.toml','cache.sqlite3','gate','started'))
            original = post('Release', 'PTY_OWN_COMPLETE_BODY_END', date=datetime.now(timezone.utc).isoformat())
            incoming = body_last(original)
            config.write_text('[[sources]]\nid="feed"\ntitle="Release fixture"\ntype="rss"\nurl="https://fixture.invalid/feed"\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'feed', [original], 30)
            bootstrap = f'''import dashboard,time
from pathlib import Path
def refresh(source,*args,**kwargs):
    Path({str(started)!r}).write_text('started')
    deadline=time.monotonic()+4
    while not Path({str(gate)!r}).exists() and time.monotonic()<deadline: time.sleep(.005)
    assert Path({str(gate)!r}).exists(), 'controlled source gate timed out'
    return dashboard.SourceRefresh(dashboard.prepare_cache_items('feed',[{incoming!r}]))
dashboard.refresh_prepared_source=refresh
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network forbidden'))
dashboard.main()
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'PTY_OWN_COMPLETE_BODY_END')
                deadline = time.monotonic()+2
                while not started.exists() and time.monotonic()<deadline:
                    time.sleep(.005)
                self.assertTrue(started.exists())
                gate.write_text('release')
                # Curses may preserve the common status prefix and emit only
                # its changed suffix; do not require one contiguous full line.
                terminal.read_until(b'1 items.')
                terminal.write(b'\t\x1b[C\x1b[B\x1b[Aq')
                self.assertEqual(terminal.wait(), 0)
                self.assertNotIn(b'Traceback', terminal.output)
                self.assertNotIn(b'No items', terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                prepared = dashboard.prepare_cache_items('feed', [incoming])
                data, summary, version = connection.execute('SELECT data,summary,queue_version FROM items').fetchone()
                self.assertEqual((data,summary,version), (prepared.rows[0].data,prepared.rows[0].summary,
                                                         dashboard.queue_store.PROJECTION_VERSION))

    def test_raw_only_body_reordering_and_json_whitespace_keep_correct_existing_metadata(self):
        original = self.original()
        dashboard.cache_items(self.connection, 'feed', [original], 30)
        before = self.connection.execute('SELECT summary,summary_version,queue_version FROM items').fetchone()
        for payload in (json.dumps(body_last(original)), json.dumps(body_last(original), indent=2)):
            with self.connection:
                self.connection.execute('UPDATE items SET data=?', (payload,))
            self.assertEqual(self.connection.execute('SELECT summary,summary_version,queue_version FROM items').fetchone(), before)

    def test_raw_only_body_type_metadata_or_malformed_json_edits_still_invalidate(self):
        original = self.original()
        for payload in (json.dumps({**original,'body':'OTHER_BODY'}), json.dumps({**original,'title':'Other title'}),
                        json.dumps({**original,'body':None}), json.dumps({key:value for key,value in original.items() if key != 'body'}),
                        '{malformed'):
            with self.subTest(payload=payload[:50]):
                dashboard.cache_items(self.connection, 'feed', [original], 30)
                with self.connection:
                    self.connection.execute('UPDATE items SET data=?', (payload,))
                self.assertEqual(self.connection.execute('SELECT summary,summary_version,queue_version FROM items').fetchone(), (None,0,0))

    def test_null_missing_and_boolean_numeric_body_types_are_not_certified_as_equivalent(self):
        original = self.original()
        prepared = dashboard.prepare_cache_items('feed', [original])
        row = prepared.rows[0]
        # Simulate old cache writers with non-string body values. Restoring
        # their old derived columns must not make a type-only edit invisible.
        for previous, replacement in ((None,'missing'), (False,0), (True,1)):
            with self.subTest(previous=previous, replacement=replacement):
                dashboard.cache_items(self.connection, 'feed', [original], 30)
                before = {**original,'body':previous}
                after = ({key:value for key,value in original.items() if key != 'body'} if replacement == 'missing'
                         else {**original,'body':replacement})
                with self.connection:
                    self.connection.execute('UPDATE items SET data=?', (json.dumps(before),))
                    self.connection.execute(dashboard.ITEM_METADATA_SQL,
                        (row.summary, prepared.summary_version, *row.projection, 'feed', row.identity))
                    self.connection.execute('UPDATE items SET data=?', (json.dumps(after),))
                self.assertEqual(self.connection.execute('SELECT summary,summary_version,queue_version FROM items').fetchone(), (None,0,0))

    def test_known_legacy_trigger_upgrades_without_changing_rows_flags_or_user_indexes(self):
        legacy = '''CREATE TRIGGER invalidate_item_summary AFTER UPDATE OF data ON items
            WHEN NEW.data != OLD.data AND NEW.summary IS OLD.summary AND NEW.summary_version = OLD.summary_version
            BEGIN UPDATE items SET summary = NULL, summary_version = 0
                WHERE source_id = NEW.source_id AND item_id = NEW.item_id; END'''
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)/'legacy.sqlite3'
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'feed', [self.original()], 30)
                connection.execute('UPDATE items SET read=1,saved=1,hidden=1')
                connection.execute('CREATE INDEX user_custom_body ON items(data)')
                connection.execute('DROP TRIGGER invalidate_item_summary')
                connection.execute(legacy)
                connection.commit()
                before = connection.execute('SELECT * FROM items').fetchall(), connection.execute('SELECT * FROM source_state').fetchall()
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual((connection.execute('SELECT * FROM items').fetchall(), connection.execute('SELECT * FROM source_state').fetchall()), before)
                self.assertIsNotNone(connection.execute("SELECT sql FROM sqlite_master WHERE name='user_custom_body'").fetchone())
                self.assertIn('json_remove', connection.execute("SELECT sql FROM sqlite_master WHERE name='invalidate_item_summary'").fetchone()[0])

    def test_unknown_reserved_trigger_is_not_overwritten_and_schema_changes_roll_back(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)/'custom.sqlite3'
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'feed', [self.original()], 30)
                with connection:
                    connection.execute('DROP TRIGGER invalidate_item_summary')
                    connection.execute('CREATE TRIGGER invalidate_item_summary AFTER UPDATE OF data ON items BEGIN SELECT 1; END')
                    connection.execute('DROP INDEX items_today_order')
                before = connection.execute('SELECT * FROM items').fetchall(), connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
            with self.assertRaisesRegex(ValueError, 'reserved derived queue trigger.*not replaced'):
                dashboard.open_cache(cache)
            with contextlib.closing(sqlite3.connect(cache)) as connection:
                self.assertEqual((connection.execute('SELECT * FROM items').fetchall(), connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()), before)

    def test_a_later_schema_error_rolls_back_a_known_trigger_upgrade(self):
        legacy = '''CREATE TRIGGER invalidate_item_summary AFTER UPDATE OF data ON items
            WHEN NEW.data != OLD.data AND NEW.summary IS OLD.summary AND NEW.summary_version = OLD.summary_version
            BEGIN UPDATE items SET summary = NULL, summary_version = 0
                WHERE source_id = NEW.source_id AND item_id = NEW.item_id; END'''
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)/'rollback.sqlite3'
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                connection.execute('DROP TRIGGER invalidate_item_summary')
                connection.execute(legacy)
                connection.execute('DROP TRIGGER invalidate_queue_projection')
                connection.execute('CREATE TRIGGER invalidate_queue_projection AFTER UPDATE OF summary ON items BEGIN SELECT 1; END')
                connection.commit()
                before = connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
            with self.assertRaisesRegex(ValueError, 'reserved derived queue trigger.*not replaced'):
                dashboard.open_cache(cache)
            with contextlib.closing(sqlite3.connect(cache)) as connection:
                self.assertEqual(connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall(), before)


if __name__ == '__main__':
    unittest.main()
