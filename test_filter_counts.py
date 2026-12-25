"""Filter-mode badge reuse must keep full-count semantics and fresh Today."""
from datetime import datetime, timezone
import json
import unittest
from unittest import mock

import dashboard
import queue_store
from item_store import BodyStore
import test_refresh_counts as controller_fixtures

NOW = 1791676800


def post(title, *, offset=80000, url='', author='', image=''):
    return {'title':title,'body':title+'_OWN_END','url':url,'author':author,'image':image,
            'published':datetime.fromtimestamp(NOW-86400+offset,timezone.utc).isoformat()}


class FilterCountReuseTests(unittest.TestCase):
    def setUp(self):
        self.connection=dashboard.open_cache(':memory:')
        self.bodies=BodyStore(self.connection)
        self.addCleanup(self.connection.close)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources=[{'id':'a','title':'A','type':'rss','group':'News','exclude_title_terms':'["meme"]'},
                      {'id':'b','title':'B','type':'rss','group':'News','exclude_authors':'["u/noise"]'},
                      {'id':'mail','title':'Mail','type':'gmail'}, {'id':'local','title':'Local','type':'local'},
                      {'id':'__today__','title':'Today','type':'combined','view':'today'},
                      {'id':'__unread__','title':'Unread','type':'combined','view':'unread'}]
        self.seed('a',[post('Plain',url='https://fixture.invalid/shared'),post('Meme'),post('Boundary meme',offset=1),
                       post('Saved meme',image='https://fixture.invalid/image.png')])
        self.seed('b',[post('Shared',url='https://fixture.invalid/shared'),post('Noise',author='/u/noise'),post('Other')])
        self.seed('mail',[post('Inbox')])
        self.seed('local',[post('Local')])
        with self.connection:
            self.connection.execute("UPDATE items SET saved=1 WHERE json_extract(data,'$.title')='Saved meme'")
        with mock.patch.object(queue_store.time,'time',lambda:NOW):
            self.store=dashboard.make_queue_store(self.connection,self.sources,self.bodies)
        self.addCleanup(self.store.close)

    def seed(self,identity,items):
        with mock.patch.object(dashboard.time,'time',lambda:NOW):
            dashboard.cache_items(self.connection,identity,items,retain_days=30)

    def warm(self):
        expected={}
        for mode in (False,True,False):
            self.store.set_include_filtered(mode)
            expected[mode]=self.store.counts()
        return expected

    def assert_full_parity(self):
        self.assertEqual(self.store.counts(),self.store._count_values())

    def test_returning_to_a_warm_mode_does_not_recount_any_badge(self):
        expected=self.warm()
        with mock.patch.object(self.store,'_count_values',side_effect=AssertionError('full recount')), \
             mock.patch.object(self.store,'_today_count_values',side_effect=AssertionError('same-clock Today recount')):
            for mode in (True,False)*20:
                self.store.set_include_filtered(mode)
                self.assertEqual(self.store.counts(),expected[mode])
                self.assertEqual(self.sources[0]['_queue_unread'],str(expected[mode][0]['a'][2]))
                for source in self.sources[-2:]:
                    self.assertEqual(source['_queue_unread'],str(expected[mode][1][source['view']][1]))
                self.assertLessEqual(len(self.store._filter_counts),1)
        self.assertEqual(self.bodies.cache_stats()['misses'],0)

    def test_normal_and_filtered_rows_keep_their_own_membership_and_bodies(self):
        self.warm()
        for mode in (True,False,True):
            self.store.set_include_filtered(mode)
            rows=self.store.rows(source_id='a')
            titles={row['title'] for row in rows}
            self.assertEqual(titles,{'Plain','Meme','Boundary meme','Saved meme'} if mode else {'Plain','Saved meme'})
            for row in rows:
                self.assertEqual(dashboard.item_body(row),row['title']+'_OWN_END')
            self.assert_full_parity()

    def test_flag_changes_update_the_other_modes_counts_without_full_recounts(self):
        for flag in ('read','saved','hidden'):
            with self.subTest(flag=flag):
                self.warm()
                row=self.store.rows(source_id='a')[0]
                snapshot=self.store.flag_snapshot(row)
                dashboard.set_item_flag(self.connection,'a',row,flag,True)
                self.store.flags_changed(snapshot,flag=flag)
                with mock.patch.object(self.store,'_count_values',wraps=self.store._count_values) as count:
                    self.store.set_include_filtered(True)
                    self.store.counts()
                    self.assertEqual(count.call_count,0)
                self.assert_full_parity()
                self.store.set_include_filtered(False)

    def test_direct_writes_and_source_updates_do_not_restore_stale_badges(self):
        self.warm()
        with self.connection:
            self.connection.execute("UPDATE items SET hidden=1 WHERE source_id='b'")
        self.store.set_include_filtered(True)
        self.assert_full_parity()
        self.warm()
        prepared=dashboard.prepare_cache_items('a',[post('Fresh'),post('Fresh meme')])
        snapshot=self.store.source_snapshot('a',prepared)
        self.seed('a',prepared)
        self.store.source_changed(snapshot)
        for mode in (True,False):
            self.store.set_include_filtered(mode)
            self.assert_full_parity()

    def test_filtered_only_date_boundary_is_not_lost_in_hidden_mode(self):
        expected=self.warm()
        self.store.tick(NOW+2)
        self.assertEqual(self.store.counts(),expected[False])
        self.store.set_include_filtered(True)
        self.assert_full_parity()
        self.assertEqual(self.store.counts()[1]['today'][0],expected[True][1]['today'][0]-1)
        self.store.tick(NOW-2)
        self.store.set_include_filtered(False)
        self.assert_full_parity()
        self.store.set_include_filtered(True)
        self.assert_full_parity()
        self.assertEqual(self.store.counts()[1]['today'],expected[True][1]['today'])

    def test_failed_today_recheck_remains_dirty_and_can_retry(self):
        self.warm()
        self.store.tick(NOW+2)
        self.store.set_include_filtered(True)
        with mock.patch.object(self.store,'_today_count_values',side_effect=RuntimeError('controlled count failure')):
            with self.assertRaisesRegex(RuntimeError,'controlled count failure'):
                self.store.counts()
        self.assertTrue(self.store._today_counts_dirty)
        self.assert_full_parity()

    def test_rule_change_invalidates_cached_modes(self):
        self.warm()
        self.sources[0]['exclude_title_terms']='["plain"]'
        self.store.settings=queue_store.policies(self.sources,dashboard.filter_values)
        self.store.invalidate()
        for mode in (True,False):
            self.store.set_include_filtered(mode)
            self.assert_full_parity()

    def test_author_delta_invalidates_cached_modes(self):
        self.warm()
        snapshot=self.store.author_snapshot('b','noise')
        self.assertIsNotNone(snapshot.delta)
        self.sources[1]['exclude_authors']='[]'
        self.store.authors_changed(snapshot,queue_store.policies(self.sources,dashboard.filter_values))
        self.assert_full_parity()
        self.store.set_include_filtered(True)
        self.assert_full_parity()
        self.store.set_include_filtered(False)
        self.assert_full_parity()

    def test_health_acknowledgement_keeps_item_counts_warm(self):
        expected=self.warm()
        before=self.connection.total_changes
        with self.connection:
            self.connection.execute("UPDATE source_state SET checked_at=? WHERE source_id='a'",(NOW+1,))
        self.assertEqual(self.connection.total_changes,before+1)
        self.store.acknowledge_health()
        with mock.patch.object(self.store,'_count_values',side_effect=AssertionError('health recount')):
            for mode in (True,False):
                self.store.set_include_filtered(mode)
                self.assertEqual(self.store.counts(),expected[mode])

    def body_refresh(self):
        rows=[json.loads(value[0]) for value in self.connection.execute(
            'SELECT data FROM items WHERE source_id=? ORDER BY position',('a',))]
        for row in rows:
            row['body']=row['title']+'_NEW_OWN_END'
        prepared=dashboard.prepare_cache_items('a',rows)
        snapshot=self.store.source_snapshot('a',prepared)
        self.seed('a',prepared)
        self.store.source_changed(snapshot)

    def test_verified_body_update_keeps_both_warm_modes_without_full_recounts(self):
        expected=self.warm()
        with mock.patch.object(self.store,'_count_values',side_effect=AssertionError('body-only full recount')):
            self.body_refresh()
            for mode in (True,False)*5:
                self.store.set_include_filtered(mode)
                self.assertEqual(self.store.counts(),expected[mode])
                self.assertLessEqual(len(self.store._filter_counts),1)
        for row in self.store.rows(source_id='a'):
            self.assertEqual(dashboard.item_body(row),row['title']+'_NEW_OWN_END')

    def test_body_update_preserves_alternate_cutoff_and_rechecks_only_today(self):
        expected=self.warm()
        self.store.tick(NOW+2)
        self.body_refresh()
        with mock.patch.object(self.store,'_count_values',side_effect=AssertionError('unnecessary full recount')), \
             mock.patch.object(self.store,'_today_count_values',wraps=self.store._today_count_values) as today:
            self.store.set_include_filtered(True)
            actual=self.store.counts()
            self.assertEqual(today.call_count,1)
        self.assertEqual(actual[1]['today'][0],expected[True][1]['today'][0]-1)
        self.assert_full_parity()

    def test_post_commit_flag_change_discards_both_cached_modes(self):
        self.warm()
        rows=[json.loads(value[0]) for value in self.connection.execute(
            'SELECT data FROM items WHERE source_id=? ORDER BY position',('a',))]
        prepared=dashboard.prepare_cache_items('a',[{**row,'body':'FRESH_BODY'} for row in rows])
        snapshot=self.store.source_snapshot('a',prepared)
        self.seed('a',prepared)
        with self.connection:
            self.connection.execute('UPDATE items SET hidden=1 WHERE source_id=?',('a',))
        self.store.source_changed(snapshot)
        self.assertFalse(self.store._filter_counts)
        for mode in (True,False):
            self.store.set_include_filtered(mode)
            self.assert_full_parity()

    def test_failed_post_import_guard_does_not_restore_alternate_counts(self):
        self.warm()
        rows=[json.loads(value[0]) for value in self.connection.execute(
            'SELECT data FROM items WHERE source_id=? ORDER BY position',('a',))]
        prepared=dashboard.prepare_cache_items('a',rows)
        snapshot=self.store.source_snapshot('a',prepared)
        self.seed('a',prepared)
        with mock.patch.object(self.store,'_source_membership_signature',side_effect=RuntimeError('controlled guard fault')):
            with self.assertRaisesRegex(RuntimeError,'controlled guard fault'):
                self.store.source_changed(snapshot)
        self.assertFalse(self.store._filter_counts)
        self.store.set_include_filtered(True)
        self.assert_full_parity()

    def test_actual_controller_toggles_during_body_updates_without_recounts(self):
        for width in (96,180):
            with self.subTest(width=width):
                test=controller_fixtures.RefreshCountInputTests()
                self.assertEqual(test.exercise(width=width,same_membership=True,warm_toggle_modes=True),['',''])

    def test_close_releases_mode_count_cache(self):
        self.warm()
        self.store.close()
        self.assertFalse(self.store._filter_counts)


if __name__=='__main__':
    unittest.main()
