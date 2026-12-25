"""Refresh during a cold filter switch must not discard a proven warm mode."""
import hashlib
import sqlite3
import unittest
from unittest import mock

import dashboard
import queue_store
import test_refresh_membership as fixtures


NOW = 1791676800


class ColdFilterRefreshTests(unittest.TestCase):
    edited = fixtures.RefreshMembershipTests.edited

    def setUp(self):
        fixtures.RefreshMembershipTests.setUp(self)
        self.sources[0]['group'] = 'AI labs & APIs'
        self.sources[1]['group'] = 'Business & finance'
        with self.connection:
            self.connection.execute('UPDATE items SET saved=0,read=0 WHERE source_id=? AND item_id=?',
                ('a',dashboard.item_id('a',self.rows[1]))).close()
        self.store.settings = queue_store.policies(self.sources, dashboard.filter_values)
        self.store.invalidate()
        self.store.tick(NOW)
        self.store.counts()

    def switch_cold(self, warm=False):
        self.store.invalidate()
        self.store.set_include_filtered(warm)
        previous = self.store.counts()
        self.store.set_include_filtered(not warm)
        self.assertIsNone(self.store._counts)
        self.assertIs(self.store._filter_counts[warm][0],previous)
        return previous

    def assert_both_modes(self):
        for mode in (False,True):
            self.store.set_include_filtered(mode)
            self.assertEqual(self.store.counts(),self.store._count_values())
        self.assertLessEqual(len(self.store._filter_counts),1)

    def test_body_only_refresh_keeps_old_mode_without_warming_the_new_one(self):
        for warm in (False,True):
            with self.subTest(warm=warm):
                expected = {mode:self.store._count_values(include_filtered=mode) for mode in (False,True)}
                self.assertNotEqual(expected[False],expected[True])
                previous = self.switch_cold(warm)
                prepared = dashboard.prepare_cache_items('a',self.edited())
                with mock.patch.object(self.store,'_count_values',side_effect=AssertionError('unnecessary recount')):
                    snapshot = self.store.source_snapshot('a',prepared)
                    self.assertIsInstance(snapshot,queue_store.SourceMembershipSnapshot)
                    dashboard.cache_items(self.connection,'a',prepared,30)
                    self.store.source_changed(snapshot)
                    self.assertIsNone(self.store._counts)
                    self.assertIs(self.store._filter_counts[warm][0],previous)
                with mock.patch.object(self.store,'_count_values',wraps=self.store._count_values) as recount:
                    self.assertEqual(self.store.counts(),expected[not warm])
                    self.store.set_include_filtered(warm)
                    self.assertIs(self.store.counts(),previous)
                    self.assertEqual(recount.call_count,1,'only the previously cold mode needs a full count')
                selected = next(row for row in self.store.rows(source_id='a',raw=True) if row['title']=='Story')
                self.assertEqual(dashboard.item_body(selected),'NEW_OWN_0')
                self.assert_both_modes()

    def test_count_affecting_metadata_added_removed_and_empty_snapshots_discard_old_mode(self):
        variants = [({**self.rows[0],**change},*self.rows[1:]) for change in (
            {'title':'Meme changed'},{'published':'2026-09-01'},{'author':'new author'},
            {'categories':'["changed"]'},{'image':'https://fixture.invalid/new.png'})]
        variants += [(*self.rows,{'title':'Added','url':'https://fixture.invalid/added','body':'OWN_ADDED'}),
                     self.rows[:1],()]
        for incoming in variants:
            with self.subTest(size=len(incoming),title=incoming[0]['title'] if incoming else ''):
                self.switch_cold()
                prepared = dashboard.prepare_cache_items('a',incoming)
                snapshot = self.store.source_snapshot('a',prepared)
                dashboard.cache_items(self.connection,'a',prepared,0)
                self.store.source_changed(snapshot)
                self.assertIsNone(self.store._counts)
                self.assertFalse(self.store._filter_counts)
                self.assert_both_modes()
                dashboard.cache_items(self.connection,'a',self.rows,0)
                self.store.invalidate()

    def test_changed_release_note_cannot_reuse_badges_or_hide_reopening(self):
        incoming = [{**row,'_kind':'release-note','_note_digest':hashlib.sha256(row['body'].encode()).hexdigest()}
                    for row in self.rows]
        dashboard.cache_items(self.connection,'a',incoming,30)
        with self.connection:
            self.connection.execute('UPDATE items SET read=1 WHERE source_id=?',('a',)).close()
        self.store.invalidate()
        self.switch_cold()
        incoming[0].update(body='NEW_RELEASE_OWN_END',_note_digest=hashlib.sha256(b'new release').hexdigest())
        prepared = dashboard.prepare_cache_items('a',incoming)
        snapshot = self.store.source_snapshot('a',prepared)
        dashboard.cache_items(self.connection,'a',prepared,30)
        self.store.source_changed(snapshot)
        self.assertFalse(self.store._filter_counts)
        self.assertEqual(self.connection.execute('SELECT read FROM items WHERE source_id=? AND item_id=?',
            ('a',prepared.rows[0].identity)).fetchone()[0],0)
        self.assert_both_modes()

    def test_cached_cutoff_survives_refresh_but_today_rechecks_before_publish(self):
        previous = self.switch_cold()
        cutoff = self.store._filter_counts[False][1]
        self.store.tick(NOW+2*86400)
        self.assertNotEqual(cutoff,self.store.cutoff)
        prepared = dashboard.prepare_cache_items('a',self.edited())
        snapshot = self.store.source_snapshot('a',prepared)
        self.assertIsInstance(snapshot,queue_store.SourceMembershipSnapshot)
        dashboard.cache_items(self.connection,'a',prepared,30)
        self.store.source_changed(snapshot)
        self.assertEqual(self.store._filter_counts[False],(previous,cutoff))
        self.store.counts()
        expected = self.store._count_values(include_filtered=False)
        with mock.patch.object(self.store,'_count_values',side_effect=AssertionError('full recount')), \
             mock.patch.object(self.store,'_today_count_values',wraps=self.store._today_count_values) as today:
            self.store.set_include_filtered(False)
            self.assertEqual(self.store.counts(),expected)
            self.assertEqual(today.call_count,1)
        self.assert_both_modes()

    def test_unrelated_flag_or_clock_changes_reject_the_saved_snapshot(self):
        for invalidation in ('read','saved','hidden','clock'):
            with self.subTest(invalidation=invalidation):
                self.switch_cold()
                prepared = dashboard.prepare_cache_items('a',self.edited())
                snapshot = self.store.source_snapshot('a',prepared)
                self.assertIsInstance(snapshot,queue_store.SourceMembershipSnapshot)
                if invalidation == 'clock':
                    self.store.tick(self.store.cutoff+86400+3*86400)
                dashboard.cache_items(self.connection,'a',prepared,30)
                if invalidation != 'clock':
                    with self.connection:
                        self.connection.execute(f'UPDATE items SET {invalidation}=1-{invalidation} WHERE source_id=?',('a',)).close()
                self.store.source_changed(snapshot)
                self.assertIsNone(self.store._counts)
                self.assertFalse(self.store._filter_counts)
                self.assert_both_modes()

    def test_guard_failure_invalidates_old_mode_without_losing_committed_bodies(self):
        self.switch_cold()
        prepared = dashboard.prepare_cache_items('a',self.edited())
        snapshot = self.store.source_snapshot('a',prepared)
        self.assertIsInstance(snapshot,queue_store.SourceMembershipSnapshot)
        dashboard.cache_items(self.connection,'a',prepared,30)
        with mock.patch.object(self.store,'_source_membership_signature',side_effect=sqlite3.OperationalError('owned guard failure')):
            with self.assertRaisesRegex(sqlite3.OperationalError,'owned guard failure'):
                self.store.source_changed(snapshot)
        self.assertIsNone(self.store._counts)
        self.assertFalse(self.store._filter_counts)
        self.assert_both_modes()
        self.assertEqual(dashboard.item_body(self.store.rows(source_id='a')[0]),'NEW_OWN_0')

    def test_half_cold_guard_never_reads_bodies_summaries_or_warms_a_mode(self):
        self.switch_cold()
        prepared = dashboard.prepare_cache_items('a',self.edited())
        def authorize(action,table,column,*_):
            return (sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items'
                    and column in {'data','summary'} else sqlite3.SQLITE_OK)
        self.connection.set_authorizer(authorize)
        try:
            snapshot = self.store.source_snapshot('a',prepared)
            self.assertIsInstance(snapshot,queue_store.SourceMembershipSnapshot)
        finally:
            self.connection.set_authorizer(None)
        dashboard.cache_items(self.connection,'a',prepared,30)
        self.connection.set_authorizer(authorize)
        try:
            with mock.patch.object(self.store,'_count_values',side_effect=AssertionError('warmed cold mode')):
                self.store.source_changed(snapshot)
        finally:
            self.connection.set_authorizer(None)
        self.assertIsNone(self.store._counts)
        self.assertEqual(self.bodies.cache_stats()['misses'],0)
        self.assert_both_modes()

    def test_reordered_duplicate_snapshot_keeps_badges_not_stale_order_or_bodies(self):
        previous = self.switch_cold()
        generation = self.store.order_generation
        incoming = list(reversed(self.edited()))+[{**self.rows[0],'body':'FINAL_DUPLICATE_OWN_END'}]
        prepared = dashboard.prepare_cache_items('a',incoming)
        with mock.patch.object(self.store,'_count_values',side_effect=AssertionError('recount')):
            snapshot = self.store.source_snapshot('a',prepared)
            self.assertIsInstance(snapshot,queue_store.SourceMembershipSnapshot)
            dashboard.cache_items(self.connection,'a',prepared,30)
            self.store.source_changed(snapshot)
            self.assertIs(self.store._filter_counts[False][0],previous)
        self.assertGreater(self.store.order_generation,generation)
        row = next(row for row in self.store.rows(source_id='a') if row['title']=='Story')
        self.assertEqual(dashboard.item_body(row),'FINAL_DUPLICATE_OWN_END')
        self.assert_both_modes()

    def test_entirely_cold_unprepared_and_dominant_source_keep_the_existing_fallback(self):
        prepared = dashboard.prepare_cache_items('a',self.edited())
        self.store.invalidate()
        with mock.patch.object(self.store,'_count_values',side_effect=AssertionError('cold count warmed')):
            self.assertIsNone(self.store.source_snapshot('a',prepared))
        for incoming in (self.edited(),dashboard.prepare_cache_items('c',[
                {'title':f'Other {index}','url':f'https://fixture.invalid/c/{index}','body':'OTHER_OWN'} for index in range(30)])):
            self.switch_cold()
            with mock.patch.object(self.store,'_count_values',side_effect=AssertionError('cold count warmed')):
                self.assertIsNone(self.store.source_snapshot(incoming.source_id if isinstance(incoming,dashboard.PreparedItems) else 'a',incoming))
        self.assertEqual(self.bodies.cache_stats()['misses'],0)


if __name__ == '__main__':
    unittest.main()
