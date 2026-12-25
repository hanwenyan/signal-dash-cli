"""Owned cache/UI fixtures: automatic reads must not lose explicit actions."""
import curses
from contextlib import closing
import json
from pathlib import Path
import pickle
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import dashboard
import author_mutes
import cache_jobs
import flag_writes
from item_store import BodyReference
from test_dashboard import TerminalHarness
from test_rss_sources import rss, URL
import test_ui_writes as fixtures


class BusyActionTests(unittest.TestCase):
    def test_navigation_then_save_and_quit_preserves_the_save_under_single_slot_pressure(self):
        controller = fixtures.UIWriteTests(methodName='runTest')
        result, pending = controller.exercise(delay=True, capacity=1,
            keys=[curses.KEY_RIGHT, curses.KEY_DOWN, ord('s'), ord('q')])
        self.assertEqual(result, [(1, 0, 0), (0, 1, 0)])
        self.assertIn(0, pending, 'a deferred save must not publish an optimistic saved flag')

    def test_other_explicit_flags_survive_the_same_automatic_read_pressure(self):
        for action, expected in (('m', (1, 0, 0)), ('x', (0, 0, 1))):
            with self.subTest(action=action):
                result, _ = fixtures.UIWriteTests(methodName='runTest').exercise(delay=True, capacity=1,
                    keys=[curses.KEY_RIGHT, curses.KEY_DOWN, ord(action), ord('q')])
                self.assertEqual(result, [(1, 0, 0), expected])

    def test_author_action_survives_automatic_read_pressure_and_quit(self):
        details = {}
        result, _ = fixtures.UIWriteTests(methodName='runTest').exercise(delay=True, author=True, capacity=1,
            details=details, keys=[curses.KEY_RIGHT, curses.KEY_DOWN, ord('a'), 13, ord('q')])
        self.assertEqual(result, [(1, 0, 0), (0, 0, 0)])
        self.assertEqual(details['mutes'], ('other',))

    def test_unknown_prior_commit_cancels_deferred_save_without_false_confirmation(self):
        class UnknownRead(sqlite3.Connection):
            def commit(connection):
                read = connection.execute('SELECT SUM(read) FROM items').fetchone()[0]
                super().commit()
                if read:
                    raise sqlite3.OperationalError('PRIVATE_UNKNOWN_PRIOR_COMMIT')
        frames, details = [], {}
        result, _ = fixtures.UIWriteTests(methodName='runTest').exercise(delay=True, capacity=1,
            writer_kind=UnknownRead, captures=frames, details=details,
            keys=[curses.KEY_RIGHT, curses.KEY_DOWN, ord('s'), ord('q')])
        self.assertEqual(result, [(1, 0, 0), (0, 0, 0)])
        self.assertTrue(details['failure_shown'])
        text = '\n'.join(''.join(char for char, _ in row) for frame in frames for row in frame)
        self.assertNotIn('Saved.', text)
        self.assertNotIn('PRIVATE_', text)

    def test_real_curses_retains_save_before_quit_while_read_owns_the_only_slot(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-busy-action-') as directory:
            root = Path(directory)
            config, cache = root/'config.toml', root/'cache.sqlite3'
            config.write_text(f'[[sources]]\nid="releases"\ntitle="Releases"\ntype="rss"\nurl="{URL}"\n')
            bootstrap = (
                'import threading,dashboard,flag_writes,ui_writes\n'
                'dashboard.time.time=lambda:1791684000\n'
                f'dashboard.fetch_url=lambda *args,**kwargs:{rss(3)!r}\n'
                'released=threading.Event()\n'
                'original_apply=flag_writes.apply\n'
                'def apply(connection,command):\n'
                '    if command.flag=="read" and not released.wait(2):\n'
                '        raise AssertionError("owned read barrier did not receive q")\n'
                '    return original_apply(connection,command)\n'
                'flag_writes.apply=apply\n'
                'original_read=dashboard.InputReader.read\n'
                'def read(self,*args,**kwargs):\n'
                '    key=original_read(self,*args,**kwargs)\n'
                '    if key==ord("q"): released.set()\n'
                '    return key\n'
                'dashboard.InputReader.read=read\n'
                'original_writes=ui_writes.Writes\n'
                'def writes(*args,**kwargs):\n'
                '    kwargs["max_pending"]=1\n'
                '    return original_writes(*args,**kwargs)\n'
                'ui_writes.Writes=writes\n'
                'dashboard.main()\n'
            )
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OWN_BODY_0002_COMPLETE_END')
                terminal.select_source('releases')
                terminal.read_until(b'OWN_BODY_0000_COMPLETE_END')
                terminal.write(b'\tj')
                terminal.read_until(b'OWN_BODY_0001_COMPLETE_END')
                terminal.write(b'sq')
                self.assertEqual(terminal.wait(), 0)
                self.assertNotIn(b'Traceback', terminal.output)
                self.assertNotIn(b'ResourceWarning', terminal.output)
            with closing(dashboard.open_cache(cache)) as connection:
                rows = connection.execute('SELECT data,read,saved FROM items ORDER BY position').fetchall()
                self.assertEqual([(json.loads(data)['title'], read, saved) for data, read, saved in rows],
                                 [('Release 0000', 1, 0), ('Release 0001', 0, 1), ('Release 0002', 0, 0)])


class DeferredReceiptTests(unittest.TestCase):
    # Reuse the owned DELETE-journal cache/lease fixture without rediscovering
    # all of that module's tests in this module.
    setUp = fixtures.FrameTests.setUp
    events = fixtures.FrameTests.events
    first = fixtures.FrameTests.first

    def test_pending_packet_is_bounded_frozen_and_confirmed_only_after_commit(self):
        item = self.first()
        original_id = item['_item_id']
        with mock.patch.object(BodyReference, 'load', side_effect=AssertionError('body read')):
            command = flag_writes.freeze('a', item, 'saved', True, dashboard.item_id)
        with mock.patch.object(self.writes.jobs, 'submit', return_value=False):
            self.assertTrue(self.writes.submit(command, defer=True))
            self.assertTrue(self.writes.pending and self.writes.user_pending and self.writes.deferred)
            self.assertLess(len(pickle.dumps(self.writes._deferred)), 1024)
            self.assertEqual(self.writes.writer.pending, ())
            self.assertEqual(item['_saved'], '0')
            self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone()[0], 0)
        item['_item_id'] = 'not-the-seen-target'
        events = self.events()
        self.assertEqual([(event.accepted, event.message) for event in events], [(True, 'Saved.')])
        self.assertEqual(self.connection.execute('SELECT saved FROM items WHERE item_id=?', (original_id,)).fetchone(), (1,))
        self.assertEqual(item['_saved'], '0', 'an old UI row must remain unmodified until matched publication')
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready)
            self.assertEqual(self.store.rows(source_id='a')[0]['_saved'], '1')

    def test_a_second_action_cannot_replace_the_single_retained_packet(self):
        item = self.first()
        save = flag_writes.freeze('a', item, 'saved', True, dashboard.item_id)
        hide = flag_writes.freeze('a', item, 'hidden', True, dashboard.item_id)
        read = flag_writes.freeze('a', item, 'read', True, dashboard.item_id)
        with mock.patch.object(self.writes.jobs, 'submit', return_value=False):
            self.assertTrue(self.writes.submit(save, defer=True))
            self.assertTrue(self.writes.submit(save, defer=True))  # Same pending intention is idempotent.
            self.assertFalse(self.writes.submit(hide, defer=True))
            self.assertFalse(self.writes.automatic_read(read))
            self.assertEqual(self.writes._deferred, save)
        events = self.events()
        self.assertEqual([event.command for event in events], [save])
        self.assertEqual(self.connection.execute('SELECT saved,hidden FROM items WHERE item_id=?',
                         (item['_item_id'],)).fetchone(), (1, 0))

    def test_in_flight_conflict_is_not_replayed_as_an_inverse_toggle(self):
        command = flag_writes.freeze('a', self.first(), 'saved', True, dashboard.item_id)
        self.assertTrue(self.writes.submit(command))
        self.assertFalse(self.writes.submit(command, defer=True))
        self.assertFalse(self.writes.deferred)
        events = self.events()
        self.assertEqual([event.command for event in events], [command])

    def test_author_preference_uses_the_same_single_pending_slot(self):
        command = cache_jobs.Author('a', 'person', True)
        with mock.patch.object(self.writes.jobs, 'submit', return_value=False):
            self.assertTrue(self.writes.submit(command, defer=True))
        self.assertEqual([event.command for event in self.events()], [command])
        self.assertEqual(author_mutes.read(self.connection, self.sources[0]), ('person',))

    def test_retained_hide_is_already_pending_before_worker_admission(self):
        command = flag_writes.freeze('a', self.first(), 'hidden', True, dashboard.item_id)
        with mock.patch.object(self.writes.jobs, 'submit', return_value=False):
            self.assertTrue(self.writes.submit(command, defer=True))
            self.assertTrue(self.writes.hide_pending)
            self.assertEqual(self.connection.execute('SELECT SUM(hidden) FROM items').fetchone()[0], 0)
        self.events()
        self.assertFalse(self.writes.hide_pending)

    def test_failed_observations_cannot_starve_a_retained_save(self):
        item = self.first()
        read = flag_writes.freeze('a', item, 'read', True, dashboard.item_id)
        save = flag_writes.freeze('a', item, 'saved', True, dashboard.item_id)
        with mock.patch.object(self.writes.writer, '_maximum', 1), \
             mock.patch.object(self.writes.jobs, 'collect', side_effect=RuntimeError('PRIVATE_COLLECT_FAILURE')):
            self.assertTrue(self.writes.submit(read))
            self.assertTrue(self.writes.submit(save, defer=True))
            events = []
            deadline = time.monotonic()+1
            while self.writes.user_pending and time.monotonic()<deadline:
                events.extend(self.writes.poll())
                if self.writes.user_pending:
                    self.writes.wait(.002)
            self.assertFalse(self.writes.user_pending, 'observation retries starved the retained user action')
            self.assertEqual([(event.accepted, event.message) for event in events if event.command == save],
                             [(True, 'Saved.')])
        self.assertEqual(self.connection.execute('SELECT saved FROM items WHERE item_id=?',
                         (item['_item_id'],)).fetchone(), (1,))

    def test_undo_keeps_the_exact_committed_hide_receipt_while_waiting(self):
        item = self.first()
        hidden = flag_writes.freeze('a', item, 'hidden', True, dashboard.item_id)
        self.assertTrue(self.writes.submit(hidden))
        targets = self.events()[0].effect.targets
        command = cache_jobs.Undo(targets)
        with mock.patch.object(self.writes.jobs, 'submit', return_value=False):
            self.assertTrue(self.writes.submit(command, defer=True))
        events = self.events()
        self.assertEqual([(event.command, event.accepted) for event in events], [(command, True)])
        self.assertEqual(self.connection.execute('SELECT hidden FROM items WHERE item_id=?',
                         (item['_item_id'],)).fetchone(), (0,))

    def test_background_or_observation_packets_cannot_use_the_user_wait_slot(self):
        command = flag_writes.freeze('a', self.first(), 'saved', True, dashboard.item_id)
        with self.assertRaises(ValueError):
            self.writes.submit(command, user=False, defer=True)
        with self.assertRaises(ValueError):
            self.writes.submit(None, defer=True)

    def test_closing_the_writer_rejects_the_retained_action_instead_of_reporting_saved(self):
        command = flag_writes.freeze('a', self.first(), 'saved', True, dashboard.item_id)
        with mock.patch.object(self.writes.jobs, 'submit', return_value=False):
            self.assertTrue(self.writes.submit(command, defer=True))
        self.assertTrue(self.writes.writer.close(2))
        events = self.writes.poll()
        self.assertEqual([(event.command, event.accepted, event.user) for event in events], [(command, False, True)])
        self.assertNotIn('Saved.', events[0].message)
        self.assertFalse(self.writes.pending or self.writes.user_pending or self.writes.deferred)
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
