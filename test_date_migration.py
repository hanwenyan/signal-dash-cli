"""Date-policy upgrades preserve original records, flags and HTTP last-good state."""
import contextlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import dashboard
import queue_store
from item_store import BodyStore, item_body
from test_date_policy import NOW, story
from test_http_cache import requests, response

LEGACY_COLUMNS = (
    ('queue_story', 'TEXT'), ('queue_time', 'REAL'), ('queue_media', 'INTEGER'),
    ('queue_title', 'TEXT'), ('queue_author', 'TEXT'), ('queue_categories', 'TEXT'),
    ('queue_digest', 'TEXT'), ('queue_version', 'INTEGER NOT NULL DEFAULT 0'),
)
ORIGINAL_FIELDS = 'source_id,item_id,position,data,read,saved,hidden,updated_at'


def legacy_cache(path, items):
    """A v1 schema with LA-interpreted dates; never open the user's cache."""
    with contextlib.closing(sqlite3.connect(path)) as connection, connection:
        connection.execute('CREATE TABLE items (source_id TEXT NOT NULL,item_id TEXT NOT NULL,'
            'position INTEGER NOT NULL,data TEXT NOT NULL,read INTEGER NOT NULL DEFAULT 0,'
            'saved INTEGER NOT NULL DEFAULT 0,hidden INTEGER NOT NULL DEFAULT 0,updated_at REAL NOT NULL,'
            'summary TEXT,summary_version INTEGER NOT NULL DEFAULT 0,' +
            ','.join(f'{name} {kind}' for name, kind in LEGACY_COLUMNS) +
            ',PRIMARY KEY(source_id,item_id))')
        connection.execute('CREATE TABLE source_state (source_id TEXT PRIMARY KEY,refreshed_at REAL,'
            "error TEXT NOT NULL DEFAULT '',checked_at REAL,newest_at REAL,item_count INTEGER,"
            "request_key TEXT NOT NULL DEFAULT '',etag TEXT NOT NULL DEFAULT '',"
            "last_modified TEXT NOT NULL DEFAULT '',content_at REAL,attempt_key TEXT NOT NULL DEFAULT '',"
            "failures INTEGER NOT NULL DEFAULT 0,feed_digest TEXT NOT NULL DEFAULT '')")
        for name, columns in (('items_queue_story', 'queue_story, source_id, position'),
                              ('items_queue_time', 'queue_time DESC, source_id, position')):
            connection.execute(f'CREATE INDEX {name} ON items ({columns}) WHERE hidden = 0 AND queue_version = 1')
        connection.execute('CREATE INDEX items_missing_projection ON items (source_id, item_id) '
            'WHERE hidden = 0 AND (summary IS NULL OR summary_version != 1 OR queue_version != 1)')
        connection.execute('CREATE INDEX custom_keep ON items (saved, item_id)')
        newest = None
        for position, item in enumerate(items):
            summary = dashboard.item_summary(item)
            def legacy_stamp(value):
                value_stamp = dashboard.timestamp_seconds(value)
                if value_stamp is not None and len(value) == 10:
                    return value_stamp + 7 * 3600
                return value_stamp
            projection = (*queue_store.projection(summary, legacy_stamp)[:7], 1)
            if projection[1] is not None:
                newest = max(newest, projection[1]) if newest is not None else projection[1]
            connection.execute('INSERT INTO items VALUES (' + ','.join('?' for _ in range(18)) + ')',
                ('feed', dashboard.item_id('feed', item), position, json.dumps(item),
                 position % 2, int(position == 0), int(position == len(items) - 1), NOW,
                 summary, 1, *projection))
        connection.execute('INSERT INTO source_state VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('feed', NOW, '', NOW, newest, len(items), 'old-parser-key', '"legacy-tag"',
             'Sat, 10 Oct 2026 16:00:00 GMT', NOW, 'old-parser-key', 0, 'legacy-digest'))


class DateMigrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'legacy.sqlite3'
        self.items = [story('Day', '2026-10-10', url='https://fixture.invalid/day'),
                      story('Exact', '2026-10-10T16:00:00Z', url='https://fixture.invalid/exact'),
                      story('Hidden day', '2026-10-09', url='https://fixture.invalid/hidden')]
        legacy_cache(self.path, self.items)
        self.source = {'id': 'feed', 'title': 'Fixture', 'type': 'rss', 'url': 'https://example.com/feed'}
        self.addCleanup(dashboard.clear_content_caches)

    def originals(self, connection):
        return connection.execute(f'SELECT {ORIGINAL_FIELDS} FROM items ORDER BY item_id').fetchall()

    def test_valid_summaries_upgrade_without_body_reads_including_hidden_rows_and_repeat_is_noop(self):
        with contextlib.closing(dashboard.open_cache(self.path)) as connection:
            before = self.originals(connection)
            source_state = connection.execute('SELECT * FROM source_state').fetchall()
            custom = connection.execute("SELECT sql FROM sqlite_master WHERE name='custom_keep'").fetchone()
            def deny_body(action, table, field, *_):
                return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items' and field == 'data' else sqlite3.SQLITE_OK
            connection.set_authorizer(deny_body)
            dashboard.ensure_item_summaries(connection, 'feed')
            changes = connection.total_changes
            dashboard.ensure_item_summaries(connection, 'feed')
            self.assertEqual(connection.total_changes, changes)
            values = connection.execute('SELECT queue_time,queue_until,queue_version FROM items ORDER BY position').fetchall()
            self.assertEqual(values[0], (NOW - 40 * 3600, NOW - 16 * 3600, queue_store.PROJECTION_VERSION))
            self.assertEqual(values[1][0], values[1][1])
            self.assertTrue(all(value[2] == queue_store.PROJECTION_VERSION for value in values))
            connection.set_authorizer(None)
            self.assertEqual(self.originals(connection), before)
            self.assertEqual(connection.execute('SELECT * FROM source_state').fetchall(), source_state)
            self.assertEqual(connection.execute("SELECT sql FROM sqlite_master WHERE name='custom_keep'").fetchone(), custom)
            with contextlib.closing(BodyStore(connection)) as bodies, \
                 contextlib.closing(dashboard.make_queue_store(connection, [self.source], bodies)) as store:
                self.assertEqual(item_body(store.rows(source_id='feed')[0]), 'Day_OWN_COMPLETE_END')
                with connection:
                    connection.execute('UPDATE items SET hidden=0')
                self.assertEqual(len(store.rows(source_id='feed')), 3)

    def test_missing_or_corrupt_summary_falls_back_only_to_that_original(self):
        for corruption in ('missing', 'digest'):
            with self.subTest(corruption=corruption), contextlib.closing(dashboard.open_cache(self.path)) as connection:
                with connection:
                    connection.execute('UPDATE items SET queue_version=1')
                    connection.execute('UPDATE items SET summary=NULL WHERE position=1' if corruption == 'missing'
                                       else "UPDATE items SET queue_digest='bad' WHERE position=1")
                original = self.originals(connection)
                statements = []
                connection.set_trace_callback(statements.append)
                dashboard.ensure_item_summaries(connection, 'feed')
                connection.set_trace_callback(None)
                reads = [sql for sql in statements if sql.startswith('SELECT data FROM items')]
                self.assertEqual(len(reads), 1)
                self.assertIn(dashboard.item_id('feed', self.items[1]), reads[0])
                self.assertEqual(self.originals(connection), original)

    def test_projection_failure_rolls_back_already_upgraded_rows(self):
        with contextlib.closing(dashboard.open_cache(self.path)) as connection:
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            with connection:
                connection.execute("CREATE TRIGGER reject_date_upgrade BEFORE UPDATE OF queue_version ON items "
                    f"WHEN NEW.queue_version={queue_store.PROJECTION_VERSION} AND "
                    f"(SELECT COUNT(*) FROM items WHERE queue_version={queue_store.PROJECTION_VERSION})>0 "
                    "BEGIN SELECT RAISE(ABORT,'fixture interruption'); END")
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'fixture interruption'):
                dashboard.ensure_item_summaries(connection, 'feed')
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)

    def test_rebuilt_identical_summary_does_not_invalidate_its_new_projection(self):
        with contextlib.closing(dashboard.open_cache(self.path)) as connection:
            dashboard.ensure_item_summaries(connection, 'feed')
            with connection:
                connection.execute('UPDATE items SET summary=NULL,summary_version=0')
            self.assertEqual(connection.execute('SELECT DISTINCT queue_version FROM items').fetchall(), [(0,)])
            dashboard.ensure_item_summaries(connection, 'feed')
            self.assertEqual(connection.execute('SELECT DISTINCT queue_version FROM items').fetchall(),
                             [(queue_store.PROJECTION_VERSION,)])
            changes = connection.total_changes
            dashboard.ensure_item_summaries(connection, 'feed')
            self.assertEqual(connection.total_changes, changes)

    def test_unknown_reserved_trigger_is_not_replaced_and_schema_upgrade_rolls_back(self):
        with contextlib.closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute('CREATE TRIGGER invalidate_queue_projection AFTER UPDATE OF summary ON items '
                'BEGIN UPDATE items SET queue_version=77 WHERE item_id=NEW.item_id; END')
            before = connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
        with self.assertRaisesRegex(ValueError, 'trigger has an unknown definition'):
            dashboard.open_cache(self.path)
        with contextlib.closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall(), before)

    def test_unknown_reserved_index_aborts_entire_schema_upgrade_and_closes_connection(self):
        with contextlib.closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute('DROP INDEX items_queue_time')
            connection.execute('CREATE INDEX items_queue_time ON items (queue_title)')
            before = connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
            originals = self.originals(connection)
        actual = sqlite3.connect(self.path)
        with mock.patch.object(dashboard.sqlite3, 'connect', return_value=actual):
            with self.assertRaisesRegex(ValueError, 'unknown definition'):
                dashboard.open_cache(self.path)
        with self.assertRaises(sqlite3.ProgrammingError):
            actual.execute('SELECT 1')
        with contextlib.closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall(), before)
            self.assertEqual(self.originals(connection), originals)

    def test_known_legacy_indexes_are_replaced_with_current_predicates_and_reopen_is_stable(self):
        previous = None
        for _ in range(2):
            with contextlib.closing(dashboard.open_cache(self.path)) as connection:
                definitions = connection.execute("SELECT name,sql FROM sqlite_master WHERE type='index' AND name LIKE 'items_queue_%' ORDER BY name").fetchall()
                self.assertEqual(len(definitions), 3)
                self.assertTrue(all(f'queue_version = {queue_store.PROJECTION_VERSION}' in sql for _, sql in definitions))
                missing = connection.execute("SELECT sql FROM sqlite_master WHERE name='items_missing_projection'").fetchone()[0]
                self.assertNotIn('hidden = 0', missing)
                if previous is not None:
                    self.assertEqual(definitions, previous)
                previous = definitions

    def test_interrupted_schema_upgrade_rolls_back_and_closes_its_connection(self):
        with contextlib.closing(sqlite3.connect(self.path)) as connection:
            before = connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
        actual = sqlite3.connect(self.path)
        ensure = dashboard.cache_projection.ensure_index
        def interrupt(connection, name, *args, **kwargs):
            if name == 'items_queue_time':
                raise KeyboardInterrupt('fixture interruption')
            return ensure(connection, name, *args, **kwargs)
        with mock.patch.object(dashboard.sqlite3, 'connect', return_value=actual), \
             mock.patch.object(dashboard.cache_projection, 'ensure_index', side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                dashboard.open_cache(self.path)
        with self.assertRaises(sqlite3.ProgrammingError):
            actual.execute('SELECT 1')
        with contextlib.closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall(), before)

    def test_legacy_newest_age_is_explicitly_untrusted_until_a_full_refresh(self):
        with contextlib.closing(dashboard.open_cache(self.path)) as connection:
            dashboard.load_source_state(connection, self.source)
            self.assertEqual(self.source['_date_available'], '')
            self.assertEqual(self.source['_newest_at'], '')
            health = dashboard.source_health_item(self.source, NOW)
            self.assertEqual(health['_health_age'], 'unknown')
            self.assertIn('unknown until a full refresh', dashboard.html_to_text(health['body']))
            self.assertNotIn('not reported by last fetch', dashboard.html_to_text(health['body']))
            self.assertIn('needs a full refresh', dashboard.html_to_text(health['body']))
            before = connection.execute('SELECT * FROM source_state').fetchall()
            with self.assertRaisesRegex(ValueError, 'no committed source snapshot'):
                dashboard.record_source_unchanged(connection, 'feed', dashboard.SourceRefresh(None))
            self.assertEqual(connection.execute('SELECT * FROM source_state').fetchall(), before)
            state = {field: self.source.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}
            # Even a coincidentally current key must not bypass provenance repair.
            state['request_key'] = dashboard.source_request_key(self.source)
            with requests(response(ETag='"new-tag"')) as opener:
                update = dashboard.refresh_prepared_source(self.source, state)
            request = opener.open.call_args.args[0]
            self.assertIsNone(request.get_header('If-none-match'))
            self.assertIsNotNone(update.items)
            dashboard.commit_source_refresh(connection, self.source, update)
            dashboard.load_source_state(connection, self.source)
            self.assertEqual(self.source['_date_available'], '1')
            self.assertNotIn('_date_notice', self.source)

    def test_identical_snapshot_does_not_skip_date_provenance_repair(self):
        with contextlib.closing(dashboard.open_cache(self.path)) as connection:
            dashboard.cache_items(connection, 'feed', [story('Current', '2026-10-10')])
            with mock.patch.object(dashboard, 'source_items', return_value=[story('Current', '2026-10-10')]):
                first = dashboard.refresh_source(self.source)
                dashboard.cache_items(connection, 'feed', first.items, http_state=first)
                with connection:
                    connection.execute('UPDATE source_state SET newest_published=NULL')
                dashboard.load_source_state(connection, self.source)
                state = {field: self.source.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}
                second = dashboard.refresh_source(self.source, state)
            self.assertIsNotNone(second.items)
            dashboard.commit_source_refresh(connection, self.source, second)
            dashboard.load_source_state(connection, self.source)
            self.assertEqual(self.source['_newest_published'], '2026-10-10')

    def test_original_content_changes_invalidate_provenance_but_flags_do_not(self):
        with contextlib.closing(dashboard.open_cache(self.path)) as connection:
            dashboard.cache_items(connection, 'feed', [story('Current', '2026-10-10')])
            item = dashboard.cached_items(connection, 'feed')[0]
            for flag in ('saved', 'read', 'hidden'):
                dashboard.set_item_flag(connection, 'feed', item, flag, True)
                self.assertEqual(connection.execute('SELECT newest_published FROM source_state').fetchone(), ('2026-10-10',))
            with connection:
                connection.execute('UPDATE items SET data=?', (json.dumps(story('Different', '2026-10-11')),))
            self.assertEqual(connection.execute('SELECT newest_published FROM source_state').fetchone(), (None,))

    def test_full_refresh_keeps_existing_saved_read_hidden_flags_and_day_string(self):
        with contextlib.closing(dashboard.open_cache(self.path)) as connection:
            flags = connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall()
            dashboard.cache_items(connection, 'feed', self.items)
            self.assertEqual(connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall(), flags)
            dashboard.load_source_state(connection, self.source)
            self.assertEqual(self.source['_newest_published'], '2026-10-10T16:00:00Z')
            self.assertEqual(self.source['_date_available'], '1')
            self.assertEqual(json.loads(connection.execute('SELECT data FROM items WHERE position=(SELECT MIN(position) FROM items)').fetchone()[0])['published'], '2026-10-10')


if __name__ == '__main__':
    unittest.main()
