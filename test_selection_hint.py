"""A stale position is only a hint; current queue membership must verify it."""
import json
import sqlite3
import unittest
from unittest import mock

import dashboard
import queue_store
from item_store import BodyStore, item_body
import test_queue_selection as fixtures
import test_refresh_counts as controller_fixtures


class SelectionHintTests(unittest.TestCase):
    setUp = fixtures.QueueSelectionTests.setUp
    oracle = fixtures.QueueSelectionTests.oracle
    expected = fixtures.QueueSelectionTests.expected

    def scopes(self):
        return ([self.store.rows(source_id=source['id'],raw=raw)
                 for source in self.sources for raw in (False,True)]+
                [self.store.rows(view=view,raw=raw) for view in ('today','unread','saved','media','mail')
                 for raw in (False,True)])

    def test_verified_position_avoids_ordinal_sql_in_all_scopes_and_filter_modes(self):
        for include in (False,True):
            self.store.set_include_filtered(include)
            for rows in self.scopes():
                if not rows:
                    continue
                index = len(rows)//2
                previous = rows[index]
                ordered = self.oracle(rows)
                with (self.subTest(include=include,source=rows.source_id,view=rows.view,raw=rows.raw),
                      mock.patch.object(queue_store.QueryPlan,'ordinal_sql',side_effect=AssertionError('unnecessary ordinal')),
                      mock.patch.object(BodyStore,'_load',side_effect=AssertionError('selection loaded article body'))):
                    self.assertEqual(rows.find_index(previous,hint=index),index)
                    self.assertEqual(dashboard.selected_item_index(rows,previous,hint=index),
                                     self.expected(ordered,previous,rows.raw))

    def test_wrong_and_invalid_hints_fall_back_to_exact_ordinals(self):
        for rows in self.scopes():
            if len(rows)<2:
                continue
            index = len(rows)//2
            previous = rows[index]
            for hint in ((index+1)%len(rows),-1,len(rows),None,True,1.5,'1'):
                with self.subTest(source=rows.source_id,view=rows.view,raw=rows.raw,hint=hint):
                    self.assertEqual(rows.find_index(previous,hint=hint),index)

    def test_raw_duplicate_canonical_url_does_not_accept_the_wrong_identity(self):
        rows = self.store.rows(source_id='a',raw=True)
        candidates = [(index,rows[index]) for index in range(len(rows))]
        for index,previous in candidates:
            story = previous['_body_ref'].story_url
            other = next((position for position,row in candidates
                          if position!=index and story and row['_body_ref'].story_url==story),None)
            if other is not None:
                self.assertEqual(rows.find_index(previous,hint=other),index)
                break
        else:
            self.fail('fixture did not include distinct raw members of one story')

    def test_identity_only_nonrepresentative_remains_absent_in_combined_queue(self):
        rows = self.store.rows(view='today')
        ordered = self.oracle(rows)
        winners = {row[:2] for row in ordered}
        candidate = None
        for index in range(len(rows)):
            row = rows[index]
            for member in row.get('_group_items',[row]):
                identity = member['_source_id'],member['_item_id']
                if identity not in winners:
                    candidate = index,{'_source_id':identity[0],'_item_id':identity[1]}
                    break
            if candidate:
                break
        self.assertIsNotNone(candidate)
        index,previous = candidate
        self.assertIsNone(rows.find_index(previous,hint=index))

    def test_removed_hidden_or_filtered_target_never_selects_the_hint_decoy(self):
        for change in ('hidden','filter','delete'):
            with self.subTest(change=change):
                rows = self.store.rows(source_id='b',raw=False)
                index = len(rows)//2
                previous = rows[index]
                identity = previous['_source_id'],previous['_item_id']
                with self.connection:
                    if change=='delete':
                        self.connection.execute('DELETE FROM items WHERE source_id=? AND item_id=?',identity)
                    else:
                        self.connection.execute('UPDATE items SET '+
                            ('hidden=1' if change=='hidden' else "queue_author='noise',saved=0")+
                            ' WHERE source_id=? AND item_id=?',identity)
                self.store.invalidate()
                self.store.counts()
                ordered = self.oracle(rows)
                self.assertEqual(rows.find_index(previous,hint=index),self.expected(ordered,previous))

    def test_cross_source_representative_change_accepts_current_canonical_group(self):
        rows = self.store.rows(view='today')
        index = next(index for index in range(len(rows)) if len(rows[index].get('_group_items',[]))>1)
        previous = rows[index]
        with self.connection:
            self.connection.execute('UPDATE items SET hidden=1 WHERE source_id=? AND item_id=?',
                                    (previous['_source_id'],previous['_item_id']))
        self.store.invalidate()
        self.store.counts()
        expected = self.expected(self.oracle(rows),previous)
        self.assertIsNotNone(expected)
        rows[expected]  # Verify a fresh warm canonical-group row, not a cold probe.
        with mock.patch.object(queue_store.QueryPlan,'ordinal_sql',side_effect=AssertionError('unnecessary ordinal')):
            self.assertEqual(rows.find_index(previous,hint=expected),expected)
        current = rows[expected]
        self.assertNotEqual((current['_source_id'],current['_item_id']),
                            (previous['_source_id'],previous['_item_id']))
        self.assertEqual(current['_body_ref'].story_url,previous['_body_ref'].story_url)

    def test_fresh_page_after_body_update_resolves_new_own_body(self):
        source = self.sources[0]
        rows = self.store.rows(source_id=source['id'],raw=True)
        index = len(rows)//2
        previous = rows[index]
        ticket = rows.selection_ticket(index)
        incoming = [json.loads(row[0]) for row in self.connection.execute(
            'SELECT data FROM items WHERE source_id=? ORDER BY position',(source['id'],))]
        for row in incoming:
            row['body'] = 'NEW_OWN_'+row['title']
        prepared = dashboard.prepare_cache_items(source['id'],incoming)
        self.store.counts()
        snapshot = self.store.source_snapshot(source['id'],prepared)
        dashboard.cache_items(self.connection,source['id'],prepared,30)
        self.store.source_changed(snapshot)
        self.assertEqual(rows.order_token,ticket.version)
        with (mock.patch.object(queue_store.QueryPlan,'ordinal_sql',side_effect=AssertionError('unnecessary ordinal')),
              mock.patch.object(self.store,'page',side_effect=AssertionError('stable ticket loaded page'))):
            restored = dashboard.selected_item_index(rows,previous,hint=index,ticket=ticket)
        self.assertEqual(restored,index)
        self.assertEqual(item_body(rows[restored]),'NEW_OWN_'+previous['title'])
        cache = self.store.cache_stats()
        self.assertLessEqual(cache['entries'],cache['max_entries'])
        self.assertLessEqual(cache['estimated_bytes'],cache['max_bytes'])

    def test_cold_wrong_hint_never_loads_an_extra_page(self):
        rows = self.store.rows(view='today')
        index = len(rows)//2
        previous = rows[index]
        self.store.invalidate()
        self.store.counts()
        with mock.patch.object(self.store,'page',side_effect=AssertionError('cold hint page probe')):
            self.assertEqual(rows.find_index(previous,hint=index+1),index)

    def test_reordering_invalidates_the_ticket_even_when_badges_are_reused(self):
        rows = self.store.rows(source_id='a',raw=True)
        index = len(rows)//2
        previous,ticket = rows[index],rows.selection_ticket(index)
        incoming = [json.loads(value[0]) for value in self.connection.execute(
            'SELECT data FROM items WHERE source_id=? ORDER BY position',('a',))]
        prepared = dashboard.prepare_cache_items('a',list(reversed(incoming)))
        counts = self.store.counts()
        snapshot = self.store.source_snapshot('a',prepared)
        dashboard.cache_items(self.connection,'a',prepared,30)
        self.store.source_changed(snapshot)
        self.assertIs(self.store.counts(),counts)
        self.assertNotEqual(rows.order_token,ticket.version)
        expected = self.expected(self.oracle(rows),previous,raw=True)
        with mock.patch.object(self.store,'page',side_effect=AssertionError('stale ticket page probe')):
            self.assertEqual(rows.find_index(previous,hint=index,ticket=ticket),expected)

    def test_wrong_ticket_key_position_or_scope_cannot_select_a_decoy(self):
        rows = self.store.rows(view='today')
        index = len(rows)//2
        previous,ticket = rows[index],rows.selection_ticket(index)
        wrong = rows.selection_ticket((index+1)%len(rows))
        for hint,stamp in (((index+1)%len(rows),ticket),(index,wrong),(-1,ticket)):
            with self.subTest(hint=hint):
                self.assertEqual(rows.find_index(previous,hint=hint,ticket=stamp),index)
        other = self.store.rows(view='unread')
        expected = self.expected(self.oracle(other),previous)
        self.assertEqual(other.find_index(previous,hint=index,ticket=ticket),expected)

    def test_today_boundary_invalidates_order_ticket(self):
        rows = self.store.rows(view='today')
        previous,ticket = rows[0],rows.selection_ticket(0)
        self.store.tick(self.now+48*3600)
        self.assertNotEqual(rows.order_token,ticket.version)
        self.assertEqual(rows.find_index(previous,hint=0,ticket=ticket),
                         self.expected(self.oracle(rows),previous))

    def test_flags_and_filter_mode_invalidate_selection_ticket(self):
        rows = self.store.rows(source_id='a',raw=True)
        previous,ticket = rows[0],rows.selection_ticket(0)
        snapshot = self.store.flag_snapshot(previous)
        dashboard.set_item_flag(self.connection,'a',previous,'hidden',True)
        self.store.flags_changed(snapshot,flag='hidden')
        self.assertNotEqual(rows.order_token,ticket.version)
        self.assertIsNone(rows.find_index(previous,hint=0,ticket=ticket))
        rows = self.store.rows(view='today')
        previous,ticket = rows[0],rows.selection_ticket(0)
        self.store.set_include_filtered(True)
        self.assertNotEqual(rows.order_token,ticket.version)
        self.assertEqual(rows.find_index(previous,hint=0,ticket=ticket),
                         self.expected(self.oracle(rows),previous))

    def test_failed_order_guard_leaves_counts_and_ticket_invalid(self):
        rows = self.store.rows(source_id='a',raw=True)
        previous,ticket = rows[0],rows.selection_ticket(0)
        incoming = [json.loads(value[0]) for value in self.connection.execute(
            'SELECT data FROM items WHERE source_id=? ORDER BY position',('a',))]
        for row in incoming:
            row['body']='FRESH_'+row['title']
        prepared = dashboard.prepare_cache_items('a',incoming)
        self.store.counts()
        snapshot = self.store.source_snapshot('a',prepared)
        dashboard.cache_items(self.connection,'a',prepared,30)
        with mock.patch.object(self.store,'_source_order_signature',side_effect=sqlite3.OperationalError('owned guard fault')):
            with self.assertRaises(sqlite3.OperationalError):
                self.store.source_changed(snapshot)
        self.assertIsNone(self.store._counts)
        self.assertNotEqual(rows.order_token,ticket.version)
        self.assertEqual(self.store.counts(),self.store._count_values())
        restored=rows.find_index(previous,hint=0,ticket=ticket)
        self.assertEqual(item_body(rows[restored]),'FRESH_'+previous['title'])

    def test_ticket_cannot_cross_store_sessions_or_retain_the_store(self):
        rows = self.store.rows(view='today')
        index = len(rows)//2
        previous,ticket = rows[index],rows.selection_ticket(index)
        other = dashboard.make_queue_store(self.connection,self.sources,self.bodies)
        self.addCleanup(other.close)
        other.tick(self.now)
        candidates = other.rows(view='today')
        self.assertNotEqual(candidates.order_token,ticket.version)
        with mock.patch.object(other,'page',side_effect=AssertionError('foreign ticket page probe')):
            self.assertEqual(candidates.find_index(previous,hint=index+1,ticket=ticket),index)
        self.assertIs(type(ticket.version[0]),object)
        self.assertTrue(all(isinstance(value,(str,int,bool)) for value in ticket.version[1:]))
        self.assertTrue(all(isinstance(value,str) for value in ticket.key))

    def test_actual_controller_uses_tickets_for_body_refreshes_at_both_widths(self):
        for width in (96,180):
            with self.subTest(width=width), \
                 mock.patch.object(queue_store.QueryPlan,'ordinal_sql',side_effect=AssertionError('controller ranked stable order')):
                test = controller_fixtures.RefreshCountInputTests()
                self.assertEqual(test.exercise(width=width,same_membership=True),[''])

    def test_missing_identity_does_not_load_a_page_or_run_sql(self):
        rows = self.store.rows(source_id='a',raw=True)
        with mock.patch.object(self.store,'page',side_effect=AssertionError('page loaded')), \
             mock.patch.object(queue_store.QueryPlan,'ordinal_sql',side_effect=AssertionError('ordinal')):
            self.assertIsNone(rows.find_index({},hint=0))
            self.assertIsNone(rows.find_index({'_story_url':'https://fixture.invalid/story/1'},hint=0))


if __name__ == '__main__':
    unittest.main()
