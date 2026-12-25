"""Native selection work must scale with its date prefix, not older history."""
from contextlib import closing
import math
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore
import test_queue_selection as fixtures


class SelectionRangeTests(unittest.TestCase):
    setUp = fixtures.QueueSelectionTests.setUp
    oracle = fixtures.QueueSelectionTests.oracle
    expected = fixtures.QueueSelectionTests.expected

    def test_newest_selection_vm_work_does_not_scale_with_strictly_older_history(self):
        current = {'title': 'Current bound', 'body': 'OWN_CURRENT_END',
                   'url': 'https://fixture.invalid/current-bound', 'published': '2026-10-11T00:00:01Z'}
        previous = {'_source_id': 'a', '_item_id': dashboard.item_id('a', current),
                    '_story_url': current['url']}

        def seed(count):
            dashboard.cache_items(self.connection, 'a', [current, *[
                {'title': f'Older {index}', 'body': f'OWN_OLDER_{index}_END',
                 'url': f'https://fixture.invalid/older-bound/{index}', 'published': '2026-10-10T23:59:00Z'}
                for index in range(count)]], retain_days=30)

        def work():
            values = {}
            for include in (False, True):
                self.store.set_include_filtered(include)
                for view in ('today', 'unread'):
                    steps = 0
                    def progress():
                        nonlocal steps
                        steps += 1
                        return 0
                    self.connection.set_progress_handler(progress, 100)
                    try:
                        self.assertEqual(self.store.rows(view=view).find_index(previous), 0)
                    finally:
                        self.connection.set_progress_handler(None, 0)
                    values[include, view] = steps
            return values

        seed(100)
        with mock.patch.object(BodyStore, '_load', side_effect=AssertionError('selection loaded a body')), \
             mock.patch.object(self.store, 'decode', side_effect=AssertionError('selection decoded metadata')):
            small = work()
            seed(2100)
            large = work()
        for scope in small:
            with self.subTest(include_filtered=scope[0], view=scope[1]):
                # A generous relative VM-instruction guard, not elapsed time.
                # Index/tree bookkeeping may vary across SQLite runtimes.
                self.assertLessEqual(large[scope], 2 * small[scope] + 10,
                                     'newest selection visited the older archive')

    def test_exact_coalesced_dates_ties_and_filters_match_independent_window_order(self):
        stamps = (None, 0, -1, 1.0000000000000002, 1791676800.000001,
                  math.nextafter(1791676800.000001, math.inf), float('inf'), float('-inf'))
        identities = self.connection.execute('SELECT source_id,item_id,queue_story FROM items').fetchall()
        with self.connection:
            self.connection.executemany('UPDATE items SET queue_time=?,queue_until=? WHERE source_id=? AND item_id=?',
                [(stamps[index % len(stamps)], stamps[index % len(stamps)], source, identity)
                 for index, (source, identity, _) in enumerate(identities)])
        self.sources[0]['group'], self.sources[1]['group'] = 'AI labs & APIs', 'Business & finance'
        self.store.settings = dashboard.queue_store.policies(self.sources, dashboard.filter_values)
        self.store.invalidate()
        previous = [{'_source_id': source, '_item_id': identity, '_story_url': story}
                    for source, identity, story in identities]
        previous += [{'_source_id': row['_source_id'], '_item_id': row['_item_id']} for row in previous]
        for include in (False, True):
            self.store.set_include_filtered(include)
            scopes = [self.store.rows(source_id=source['id'], raw=raw)
                      for source in self.sources for raw in (False, True)]
            scopes += [self.store.rows(view=view) for view in
                       ('today', 'unread', 'saved', 'media', 'mail', 'finance-updates', 'topic:ai labs & apis')]
            for rows in scopes:
                expected = self.oracle(rows)
                with self.subTest(include_filtered=include, source=rows.source_id, view=rows.view, raw=rows.raw), \
                     mock.patch.object(BodyStore, '_load', side_effect=AssertionError('selection loaded a body')), \
                     mock.patch.object(self.store, 'decode', side_effect=AssertionError('selection decoded metadata')):
                    for old in previous:
                        self.assertEqual(rows.find_index(old), self.expected(expected, old, rows.raw))
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)


if __name__ == '__main__':
    unittest.main()
