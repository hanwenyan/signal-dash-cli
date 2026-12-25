"""Reuse badges only when complete source membership and flags stay unchanged."""
import hashlib
import sqlite3
import unittest
from unittest import mock
import weakref

import dashboard
import queue_store
from item_store import BodyStore


class RefreshMembershipTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.clock = mock.patch.object(dashboard.time, 'time', lambda: 1791676800)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.sources = [
            {'id': 'a', 'title': 'A', 'type': 'rss', 'exclude_title_terms': '["meme"]'},
            {'id': 'b', 'title': 'B', 'type': 'rss'},
            {'id': 'c', 'title': 'C', 'type': 'rss'},
        ]
        self.rows = [
            {'title': 'Story', 'url': 'https://fixture.invalid/shared', 'body': 'OWN_0',
             'author': 'u/person', 'categories': '["news"]', 'published': '2026-10-11'},
            {'title': 'Meme', 'url': 'https://fixture.invalid/2', 'body': 'OWN_1'},
            {'title': 'Hidden', 'url': 'https://fixture.invalid/3', 'body': 'OWN_2'},
        ]
        dashboard.cache_items(self.connection, 'a', self.rows, 30)
        dashboard.cache_items(self.connection, 'b', [self.rows[0]], 30)
        dashboard.cache_items(self.connection, 'c', [
            {'title': f'Other {i}', 'url': f'https://fixture.invalid/c/{i}', 'body': f'UNRELATED_{i}'}
            for i in range(30)], 30)
        with self.connection:
            self.connection.execute('UPDATE items SET read=1 WHERE source_id=?', ('a',))
            self.connection.execute('UPDATE items SET saved=1 WHERE source_id=? AND position=1', ('a',))
            self.connection.execute('UPDATE items SET hidden=1 WHERE source_id=? AND position=2', ('a',))
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.store.counts()

    def edited(self):
        return [{**row, 'body': f'NEW_OWN_{i}'} for i,row in enumerate(self.rows)]

    def assert_parity(self):
        self.assertEqual(self.store.counts(), self.store._count_values())

    def test_body_only_refresh_reuses_badges_including_hidden_saved_filters_and_duplicates(self):
        for include in (False, True):
            with self.subTest(include=include):
                self.store.set_include_filtered(include)
                cached = self.store.counts()
                previous = self.store.rows(source_id='a')[0]
                previous_generation = self.store.content_generation
                prepared = dashboard.prepare_cache_items('a', self.edited())
                with mock.patch.object(self.store, '_count_values', side_effect=AssertionError('unnecessary recount')):
                    snapshot = self.store.source_snapshot('a', prepared)
                    reference = weakref.ref(snapshot)
                    dashboard.cache_items(self.connection, 'a', prepared, 30)
                    self.store.source_changed(snapshot)
                    self.assertIs(self.store.counts(), cached)
                self.assertGreater(self.store.content_generation, previous_generation)
                current = self.store.rows(source_id='a')[0]
                self.assertEqual(dashboard.item_body(current), 'NEW_OWN_0')
                self.assertEqual(dashboard.selected_item_index(self.store.rows(source_id='a'), previous), 0)
                self.assertNotIn('NEW_OWN', repr(snapshot))
                del snapshot
                self.assertIsNone(reference(), 'snapshot retained after use')
                self.assert_parity()

    def test_membership_guard_never_reads_original_json_or_summary(self):
        prepared = dashboard.prepare_cache_items('a', self.edited())
        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and table == 'items' and column in {'data', 'summary'}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            snapshot = self.store.source_snapshot('a', prepared)
        finally:
            self.connection.set_authorizer(None)
        dashboard.cache_items(self.connection, 'a', prepared, 30)
        self.connection.set_authorizer(authorize)
        try:
            with mock.patch.object(self.store, '_count_values', side_effect=AssertionError('recount')):
                self.store.source_changed(snapshot)
                self.store.counts()
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        self.assertEqual(self.store.cache_stats()['decoded_rows'], 0)
        self.assert_parity()

    def test_each_count_projection_change_keeps_the_recount_path(self):
        changes = (
            {'url': 'https://fixture.invalid/different'}, {'published': '2026-10-01'},
            {'image': 'https://fixture.invalid/image.png'}, {'title': 'Meme changed'},
            {'author': 'u/changed'}, {'categories': '["changed"]'},
        )
        for change in changes:
            with self.subTest(change=change):
                rows = self.edited()
                rows[0].update(change)
                # Keep identities fixed so URL changes exercise canonical
                # membership, rather than just adding a different item.
                prepared = dashboard.prepare_cache_items('a', rows,
                    {i:dashboard.item_id('a', row) for i,row in enumerate(self.rows)})
                with mock.patch.object(self.store, '_count_values', wraps=self.store._count_values) as recount:
                    snapshot = self.store.source_snapshot('a', prepared)
                    dashboard.cache_items(self.connection, 'a', prepared, 0)
                    self.store.source_changed(snapshot)
                    self.store.counts()
                    self.assertGreater(recount.call_count, 0)
                self.assert_parity()
                dashboard.cache_items(self.connection, 'a', self.rows, 0)
                self.store.invalidate()
                self.store.counts()

    def test_added_removed_and_empty_snapshots_recount_correctly(self):
        for rows in (self.edited()+[{'title':'Added','url':'https://fixture.invalid/new','body':'NEW'}],
                     self.edited()[:1], []):
            with self.subTest(size=len(rows)):
                prepared = dashboard.prepare_cache_items('a', rows)
                with mock.patch.object(self.store, '_count_values', wraps=self.store._count_values) as recount:
                    snapshot = self.store.source_snapshot('a', prepared)
                    dashboard.cache_items(self.connection, 'a', prepared, 0)
                    self.store.source_changed(snapshot)
                    self.store.counts()
                    self.assertGreater(recount.call_count, 0)
                self.assert_parity()
                dashboard.cache_items(self.connection, 'a', self.rows, 0)
                self.store.invalidate()
                self.store.counts()

    def test_post_commit_read_save_hide_changes_prevent_badge_reuse(self):
        for flag in ('read', 'saved', 'hidden'):
            with self.subTest(flag=flag):
                prepared = dashboard.prepare_cache_items('a', self.edited())
                snapshot = self.store.source_snapshot('a', prepared)
                dashboard.cache_items(self.connection, 'a', prepared, 30)
                with self.connection:
                    self.connection.execute(f'UPDATE items SET {flag}=1-{flag} WHERE source_id=?', ('a',))
                self.store.source_changed(snapshot)
                self.assertIsNone(self.store._counts)
                self.assert_parity()

    def test_changed_release_note_reopens_read_entry_even_when_projection_matches(self):
        rows = [{**row, '_kind':'release-note', '_note_digest':hashlib.sha256(row['body'].encode()).hexdigest()}
                for row in self.rows]
        dashboard.cache_items(self.connection, 'a', rows, 30)
        with self.connection:
            self.connection.execute('UPDATE items SET read=1 WHERE source_id=?', ('a',))
        self.store.invalidate()
        self.store.counts()
        rows[0].update(body='MAJOR_NEW_RELEASE', _note_digest=hashlib.sha256(b'new').hexdigest())
        prepared = dashboard.prepare_cache_items('a', rows)
        snapshot = self.store.source_snapshot('a', prepared)
        self.assertIsInstance(snapshot, queue_store.FlagSnapshot)
        dashboard.cache_items(self.connection, 'a', prepared, 30)
        self.store.source_changed(snapshot)
        self.assertEqual(self.connection.execute('SELECT read FROM items WHERE source_id=? AND item_id=?',
                         ('a',prepared.rows[0].identity)).fetchone()[0], 0)
        self.assert_parity()

    def test_reordered_snapshot_invalidates_reader_order_but_keeps_badges(self):
        previous = self.store.rows(source_id='a')[0]
        cached = self.store.counts()
        rows = list(reversed(self.edited()))
        prepared = dashboard.prepare_cache_items('a', rows)
        with mock.patch.object(self.store, '_count_values', side_effect=AssertionError('recount')):
            snapshot = self.store.source_snapshot('a', prepared)
            dashboard.cache_items(self.connection, 'a', prepared, 30)
            self.store.source_changed(snapshot)
            self.assertIs(self.store.counts(), cached)
        index = dashboard.selected_item_index(self.store.rows(source_id='a'), previous)
        self.assertEqual(dashboard.item_body(self.store.rows(source_id='a')[index]), 'NEW_OWN_0')
        self.assert_parity()

    def test_duplicate_input_identities_use_last_write_without_retaining_stale_bodies(self):
        rows = self.edited()+[{**self.rows[0], 'body':'FINAL_DUPLICATE_BODY'}]
        prepared = dashboard.prepare_cache_items('a', rows)
        with mock.patch.object(self.store, '_count_values', side_effect=AssertionError('recount')):
            snapshot = self.store.source_snapshot('a', prepared)
            dashboard.cache_items(self.connection, 'a', prepared, 30)
            self.store.source_changed(snapshot)
            self.store.counts()
        current = self.store.rows(source_id='a')
        index = dashboard.selected_item_index(current, {'_source_id':'a','_item_id':prepared.rows[-1].identity})
        self.assertEqual(dashboard.item_body(current[index]), 'FINAL_DUPLICATE_BODY')
        self.assert_parity()

    def test_intermediate_duplicate_note_edit_cannot_hide_the_read_flag_change(self):
        rows = [{**row, '_kind':'release-note', '_note_digest':hashlib.sha256(row['body'].encode()).hexdigest()}
                for row in self.rows]
        dashboard.cache_items(self.connection, 'a', rows, 30)
        with self.connection:
            self.connection.execute('UPDATE items SET read=1 WHERE source_id=?', ('a',))
        self.store.invalidate()
        self.store.counts()
        edited = {**rows[0], 'body':'INTERMEDIATE_EDIT', '_note_digest':hashlib.sha256(b'edit').hexdigest()}
        prepared = dashboard.prepare_cache_items('a', [edited]+rows)
        snapshot = self.store.source_snapshot('a', prepared)
        self.assertIsInstance(snapshot, queue_store.FlagSnapshot)
        dashboard.cache_items(self.connection, 'a', prepared, 30)
        self.store.source_changed(snapshot)
        self.assertEqual(self.connection.execute('SELECT read FROM items WHERE source_id=? AND item_id=?',
                         ('a',prepared.rows[-3].identity)).fetchone()[0], 0)
        self.assert_parity()

    def test_publisher_note_updates_keep_targeted_recounts_not_a_full_archive_count(self):
        rows = [{**row, '_kind':'release-note', '_note_digest':hashlib.sha256(row['body'].encode()).hexdigest()}
                for row in self.rows]
        dashboard.cache_items(self.connection,'a',rows,30)
        self.store.invalidate()
        self.store.counts()
        rows[0].update(body='NEW_NOTE',_note_digest=hashlib.sha256(b'new').hexdigest())
        prepared = dashboard.prepare_cache_items('a',rows)
        with mock.patch.object(self.store,'_count_values',wraps=self.store._count_values) as recount:
            snapshot = self.store.source_snapshot('a',prepared)
            dashboard.cache_items(self.connection,'a',prepared,30)
            self.store.source_changed(snapshot)
            self.store.counts()
        self.assertEqual(recount.call_count,2)
        self.assertTrue(all(call.args[0] for call in recount.call_args_list), 'full archive count replaced scoped note counts')
        self.assert_parity()

    def test_stale_generation_or_today_boundary_cannot_reuse_old_counts(self):
        prepared = dashboard.prepare_cache_items('a', self.edited())
        for stale in ('generation', 'clock_generation'):
            with self.subTest(stale=stale):
                self.store.counts()
                snapshot = self.store.source_snapshot('a', prepared)
                dashboard.cache_items(self.connection, 'a', prepared, 30)
                setattr(self.store, stale, getattr(self.store, stale)+1)
                self.store.source_changed(snapshot)
                self.assertIsNone(self.store._counts)
                self.assert_parity()

    def test_failed_post_commit_guard_invalidates_counts_without_losing_new_body(self):
        prepared = dashboard.prepare_cache_items('a', self.edited())
        snapshot = self.store.source_snapshot('a', prepared)
        dashboard.cache_items(self.connection, 'a', prepared, 30)
        self.connection.set_progress_handler(lambda: 1, 1)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                self.store.source_changed(snapshot)
        finally:
            self.connection.set_progress_handler(None, 0)
        self.assertIsNone(self.store._counts)
        self.assert_parity()
        self.assertEqual(dashboard.item_body(self.store.rows(source_id='a')[0]), 'NEW_OWN_0')


if __name__ == '__main__':
    unittest.main()
