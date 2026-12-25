"""Mark all read touches only the rows that were listed, and z restores them."""
import contextlib
import curses
import sqlite3
import time
import unittest
from unittest import mock

import cache_jobs
import dashboard
import flag_writes
from hide_undo import HideUndo
from item_store import BodyStore
import test_ui_writes

M, Z, Q = ord('M'), ord('z'), ord('q')


def post(title, url=None, **fields):
    return {'title': title, 'url': url or 'https://fixture.invalid/' + title, 'body': 'OWN_' + title,
            'published': '2026-10-14T00:00:00Z', **fields}


class TargetTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [{'id': identity, 'title': identity.upper(), 'type': 'rss', 'url': f'https://fixture.invalid/{identity}'}
                        for identity in ('a', 'b')]
        dashboard.cache_items(self.connection, 'a', [post('one', 'https://fixture.invalid/shared'), post('two')], 30)
        dashboard.cache_items(self.connection, 'b', [post('copy', 'https://fixture.invalid/shared'), post('three')], 30)
        bodies = self.enterContext(contextlib.closing(BodyStore(self.connection)))
        self.store = self.enterContext(contextlib.closing(dashboard.make_queue_store(self.connection, self.sources, bodies)))

    def read(self):
        return dict(((source, title), read) for source, title, read in self.connection.execute(
            "SELECT source_id,json_extract(data,'$.title'),read FROM items"))

    def test_targets_include_duplicates_and_never_read_bodies(self):
        with mock.patch.object(BodyStore, 'read', side_effect=AssertionError('loaded a body')):
            targets = self.store.rows(view='unread').unread_targets()
        self.assertEqual(sorted(target[0] for target in targets), ['a', 'a', 'b', 'b'])
        self.assertEqual(len({target[2] for target in targets}), 3)

    def test_later_arrivals_and_saved_flags_are_left_alone_and_undo_is_exact(self):
        with self.connection:
            self.connection.execute("UPDATE items SET read=1 WHERE source_id='a' AND json_extract(data,'$.title')='two'")
            self.connection.execute("UPDATE items SET saved=1 WHERE source_id='b'")
        before = self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()
        targets = self.store.rows(view='unread').unread_targets()
        dashboard.cache_items(self.connection, 'a', [post('late')], 30)
        changed = flag_writes.mark_all_read(self.connection, targets)
        self.assertEqual(len(changed), 3)  # 'two' was already read.
        self.assertEqual(self.read()['a', 'late'], 0)
        undo = HideUndo()
        undo.remember(changed, 'read')
        self.assertEqual(undo.restore(self.connection).count, 3)
        with self.connection:
            self.connection.execute("DELETE FROM items WHERE json_extract(data,'$.title')='late'")
        after = self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()
        flags = [name[1] for name in self.connection.execute('PRAGMA table_info(items)')]
        keep = [flags.index(name) for name in ('source_id', 'item_id', 'read', 'saved', 'hidden')]
        self.assertEqual([[row[i] for i in keep] for row in after], [[row[i] for i in keep] for row in before])

    def test_revised_row_with_a_new_story_receipt_stays_unread(self):
        targets = self.store.rows(source_id='a').unread_targets()
        with self.connection:
            self.connection.execute("UPDATE items SET queue_story='note:revised' WHERE json_extract(data,'$.title')='two'")
        self.assertEqual(len(flag_writes.mark_all_read(self.connection, targets)), 1)
        self.assertEqual(self.read()['a', 'two'], 0)

    def test_search_marks_only_matches_and_their_duplicates(self):
        rows = self.store.rows(view='unread')
        shared = [row for row in rows if row['url'].endswith('/shared')]
        self.assertEqual(len(shared), 1)
        identities = [rowid for rowid, in self.connection.execute(
            'SELECT rowid FROM items WHERE source_id=? AND item_id=?', (shared[0]['_source_id'], shared[0]['_item_id']))]
        self.assertEqual({target[0] for target in rows.unread_targets(identities)}, {'a', 'b'})
        self.assertEqual(len(rows.unread_targets(identities)), 2)
        self.assertEqual(rows.unread_targets([]), ())

    def test_failure_rolls_back_the_whole_list(self):
        targets = self.store.rows(view='unread').unread_targets()
        self.connection.execute("""CREATE TEMP TRIGGER reject BEFORE UPDATE OF read ON items
            WHEN NEW.source_id='b' BEGIN SELECT RAISE(ABORT,'controlled'); END""")
        with self.assertRaises(sqlite3.Error):
            flag_writes.mark_all_read(self.connection, targets)
        self.assertEqual(set(self.read().values()), {0})

    def test_command_rejects_malformed_receipts(self):
        for targets in ((), [('a', 'b', None)], (('a', 'b'),), (('a', 1, None),), (('a', 'b', 3),)):
            with self.subTest(targets=targets), self.assertRaises(ValueError):
                cache_jobs.ReadAll(targets)
        with self.assertRaises(ValueError):
            cache_jobs.Undo((('a', 'b'),), 'saved')


class ControllerTests(unittest.TestCase):
    exercise = test_ui_writes.UIWriteTests.exercise

    def run_keys(self, *keys, width=180):
        frames = []
        # -1 is a quiet input poll: it lets the UI draw a finished write.
        keys = [key for pressed in keys for key in (pressed, *[-1] * 20)]
        result, _ = self.exercise(keys=keys, captures=frames, width=width, key_hook=lambda _, key: key == -1 and time.sleep(.003))
        text = ['\n'.join(''.join(cell[0] for cell in row) for row in frame) for frame in frames]
        return [row[0] for row in result], text

    def test_second_press_confirms_and_z_restores(self):
        read, text = self.run_keys(M, M, Q)
        self.assertEqual(read, [1, 1])
        self.assertTrue(any('M again marks 2 posts read in' in frame for frame in text))
        self.assertTrue(any('Marked all read' in frame for frame in text))
        self.assertEqual(self.run_keys(M, M, Z, Q)[0], [0, 0])

    def test_any_other_key_cancels(self):
        read, text = self.run_keys(M, curses.KEY_UP, M, Q)
        self.assertEqual(read, [0, 0])
        self.assertTrue(any('Nothing marked read.' in frame for frame in text))
        self.assertEqual(self.run_keys(M, ord('f'), M, Q)[0], [0, 0])

    def test_the_whole_question_fits_a_96_column_window(self):
        _, text = self.run_keys(M, Q, width=96)
        self.assertTrue(any('Any other key cancels.' in frame for frame in text))

    def test_one_press_and_quit_marks_nothing(self):
        self.assertEqual(self.run_keys(M, Q)[0], [0, 0])


if __name__ == '__main__':
    unittest.main()
