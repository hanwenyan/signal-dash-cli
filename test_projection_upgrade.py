"""Known projection-v2/v3 upgrades avoid unrelated field/body work."""
import json
import sqlite3
import unittest
from unittest import mock

import dashboard
import feed_sources
from item_store import BodyStore
import queue_store
from test_api_archives import archive


SOURCE = {'id': 'feed', 'title': 'Fixture', 'type': 'rss', 'url': 'https://fixture.invalid/feed'}
PRESERVED = 'source_id,item_id,position,data,read,saved,hidden,updated_at,summary,summary_version,queue_digest'


class ProjectionUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        rows = [
            {'title': 'Mixed CASE', 'body': '<p>OWN_DAY_BODY</p><img src="https://fixture.invalid/photo.png">',
             'url': 'https://fixture.invalid/day', 'published': '2026-10-10', 'author': '/u/Example',
             'categories': '["Research", "BENCHMARKS"]', '_kind': 'feed'},
            {'title': 'Exact time', 'body': 'OWN_EXACT_BODY', 'url': 'https://fixture.invalid/exact',
             'published': '2026-10-10T12:34:56Z', 'video': 'https://fixture.invalid/video.mp4', '_kind': 'feed'},
            *feed_sources.parse_index('gemini-api', archive('gemini-api', 1)),
        ]
        dashboard.cache_items(self.connection, 'feed', rows, 30)
        dashboard.cache_items(self.connection, 'other', rows, 30)
        with self.connection:
            # v2 had the same fields/date/filter/media semantics except that
            # release-note duplicate keys held the canonical destination only.
            self.connection.execute("UPDATE items SET queue_story=json_extract(summary,'$._story_url'), queue_version=2, "
                                    "read=(position=0),saved=(position=1),hidden=(position=2)")

    def state(self):
        return (self.connection.execute(f'SELECT {PRESERVED} FROM items ORDER BY source_id,item_id').fetchall(),
                self.connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall())

    def expected(self):
        return {identity: queue_store.projection(summary, dashboard.timestamp_seconds)
                for identity, summary in self.connection.execute("SELECT item_id,summary FROM items WHERE source_id='feed'")}

    def actual(self):
        return {row[0]: tuple(row[1:]) for row in self.connection.execute(
            'SELECT item_id,' + ','.join(queue_store.PROJECTION_NAMES) + " FROM items WHERE source_id='feed'")}

    def test_verified_v2_rows_update_only_keys_and_version_without_reprojecting_or_loading_bodies(self):
        before, expected = self.state(), self.expected()
        untouched = self.connection.execute("SELECT * FROM items WHERE source_id='other' ORDER BY item_id").fetchall()
        def authorize(action, table, field, *_):
            if table == 'items' and (action == sqlite3.SQLITE_READ and field == 'data'
                                     or action == sqlite3.SQLITE_UPDATE and field not in {'queue_story', 'queue_version'}):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            with mock.patch.object(queue_store, 'projection', side_effect=AssertionError('unrelated projection recomputed')), \
                 mock.patch.object(BodyStore, 'read', side_effect=AssertionError('body loaded')):
                dashboard.ensure_item_summaries(self.connection, 'feed')
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.actual(), expected)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.connection.execute("SELECT * FROM items WHERE source_id='other' ORDER BY item_id").fetchall(), untouched)

    def test_v1_date_and_media_fields_still_take_the_complete_projector(self):
        expected = self.expected()
        with self.connection:
            self.connection.execute("UPDATE items SET queue_version=1,queue_time=1,queue_until=2,queue_media=0,queue_title='wrong' WHERE source_id='feed'")
        with mock.patch.object(queue_store, 'projection', wraps=queue_store.projection) as project:
            dashboard.ensure_item_summaries(self.connection, 'feed')
        self.assertEqual(project.call_count, 3)
        self.assertEqual(self.actual(), expected)

    def test_unicode_tables_changed_by_a_python_upgrade_cannot_preserve_obsolete_filters(self):
        # These uppercase letters are uncased under Python 3.12's Unicode 15,
        # but gain casefold mappings under Python 3.14's Unicode 16. Simulate
        # the actual old producer's normalized fields, not a corrupt summary.
        row = {'title': 'Lab \ua7cb', 'author': '/u/\u1c89', 'categories': json.dumps(['\ua7cb']),
               'body': 'OWN_UNICODE_BODY', 'url': 'https://fixture.invalid/unicode', '_kind': 'feed'}
        dashboard.cache_items(self.connection, 'feed', [row], 30)
        identity = dashboard.item_id('feed', row)
        old_filters = ('lab \ua7cb', '\u1c89', json.dumps(['\ua7cb']))
        with self.connection:
            self.connection.execute('UPDATE items SET queue_version=2,queue_title=?,queue_author=?,queue_categories=? '
                                    'WHERE source_id=? AND item_id=?', (*old_filters, 'feed', identity))
        before, expected = self.state(), self.expected()
        needs_repair = expected[identity][3:6] != old_filters
        with mock.patch.object(queue_store, 'projection', wraps=queue_store.projection) as project:
            dashboard.ensure_item_summaries(self.connection, 'feed')
        self.assertEqual(self.actual(), expected)
        self.assertEqual(project.call_count, int(needs_repair))
        self.assertEqual(self.state(), before)

    def test_corrupt_v2_digest_repairs_only_that_original_and_does_not_trust_other_fields(self):
        with self.connection:
            self.connection.execute("UPDATE items SET queue_digest='bad',queue_time=1,queue_media=0 WHERE source_id='feed' AND position=0")
        statements, expected = [], self.expected()
        self.connection.set_trace_callback(statements.append)
        try:
            with mock.patch.object(queue_store, 'projection', wraps=queue_store.projection) as project:
                dashboard.ensure_item_summaries(self.connection, 'feed')
        finally:
            self.connection.set_trace_callback(None)
        self.assertEqual(project.call_count, 1)
        self.assertEqual(len([sql for sql in statements if sql.startswith('SELECT data FROM items')]), 1)
        self.assertEqual(self.actual(), expected)

    def test_missing_or_old_summary_does_not_enter_the_known_projection_fast_path(self):
        for assignment in ('summary=NULL', 'summary_version=0'):
            with self.subTest(assignment=assignment):
                with self.connection:
                    self.connection.execute("UPDATE items SET queue_version=2 WHERE source_id='feed'")
                    self.connection.execute('UPDATE items SET ' + assignment + " WHERE source_id='feed' AND position=1")
                with mock.patch.object(queue_store, 'projection', wraps=queue_store.projection) as project:
                    dashboard.ensure_item_summaries(self.connection, 'feed')
                self.assertEqual(project.call_count, 1)
                self.assertTrue(all(row[-1] == queue_store.PROJECTION_VERSION for row in self.actual().values()))

    def test_unknown_projection_versions_are_recomputed(self):
        expected = self.expected()
        with self.connection:
            self.connection.execute("UPDATE items SET queue_version=99,queue_time=1 WHERE source_id='feed'")
        with mock.patch.object(queue_store, 'projection', wraps=queue_store.projection) as project:
            dashboard.ensure_item_summaries(self.connection, 'feed')
        self.assertEqual(project.call_count, 3)
        self.assertEqual(self.actual(), expected)

    def test_future_target_versions_cannot_reuse_the_v2_to_v4_shortcut(self):
        with mock.patch.object(queue_store, 'PROJECTION_VERSION', 5), \
             mock.patch.object(queue_store, 'projection', wraps=queue_store.projection) as project:
            expected = self.expected()
            project.reset_mock()
            dashboard.ensure_item_summaries(self.connection, 'feed')
        self.assertEqual(project.call_count, 3)
        self.assertEqual(self.actual(), expected)

    def test_late_upgrade_failure_rolls_back_all_prior_key_promotions(self):
        before = self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()
        with self.connection:
            self.connection.execute("CREATE TRIGGER reject_late_upgrade BEFORE UPDATE OF queue_version ON items "
                                    f"WHEN NEW.source_id='feed' AND NEW.queue_version={queue_store.PROJECTION_VERSION} AND "
                                    f"(SELECT COUNT(*) FROM items WHERE source_id='feed' AND queue_version={queue_store.PROJECTION_VERSION})>0 "
                                    "BEGIN SELECT RAISE(ABORT,'controlled upgrade failure'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'controlled upgrade failure'):
            dashboard.ensure_item_summaries(self.connection, 'feed')
        self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall(), before)

    def test_successful_upgrade_repeats_without_projection_or_metadata_writes(self):
        dashboard.ensure_item_summaries(self.connection, 'feed')
        changes, before = self.connection.total_changes, self.state()
        with mock.patch.object(queue_store, 'projection', side_effect=AssertionError('warm projection')):
            for _ in range(20):
                dashboard.ensure_item_summaries(self.connection, 'feed')
        self.assertEqual(self.connection.total_changes, changes)
        self.assertEqual(self.state(), before)


if __name__ == '__main__':
    unittest.main()
