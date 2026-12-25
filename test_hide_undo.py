"""Hide recovery uses exact rows and preserves flags, filters and complete bodies."""
from collections import deque
import contextlib
import curses
import gc
import os
from pathlib import Path
import sqlite3
import select
import tempfile
import time
import unittest
from unittest import mock
import weakref

import dashboard
from hide_undo import HideUndo
from item_store import BodyStore
from test_dashboard import GridWindow, TerminalHarness, TODAY_FIXTURE_DAY


def post(label, url='https://fixture.invalid/shared'):
    return {'title': label, 'body': 'OWN_' + label + '_END', 'url': url,
            'published': '2026-10-14T00:00:00Z'}


class HideUndoTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.undo = HideUndo()
        for identity in ('a', 'b'):
            dashboard.cache_items(self.connection, identity, [post(identity)], 30)
        self.rows = [dashboard.cached_items(self.connection, identity)[0] for identity in ('a', 'b')]
        self.group = {**self.rows[0], '_group_items': self.rows}

    def hide(self, item=None):
        item = self.group if item is None else item
        pending = self.undo.capture(self.connection, 'a', item, dashboard.item_id)
        self.assertTrue(dashboard.set_item_flag(self.connection, 'a', item, 'hidden', True))
        self.undo.remember(pending)

    def test_exact_group_members_restore_without_loading_or_changing_bodies_read_save_or_health(self):
        with self.connection:
            self.connection.execute("UPDATE items SET read=1,saved=1 WHERE source_id='b'")
        before = self.connection.execute('SELECT * FROM items ORDER BY source_id').fetchall()
        health = self.connection.execute('SELECT * FROM source_state').fetchall()
        self.hide()
        with mock.patch.object(BodyStore, 'read', side_effect=AssertionError('Undo loaded a body')):
            restored = self.undo.restore(self.connection)
        self.assertEqual(restored.count, 2)
        self.assertEqual(restored.sources, {'a', 'b'})
        self.assertEqual(restored.bookmark, {'_source_id': 'a', '_item_id': self.rows[0]['_item_id']})
        self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY source_id').fetchall(), before)
        self.assertEqual(self.connection.execute('SELECT * FROM source_state').fetchall(), health)
        self.assertFalse(self.undo.targets)
        self.assertEqual(self.undo.restore(self.connection).count, 0)

    def test_already_hidden_missing_and_unrelated_rows_are_not_restored(self):
        dashboard.set_item_flag(self.connection, 'b', self.rows[1], 'hidden', True)
        self.rows[1]['_hidden'] = '0'  # Deliberately stale displayed metadata.
        missing = {'_source_id': 'missing', '_item_id': 'not-in-cache', 'body': 'UNUSED'}
        self.group['_group_items'].append(missing)
        dashboard.cache_items(self.connection, 'other', [post('other')], 30)
        other = dashboard.cached_items(self.connection, 'other')[0]
        dashboard.set_item_flag(self.connection, 'other', other, 'hidden', True)
        self.assertEqual(self.undo.capture(self.connection, 'a', self.group, dashboard.item_id),
                         (('a', self.rows[0]['_item_id']),))
        # Capture ignores vanished rows, but a new flag write now rejects an
        # incomplete group. Exercise recovery with the two present members.
        self.hide({'_group_items': self.rows[:2]})
        self.assertEqual(len(self.undo.targets), 1)
        self.assertEqual(self.undo.restore(self.connection).count, 1)
        self.assertEqual(self.connection.execute('SELECT source_id,hidden FROM items ORDER BY source_id').fetchall(),
                         [('a', 0), ('b', 1), ('other', 1)])

    def test_undo_uses_current_content_and_read_save_flags_after_a_refresh(self):
        self.hide(self.rows[0])
        dashboard.cache_items(self.connection, 'a', [{**post('a'), 'body': 'NEW_COMPLETE_BODY'}], 30)
        with self.connection:
            self.connection.execute("UPDATE items SET read=1,saved=1 WHERE source_id='a'")
        self.assertEqual(self.undo.restore(self.connection).count, 1)
        row = dashboard.cached_items(self.connection, 'a')[0]
        self.assertEqual((row['body'], row['_read'], row['_saved'], row['_hidden']),
                         ('NEW_COMPLETE_BODY', '1', '1', '0'))

    def test_deleted_records_are_not_recreated(self):
        self.hide()
        with self.connection:
            self.connection.execute("DELETE FROM items WHERE source_id='a'")
        result = self.undo.restore(self.connection)
        self.assertEqual(result.count, 1)
        self.assertEqual(result.sources, {'b'})
        self.assertEqual(self.connection.execute('SELECT source_id FROM items').fetchall(), [('b',)])

    def test_already_restored_rows_do_not_change_again(self):
        self.hide()
        dashboard.set_item_flag(self.connection, 'a', self.group, 'hidden', False)
        before = self.connection.total_changes
        self.assertEqual(self.undo.restore(self.connection).count, 0)
        self.assertEqual(self.connection.total_changes, before)
        self.assertFalse(self.undo.targets)

    def test_failed_restore_rolls_back_every_member_and_retains_receipt_for_retry(self):
        self.hide()
        receipt = self.undo.targets
        self.connection.execute("""CREATE TEMP TRIGGER reject_restore BEFORE UPDATE OF hidden ON items
            WHEN NEW.source_id='b' AND NEW.hidden=0 BEGIN SELECT RAISE(ABORT,'controlled'); END""")
        with self.assertRaisesRegex(sqlite3.Error, 'controlled'):
            self.undo.restore(self.connection)
        self.assertEqual(self.undo.targets, receipt)
        self.assertEqual(self.connection.execute('SELECT hidden FROM items').fetchall(), [(1,), (1,)])
        self.connection.execute('DROP TRIGGER reject_restore')
        self.assertEqual(self.undo.restore(self.connection).count, 2)

    def test_receipt_keeps_only_last_successful_hide_without_item_or_store_references(self):
        with contextlib.closing(BodyStore(self.connection)) as store:
            item = dashboard.cached_items(self.connection, 'a', body_store=store)[0]
            reference = weakref.ref(item['_body_ref'])
            self.hide(item)
            first = self.undo.targets
            self.undo.remember(())
            self.assertEqual(self.undo.targets, first)
            del item
            gc.collect()
            self.assertIsNone(reference())
            self.assertTrue(all(isinstance(value, str) for pair in self.undo.targets for value in pair))
        self.hide(self.rows[1])
        self.assertEqual(self.undo.restore(self.connection).sources, {'b'})
        self.assertEqual(self.connection.execute("SELECT hidden FROM items WHERE source_id='a'").fetchone(), (1,))
        self.undo.clear()
        self.assertEqual(self.undo.targets, ())

    def test_health_records_have_no_receipt_and_capture_never_writes(self):
        before = self.connection.total_changes
        self.assertEqual(self.undo.capture(self.connection, 'a', {'_kind': 'health'}, dashboard.item_id), ())
        with mock.patch.object(dashboard, 'item_id', side_effect=AssertionError('recomputed cached identity')):
            self.assertEqual(len(self.undo.capture(self.connection, 'a', self.group, dashboard.item_id)), 2)
        self.assertEqual(self.connection.total_changes, before)

    def test_late_commit_failure_rolls_back_and_keeps_retry_available(self):
        self.hide()
        self.connection.execute('PRAGMA foreign_keys=ON')
        self.connection.executescript('''CREATE TABLE parent(id PRIMARY KEY);
            CREATE TABLE child(id REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED);
            CREATE TEMP TRIGGER reject_commit AFTER UPDATE OF hidden ON items
            WHEN NEW.hidden=0 BEGIN INSERT INTO child VALUES('missing'); END;''')
        with self.assertRaises(sqlite3.IntegrityError):
            self.undo.restore(self.connection)
        self.assertTrue(self.undo.targets)
        self.assertEqual(self.connection.execute('SELECT hidden FROM items').fetchall(), [(1,), (1,)])
        self.assertEqual(self.connection.execute('SELECT * FROM child').fetchall(), [])
        self.connection.execute('DROP TRIGGER reject_commit')
        self.assertEqual(self.undo.restore(self.connection).count, 2)

    def test_recovery_hint_fits_all_supported_footer_contexts(self):
        for width in (96, 120, 180):
            for focus in ('sources', 'items', 'preview'):
                for group, author in ((False, False), (False, True), (True, False)):
                    with self.subTest(width=width, focus=focus, group=group, author=author):
                        text = dashboard.controls_text(width, focus, post('Target'), group, author, undo_available=True)
                        self.assertLessEqual(len(text), width-1)
                        for command in ('z Undo hide', '? Help', 'q Quit'):
                            self.assertIn(command, text)
        self.assertTrue(any('Undo the last hide' in line for line in dashboard.help_lines('kitty')))


