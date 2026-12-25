"""Keep both warmed badge modes correct after complete story flag deltas."""
import sqlite3
import unittest
from unittest import mock

import dashboard
import queue_store
import test_filter_counts as fixtures


class FlagFilterCountTests(unittest.TestCase):
    setUp = fixtures.FilterCountReuseTests.setUp
    seed = fixtures.FilterCountReuseTests.seed
    warm = fixtures.FilterCountReuseTests.warm
    assert_full_parity = fixtures.FilterCountReuseTests.assert_full_parity

    def test_read_save_and_hide_keep_both_warm_modes_without_full_recounts(self):
        original = self.store._count_values
        def scoped(restriction='', arguments=(), **options):
            self.assertTrue(restriction, 'a warm-mode flag change must not rescan the archive')
            return original(restriction, arguments, **options)
        for active in (False, True):
            for title in ('Plain', 'Meme', 'Saved meme'):
                for flag in ('read', 'saved', 'hidden'):
                    self.warm()
                    self.store.set_include_filtered(active)
                    item = next(row for row in self.store.rows(source_id='a', raw=True) if row['title'] == title)
                    for value in (True, False):
                        with self.subTest(active=active, title=title, flag=flag, value=value), \
                             mock.patch.object(self.store, '_count_values', scoped):
                            snapshot = self.store.flag_snapshot(item)
                            dashboard.set_item_flag(self.connection, 'a', item, flag, value)
                            self.store.flags_changed(snapshot, flag=flag)
                            for mode in (not active, active):
                                self.store.set_include_filtered(mode)
                                self.assertEqual(self.store.counts(), original())
                                for source in self.sources[-2:]:
                                    self.assertEqual(source['_queue_unread'], str(self.store.counts()[1][source['view']][1]))
                            self.assertLessEqual(len(self.store._filter_counts), 1)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_single_warm_mode_keeps_the_existing_two_scoped_count_cost(self):
        self.store.counts()
        item = self.store.rows(source_id='a')[0]
        with mock.patch.object(self.store, '_count_values', wraps=self.store._count_values) as count:
            snapshot = self.store.flag_snapshot(item)
            dashboard.set_item_flag(self.connection, 'a', item, 'read', True)
            self.store.flags_changed(snapshot, flag='read')
            self.assertEqual(count.call_count, 2)
            self.assertTrue(all(call.args[0] for call in count.call_args_list))
        self.assertFalse(self.store._filter_counts)
        self.assert_full_parity()

    def test_stale_alternate_cutoff_recounts_only_today_after_flag_change(self):
        self.warm()
        self.store.tick(fixtures.NOW + 2)  # Only a filtered item crosses Today.
        item = self.store.rows(source_id='a')[0]
        snapshot = self.store.flag_snapshot(item)
        dashboard.set_item_flag(self.connection, 'a', item, 'read', True)
        self.store.flags_changed(snapshot, flag='read')
        with mock.patch.object(self.store, '_count_values', side_effect=AssertionError('full recount')), \
             mock.patch.object(self.store, '_today_count_values', wraps=self.store._today_count_values) as today:
            self.store.set_include_filtered(True)
            self.store.counts()
            self.assertEqual(today.call_count, 1)
        self.assert_full_parity()
        self.store.tick(fixtures.NOW - 2)
        self.assert_full_parity()
        self.store.set_include_filtered(False)
        self.assert_full_parity()

    def test_failed_alternate_after_count_leaves_no_stale_badges_or_changed_mode(self):
        self.warm()
        item = self.store.rows(source_id='a')[0]
        snapshot = self.store.flag_snapshot(item)
        dashboard.set_item_flag(self.connection, 'a', item, 'read', True)
        original = self.store._count_values
        def fail_alternate(restriction='', arguments=(), **options):
            if options.get('include_filtered') is True:
                raise sqlite3.OperationalError('owned alternate-count failure')
            return original(restriction, arguments, **options)
        with mock.patch.object(self.store, '_count_values', fail_alternate):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'alternate-count failure'):
                self.store.flags_changed(snapshot, flag='read')
        self.assertIsNone(self.store._counts)
        self.assertFalse(self.store._filter_counts)
        self.assertFalse(self.store.include_filtered)
        self.assert_full_parity()
        self.store.set_include_filtered(True)
        self.assert_full_parity()

    def test_stale_generation_discards_both_modes_instead_of_applying_old_deltas(self):
        self.warm()
        item = self.store.rows(source_id='a')[0]
        snapshot = self.store.flag_snapshot(item)
        self.store.set_include_filtered(True)
        dashboard.set_item_flag(self.connection, 'a', item, 'read', True)
        self.store.flags_changed(snapshot, flag='read')
        self.assertIsNone(self.store._counts)
        self.assertFalse(self.store._filter_counts)
        for mode in (True, False):
            self.store.set_include_filtered(mode)
            self.assert_full_parity()

    def test_flag_then_toggle_native_work_does_not_grow_with_unrelated_history(self):
        work = []
        for size in (100, 2100):
            self.seed('a', [fixtures.post('Extra ' + str(index), url=f'https://fixture.invalid/extra/{index}')
                            for index in range(size)])
            self.warm()
            item = next(row for row in self.store.rows(source_id='a', raw=True) if row['title'] == 'Plain')
            steps = [0]
            def progress():
                steps[0] += 1
                return 0
            self.connection.set_progress_handler(progress, 100)
            try:
                snapshot = self.store.flag_snapshot(item)
                dashboard.set_item_flag(self.connection, 'a', item, 'read', True)
                self.store.flags_changed(snapshot)
                for mode in (True, False):
                    self.store.set_include_filtered(mode)
                    self.store.counts()
            finally:
                self.connection.set_progress_handler(None, 0)
            work.append(steps[0])
            self.assert_full_parity()
            dashboard.set_item_flag(self.connection, 'a', item, 'read', False)
            self.store.invalidate(content=False)
        self.assertLessEqual(work[1], work[0] * 1.5 + 40, work)

    def test_both_modes_flag_updates_do_not_read_original_article_json(self):
        self.warm()
        item = self.store.rows(source_id='a')[0]
        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and table == 'items' and column == 'data':
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            for flag in ('read', 'saved', 'hidden'):
                snapshot = self.store.flag_snapshot(item)
                dashboard.set_item_flag(self.connection, 'a', item, flag, True)
                self.store.flags_changed(snapshot, flag=flag)
                for mode in (True, False):
                    self.store.set_include_filtered(mode)
                    self.assert_full_parity()
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_failed_alternate_before_count_cannot_change_flags_or_visibility_mode(self):
        expected = self.warm()
        item = self.store.rows(source_id='a')[0]
        before = self.connection.total_changes
        original = self.store._count_values
        def fail_alternate(restriction='', arguments=(), **options):
            if options.get('include_filtered') is True:
                raise sqlite3.OperationalError('owned before-count failure')
            return original(restriction, arguments, **options)
        with mock.patch.object(self.store, '_count_values', fail_alternate):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'before-count failure'):
                self.store.flag_snapshot(item)
        self.assertEqual(self.connection.total_changes, before)
        self.assertFalse(self.store.include_filtered)
        for mode in (True, False):
            self.store.set_include_filtered(mode)
            self.assertEqual(self.store.counts(), expected[mode])

    def test_clock_generation_change_rejects_both_before_count_snapshots(self):
        self.warm()
        item = self.store.rows(source_id='a')[0]
        snapshot = self.store.flag_snapshot(item)
        self.store.tick(fixtures.NOW + 80001)
        self.assertNotEqual(snapshot.clock_generation, self.store.clock_generation)
        dashboard.set_item_flag(self.connection, 'a', item, 'read', True)
        self.store.flags_changed(snapshot, flag='read')
        self.assertIsNone(self.store._counts)
        self.assertFalse(self.store._filter_counts)
        for mode in (True, False):
            self.store.set_include_filtered(mode)
            self.assert_full_parity()

    def test_cross_feed_finance_flags_keep_python_membership_and_own_bodies(self):
        self.sources[0]['group'] = 'AI labs & APIs'
        self.sources[1]['group'] = 'Business & finance'
        self.seed('a', [fixtures.post('Lab raises €3B', url='https://fixture.invalid/deal')])
        self.seed('b', [fixtures.post('Investor announcement', url='https://fixture.invalid/deal')])
        self.store.settings = queue_store.policies(self.sources, dashboard.filter_values)
        self.store.invalidate()
        self.warm()
        item = next(row for row in self.store.rows(view='finance-updates') if row['title'] == 'Lab raises €3B')
        self.assertEqual(item['_finance_match'], 'funding')
        self.assertEqual({row['_source_id'] for row in item['_group_items']}, {'a', 'b'})
        for flag, value in (('saved', True), ('read', True), ('read', False), ('hidden', True), ('hidden', False)):
            snapshot = self.store.flag_snapshot(item)
            dashboard.set_item_flag(self.connection, 'virtual', item, flag, value)
            self.store.flags_changed(snapshot, flag=flag)
            for mode in (True, False):
                self.store.set_include_filtered(mode)
                physical = [{**source, '_items': dashboard.cached_items(self.connection, source['id'])}
                            for source in self.sources if source.get('type') != 'combined']
                for source in physical:
                    dashboard.apply_source_filters(source)
                expected = dashboard.view_items('finance-updates', physical, now=fixtures.NOW, include_filtered=mode)
                actual = self.store.rows(view='finance-updates')
                self.assertEqual([row['_item_id'] for row in actual], [row['_item_id'] for row in expected])
                self.assertEqual(self.store.counts()[1]['finance-updates'], (len(expected), len(expected)))
                self.assert_full_parity()
        for row in self.store.rows(source_id='a', raw=True):
            self.assertEqual(dashboard.item_body(row), row['title'] + '_OWN_END')


if __name__ == '__main__':
    unittest.main()