class HideUndoFlowTests(unittest.TestCase):
    def exercise(self, *, paged, width=180, captures=None, filtered=False, fail_restore=False, only_item=False, fail_hide=False):
        sources = [{'id': 'feed', 'title': 'Feed', 'type': 'rss', 'url': 'https://fixture.invalid/feed'}]
        if filtered:
            sources[0]['exclude_title_terms'] = '["Target"]'
        keys = deque([ord('f'), ord('\t'), curses.KEY_UP] if filtered else [])
        keys.extend([ord('x'), ord('x'), ord('z')] if fail_hide else [ord('x'), ord('z')])
        if fail_restore:
            keys.append(ord('z'))
        keys.append(ord('q'))
        before_hide = []

        class Window(GridWindow):
            def timeout(self, value): pass
            def keypad(self, value): pass
            def clearok(self, value): pass
            def refresh(self):
                if captures is not None:
                    captures.append([row.copy() for row in self.cells])
            def getch(self):
                if not keys:
                    raise AssertionError('Undo flow did not terminate')
                key = keys.popleft()
                if fail_hide:
                    connection.execute('PRAGMA query_only=' + ('ON' if key == ord('x') and keys[0] == ord('z') else 'OFF'))
                if fail_restore and key == ord('z'):
                    connection.execute('PRAGMA query_only=' + ('ON' if keys[0] == ord('z') else 'OFF'))
                if key == ord('x') and not before_hide:
                    before_hide.extend(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall())
                return key

        with tempfile.TemporaryDirectory(prefix='signal-dash-hide-undo-') as directory, \
                contextlib.closing(dashboard.open_cache(Path(directory) / 'fixture.sqlite3')) as connection, \
                contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(dashboard.time, 'time', return_value=1791936000))
            posts = [post('Target')] if only_item else [post('Target'), post('Next', 'https://fixture.invalid/next')]
            dashboard.cache_items(connection, 'feed', posts, 30)
            dashboard.load_source_state(connection, sources[0])
            sources[0]['_checked_at'] = str(1791936000)
            with contextlib.closing(BodyStore(connection)) as bodies:
                store = dashboard.make_queue_store(connection, sources, bodies) if paged else None
                if store:
                    stack.callback(store.close)
                sources[0]['_items'] = store.rows(source_id='feed', raw=True) if store else dashboard.cached_items(connection, 'feed', body_store=bodies)
                if store:
                    sources[0]['_display_items'] = store.rows(source_id='feed')
                dashboard.add_combined_views(sources, store)
                before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
                # No real sources are admitted; SQL, controller and layout run.
                stack.enter_context(mock.patch.object(dashboard.RefreshSchedule, 'submit_due', return_value=0))
                stack.enter_context(mock.patch.object(dashboard, 'clear_terminal_graphics'))
                stack.enter_context(mock.patch.object(dashboard, 'InlineImage'))
                stack.enter_context(mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')))
                stack.enter_context(mock.patch.object(curses, 'ACS_HLINE', 0, create=True))
                stack.enter_context(mock.patch.object(curses, 'ACS_VLINE', 0, create=True))
                dashboard._run_ui(Window(width, 24), sources, connection, 'Ready', bodies, store)
                self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before_hide or before)
                if filtered:
                    self.assertEqual(sources[-1]['exclude_title_terms'], '["Target"]')
                if store:
                    self.assertEqual(store.counts(), store._count_values())
        return captures

    def test_hide_then_undo_restores_reader_and_flags_in_both_backends(self):
        for paged in (False, True):
            for width in (96, 180):
                with self.subTest(paged=paged, width=width):
                    captures = []
                    self.exercise(paged=paged, width=width, captures=captures)
                    frames = ['\n'.join(''.join(ch for ch, _ in row) for row in frame) for frame in captures]
                    self.assertIn('OWN_Target_END', frames[0])
                    self.assertNotIn('OWN_Target_END', frames[1])
                    self.assertIn('z Undo hide', frames[1])
                    self.assertIn('OWN_Target_END', frames[2])
                    self.assertIn('Hide undone', frames[2])

    def test_revealed_filtered_post_can_be_hidden_and_restored_without_mutating_rule(self):
        for paged in (False, True):
            with self.subTest(paged=paged):
                captures = []
                self.exercise(paged=paged, filtered=True, captures=captures)
                frames = ['\n'.join(''.join(ch for ch, _ in row) for row in frame) for frame in captures]
                self.assertIn('OWN_Target_END', frames[3])
                self.assertNotIn('OWN_Target_END', frames[4])
                self.assertIn('OWN_Target_END', frames[5])

    def test_controller_reports_failed_undo_and_allows_retry(self):
        captures = []
        self.exercise(paged=True, captures=captures, fail_restore=True)
        frames = ['\n'.join(''.join(ch for ch, _ in row) for row in frame) for frame in captures]
        self.assertNotIn('OWN_Target_END', frames[2])
        self.assertIn('z Undo hide', frames[2])
        self.assertIn('OWN_Target_END', frames[3])

    def test_last_item_can_be_restored_from_the_empty_reader(self):
        for paged in (False, True):
            with self.subTest(paged=paged):
                captures = []
                self.exercise(paged=paged, captures=captures, width=96, only_item=True)
                frames = ['\n'.join(''.join(ch for ch, _ in row) for row in frame) for frame in captures]
                self.assertIn('0/0', frames[1])
                self.assertIn('z Undo hide', frames[1])
                self.assertIn('OWN_Target_END', frames[2])

    def test_failed_second_hide_keeps_first_hide_recoverable(self):
        captures = []
        self.exercise(paged=True, captures=captures, fail_hide=True)
        frames = ['\n'.join(''.join(ch for ch, _ in row) for row in frame) for frame in captures]
        self.assertNotIn('OWN_Target_END', frames[2])
        self.assertIn('z Undo hide', frames[2])
        self.assertIn('OWN_Target_END', frames[3])

    def test_real_curses_search_recovers_a_removed_match_after_undo(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-hide-search-') as directory:
            root = Path(directory)
            config, cache = root/'sources.toml', root/'cache.sqlite3'
            config.write_text('[[sources]]\nid="feed"\ntitle="Feed"\ntype="rss"\nurl="https://fixture.invalid/feed"\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                posts = [post('Target'), post('Next', 'https://fixture.invalid/next')]
                for item in posts:
                    item['published'] = TODAY_FIXTURE_DAY
                dashboard.cache_items(connection, 'feed', posts, 30)
                before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            bootstrap = f'''import dashboard,inspect
from pathlib import Path
root=Path({str(root)!r})
dashboard.RefreshSchedule.submit_due=lambda *args,**kwargs:0
def forbidden(*args,**kwargs): raise AssertionError('network forbidden')
dashboard.fetch_url=forbidden
original=dashboard.draw
signature=inspect.signature(original)
def observe(*args,**kwargs):
    result=original(*args,**kwargs)
    values=signature.bind(*args,**kwargs).arguments
    if values.get('search_query')=='OWN_Target_END' and not values.get('search_pending') and not values.get('metadata_pending'):
        rows=values['items']
        if not rows: stage='search-empty'
        elif 'OWN_Target_END' in dashboard.item_body(rows[values['item_selected']]):
            stage='restored' if values['status'].startswith('Hide undone.') else 'search-ready'
        else: raise AssertionError('wrong search body')
        (root/stage).touch()
    return result
dashboard.draw=observe
dashboard.main()
'''
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OWN_Target_END')
                def wait_stage(name):
                    deadline = time.monotonic()+3
                    while not (root/name).exists() and time.monotonic() < deadline and terminal.process.poll() is None:
                        ready, _, _ = select.select([terminal.master], [], [], .005)
                        if ready:
                            try:
                                terminal.output.extend(os.read(terminal.master, 65536))
                            except OSError:
                                break
                    self.assertTrue((root/name).exists(), (name, terminal.process.poll(), bytes(terminal.output[-1800:])))
                terminal.write(b'/OWN_Target_END\n')
                wait_stage('search-ready')
                terminal.write(b'x')
                wait_stage('search-empty')
                terminal.write(b'z')
                wait_stage('restored')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
                self.assertNotIn(b'Traceback', terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)


if __name__ == '__main__':
    unittest.main()
