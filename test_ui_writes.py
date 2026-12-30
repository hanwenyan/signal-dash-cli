"""Owned real-controller queued writes; no native Ghostty or live providers."""
from collections import deque
from contextlib import closing, ExitStack
import curses
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

import cache_jobs
import author_mutes
from author_panel import AuthorPanel
from cache_lease import CacheBusy, CacheLease
from cache_writer import SerialWrites
import dashboard
import flag_writes
from item_store import BodyStore
import ui_writes
from test_dashboard import GridWindow, TODAY_FIXTURE_DAY


def post(title='First',**fields):return {'title':title,'url':'https://fixture.invalid/'+title,'body':'OWN_'+title+'_END',
                                       'published':TODAY_FIXTURE_DAY,**fields}


class ResourceTests(unittest.TestCase):
    def test_lease_pin_outlives_parent_until_database_owner_releases_it(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-owned-pin-') as directory:
            path=Path(directory)/'owned.sqlite3'
            with CacheLease(path) as lease:
                pin=lease.pin()
            try:
                with self.assertRaises(CacheBusy):
                    with CacheLease(path):pass
            finally:pin.close()
            with CacheLease(path):pass
            pin.close()

    def test_initializer_failure_closes_the_actual_connection_before_signalling_closed(self):
        closed=[]
        class Connection(sqlite3.Connection):
            def close(inner):
                super().close();closed.append(threading.get_ident())
        def fail(connection):raise ValueError('owned initializer failure')
        writer=SerialWrites(lambda:sqlite3.connect(':memory:',factory=Connection),initialize=fail)
        try:
            self.assertTrue(writer.ready.wait(2))
            self.assertTrue(writer.close(2))
            self.assertEqual(len(closed),1)
            self.assertNotEqual(closed[0],threading.get_ident())
            self.assertIn('initializer failure',writer.error)
        finally:self.assertTrue(writer.close(2))


class UIWriteTests(unittest.TestCase):
    def exercise(self,*,action='s',delay=False,keys=None,captures=None,author=False,
                 failure=False,writer_kind=None,details=None,width=180,capacity=8,key_hook=None,posts=None):
        owners=[]
        frames=[]
        commands=deque(keys or [curses.KEY_RIGHT,ord(action),ord('q')])
        began,released=threading.Event(),threading.Event()
        original_apply=flag_writes.apply
        original_author=author_mutes.set_muted
        pending_visible=[]
        failure_shown=[False]
        real_worker=dashboard.BackgroundWorker
        def worker(*args,**kwargs):
            value=real_worker(*args,**kwargs);owners.append(value);return value
        def apply(connection,command):
            if delay:
                began.set()
                if not released.wait(3):raise AssertionError('owned delayed write was not released')
            if failure:raise sqlite3.OperationalError('PRIVATE_WRITE_DETAILS')
            return original_apply(connection,command)
        def set_author(*args):
            if author:
                began.set()
                if not released.wait(3):raise AssertionError('owned author write was not released')
            return original_author(*args)
        class Window(GridWindow):
            def timeout(self,value):pass
            def keypad(self,value):pass
            def clearok(self,value):pass
            def refresh(self):
                self_case.assertFalse(connection.in_transaction,'UI held a read transaction during terminal output')
                frames.append([row.copy() for row in self.cells])
                if any('Writing changes' in self.line(row) for row in range(self.height)):
                    pending_visible.append(connection.execute('SELECT SUM(saved) FROM items').fetchone()[0])
                if (failure or writes.fatal) and not failure_shown[0] and any(
                        'not saved' in self.line(row) or 'outcome unknown' in self.line(row) for row in range(self.height)):
                    failure_shown[0]=True
                    commands.append(ord('q'))  # A failed/unknown drain needs a second quit.
            def getch(self):
                self_case.assertFalse(connection.in_transaction,'UI held a read transaction while waiting for input')
                if time.monotonic()>deadline:raise AssertionError('owned queued UI did not finish')
                if not ready[0] and not writes.fatal:
                    time.sleep(.002)
                    return -1
                if commands:
                    key=commands.popleft()
                    if key_hook is not None:key_hook(writes,key)
                    if key==ord('q') and (delay or author):
                        if not began.wait(.1):
                            commands.appendleft(key);return -1
                        released.set()
                    if isinstance(key,dashboard.MouseEvent):
                        packet=f'\x1b[<0;{key.x+1};{key.y+1}M'
                        commands.extendleft(reversed(list(map(ord,packet[1:]))))
                        return 27
                    return key
                time.sleep(.002)
                return -1
        self_case=self
        ready=[False]
        real_draw=dashboard.draw
        def draw(*args,**kwargs):
            value=real_draw(*args,**kwargs)
            # A one-pane window shows no reader until it is opened.
            ready[0]=(args[13].readable or args[17] is not None or
                      args[0].width<dashboard.WIDE_COLUMNS and args[7]!='preview')
            return value
        with tempfile.TemporaryDirectory(prefix='signal-dash-owned-ui-writes-') as directory, CacheLease(Path(directory)/'owned.sqlite3') as lease, \
             closing(dashboard.open_cache(Path(directory)/'owned.sqlite3')) as connection, closing(BodyStore(connection)) as bodies, ExitStack() as stack:
            path=Path(directory)/'owned.sqlite3'
            sources=[{'id':'a','title':'Owned','type':'rss','url':'https://www.reddit.com/r/owned/.rss'}]
            dashboard.cache_items(connection,'a',posts or [post('First',author='person'),post('Second',author='other')],30)
            store=stack.enter_context(closing(dashboard.make_queue_store(connection,sources,bodies)))
            sources[0]['_items']=store.rows(source_id='a',raw=True)
            sources[0]['_display_items']=store.rows(source_id='a')
            dashboard.add_combined_views(sources,store)
            catalog=cache_jobs.Catalog.freeze(sources,store.settings,dashboard.filter_values)
            helper=cache_jobs.Helpers(dashboard.commit_source_refresh,dashboard.SourceRefresh,dashboard.record_source_error,dashboard.load_source_state)
            connect=(lambda:sqlite3.connect(path,factory=writer_kind)) if writer_kind else None
            writes=ui_writes.Writes(path,catalog,helper,store,sources,cache_jobs.View(False,time.time()-86400),
                                   pin=lease.pin(),connect=connect,max_pending=capacity)
            stack.callback(writes.close,2)
            graphics=mock.Mock()
            graphics.clear.side_effect=lambda:self.assertFalse(connection.in_transaction,
                'UI held a read transaction during graphics output/cleanup')
            schedule=dashboard.RefreshSchedule(sources,fetch=dashboard.refresh_write_source)
            schedule.submit_due=mock.Mock(return_value=0)
            for name,value in (('BackgroundWorker',worker),('RefreshSchedule',lambda *args,**kwargs:schedule),
                    ('InlineImage',lambda:graphics),('clear_terminal_graphics',lambda:None),('draw',draw),
                    ('fetch_url',mock.Mock(side_effect=AssertionError('network forbidden')))):
                stack.enter_context(mock.patch.object(dashboard,name,value))
            stack.enter_context(mock.patch.object(flag_writes,'apply',apply))
            stack.enter_context(mock.patch.object(author_mutes,'set_muted',set_author))
            for name in ('ACS_HLINE','ACS_VLINE'):
                stack.enter_context(mock.patch.object(curses,name,0,create=True))
            deadline=time.monotonic()+5
            try:dashboard._run_ui(Window(width,24),sources,connection,'Owned queued controller',bodies,store,writes=writes)
            finally:
                released.set()
                self.assertTrue(writes.close(2))
                for owner in owners:
                    owner.close()
                    for thread in owner.threads:thread.join(2)
                dashboard.clear_content_caches()
            result=connection.execute('SELECT read,saved,hidden FROM items ORDER BY position').fetchall()
            if details is not None:
                details.update(mutes=author_mutes.read(connection,sources[-1]),failure_shown=failure_shown[0])
            self.assertEqual(connection.execute('PRAGMA query_only').fetchone()[0],1)
            self.assertTrue(writes.writer.stopped.is_set() and writes.writer.connection_closed.is_set())
            self.assertFalse(writes.user_pending)
            self.assertTrue(all(owner.closed and not any(thread.is_alive() for thread in owner.threads) for owner in owners))
        if captures is not None:captures.extend(frames)
        return result,pending_visible

    def test_quit_waits_for_a_delayed_accepted_save(self):
        result,pending=self.exercise(delay=True)
        self.assertEqual(result,[(0,1,0),(0,0,0)])
        self.assertIn(0,pending,'pending UI must not display an optimistic Saved flag')

    def test_manual_read_hide_and_save_use_the_writer_not_the_readonly_ui_connection(self):
        for action,column in (('m',0),('s',1),('x',2)):
            with self.subTest(action=action):
                result,_=self.exercise(action=action)
                self.assertEqual(result[0][column],1)
                self.assertEqual(sum(sum(row) for row in result),1)

    def test_auto_read_navigation_keeps_the_requested_next_item_unread(self):
        result,_=self.exercise(keys=[curses.KEY_RIGHT,curses.KEY_DOWN,ord('q')])
        self.assertEqual(result,[(1,0,0),(0,0,0)])

    def test_save_then_immediate_navigation_also_records_the_read(self):
        result,_=self.exercise(keys=[curses.KEY_RIGHT,ord('s'),curses.KEY_DOWN,ord('q')])
        self.assertEqual(result,[(1,1,0),(0,0,0)])

    def test_single_slot_pressure_keeps_the_read_and_quit_drains_both_mutations(self):
        result,_=self.exercise(delay=True,capacity=1,
            keys=[curses.KEY_RIGHT,ord('s'),curses.KEY_DOWN,ord('q')])
        self.assertEqual(result,[(1,1,0),(0,0,0)])

    def test_buffered_click_does_not_activate_an_action_after_a_refresh_changes_the_view(self):
        refreshed=[]
        def hook(writes,key):
            if not isinstance(key,dashboard.MouseEvent):return
            command=cache_jobs.Refresh.freeze('a',dashboard.SourceRefresh(dashboard.prepare_cache_items('a',[
                post('First',body='OWN_CHANGED_END'),post('Second')])))
            self.assertTrue(writes.submit(command))
            self.assertTrue(writes.writer.received.wait(2))
            refreshed.append(True)
        frames=[]
        click=dashboard.MouseEvent(dashboard.pane_layout(180)[1]+3,21,0,True)
        with mock.patch.object(dashboard,'activate_reader_action') as activate:
            self.exercise(keys=[curses.KEY_RIGHT,click,ord('q')],key_hook=hook,captures=frames)
        self.assertEqual(refreshed,[True])
        activate.assert_not_called()
        self.assertTrue(any('View changed.' in ''.join(ch for ch,_ in frame[-2]) for frame in frames))

    def test_click_in_the_unchanged_view_still_activates_its_action(self):
        click=dashboard.MouseEvent(dashboard.pane_layout(180)[1]+3,21,0,True)
        with mock.patch.object(dashboard,'activate_reader_action',return_value='Owned open action.') as activate:
            self.exercise(keys=[curses.KEY_RIGHT,click,ord('q')])
        activate.assert_called_once()

    def test_pending_automatic_read_does_not_obscure_keyboard_action_selection(self):
        frames=[]
        result,_=self.exercise(delay=True,captures=frames,keys=[curses.KEY_RIGHT,curses.KEY_DOWN,
            curses.KEY_RIGHT,curses.KEY_RIGHT,curses.KEY_RIGHT,ord('q')])
        self.assertEqual(result,[(1,0,0),(0,0,0)])
        self.assertTrue(any('COPY LINK selected' in ''.join(ch for ch,_ in frame[-2]) for frame in frames))

    def test_quit_from_author_controls_drains_an_accepted_preference(self):
        details={}
        result,_=self.exercise(author=True,details=details,
            keys=[curses.KEY_RIGHT,ord('a'),13,ord('q')])
        self.assertEqual(details['mutes'],('person',))
        self.assertEqual(result,[(0,0,0),(0,0,0)])

    def test_failed_exit_drain_shows_the_error_and_requires_a_second_quit(self):
        details={}
        result,_=self.exercise(delay=True,failure=True,details=details)
        self.assertEqual(result,[(0,0,0),(0,0,0)])
        self.assertTrue(details['failure_shown'])

    def test_unknown_commit_cannot_strand_a_buffered_key_or_report_saved(self):
        class Unknown(sqlite3.Connection):
            def commit(inner):
                saved=inner.execute('SELECT SUM(saved) FROM items').fetchone()[0]
                super().commit()
                if saved:raise sqlite3.OperationalError('PRIVATE_AFTER_COMMIT_DETAILS')
        details={}
        frames=[]
        result,_=self.exercise(delay=True,writer_kind=Unknown,details=details,captures=frames,
            keys=[curses.KEY_RIGHT,ord('s'),curses.KEY_DOWN,ord('q')])
        self.assertTrue(details['failure_shown'])
        self.assertEqual(result[0][1],1)  # The disk outcome is unknown to the UI, not a failed save.
        text='\n'.join(''.join(ch for ch,_ in row) for frame in frames for row in frame)
        self.assertNotIn('Saved.',text)
        self.assertNotIn('PRIVATE_',text)

    def test_pending_and_drain_states_fit_the_minimum_supported_width(self):
        frames=[]
        self.exercise(delay=True,captures=frames,width=96)
        statuses=[''.join(ch for ch,_ in frame[-2]) for frame in frames]
        self.assertTrue(any('Writing changes' in line for line in statuses))
        self.assertTrue(any('Finishing saved changes before exit' in line for line in statuses))


class FrameTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory(prefix='signal-dash-owned-write-frames-')
        self.addCleanup(directory.cleanup)
        self.path=Path(directory.name)/'owned.sqlite3'
        self.lease=CacheLease(self.path).__enter__()
        self.addCleanup(self.lease.__exit__)
        self.connection=dashboard.open_cache(self.path)
        self.addCleanup(self.connection.close)
        # Exercise the compatibility path even when this Python can safely use WAL.
        self.connection.execute('PRAGMA journal_mode=DELETE').close()
        self.sources=[{'id':'a','title':'Owned','type':'rss','url':'https://www.reddit.com/r/owned/.rss',
                       'exclude_title_terms':'["noise"]'}]
        dashboard.cache_items(self.connection,'a',[post('First',author='person'),post('noise',author='person')],30)
        self.bodies=BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.store=dashboard.make_queue_store(self.connection,self.sources,self.bodies)
        self.addCleanup(self.store.close)
        self.catalog=cache_jobs.Catalog.freeze(self.sources,self.store.settings,dashboard.filter_values)
        helpers=cache_jobs.Helpers(dashboard.commit_source_refresh,dashboard.SourceRefresh,
                                  dashboard.record_source_error,dashboard.load_source_state)
        self.writes=ui_writes.Writes(self.path,self.catalog,helpers,self.store,self.sources,
                                    cache_jobs.View(False,0),pin=self.lease.pin())
        self.addCleanup(lambda:self.assertTrue(self.writes.close(2)))
        self.addCleanup(dashboard.clear_content_caches)
        self.events()
        with self.writes.frame() as frame:self.assertTrue(frame.ready)

    def events(self):
        events=[]
        deadline=time.monotonic()+3
        while self.writes.pending and time.monotonic()<deadline:
            events.extend(self.writes.poll())
            if self.writes.pending:self.writes.wait(.002)
        self.assertFalse(self.writes.pending,'owned writes did not complete')
        return events

    def first(self):
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready)
            return self.store.rows(source_id='a')[0]

    def test_main_reads_fail_fast_during_an_owned_exclusive_lock_then_recover(self):
        with closing(sqlite3.connect(self.path,timeout=.01)) as blocker:
            blocker.execute('BEGIN EXCLUSIVE').close()
            started=time.monotonic()
            with self.writes.frame() as frame:self.assertFalse(frame.ready)
            self.assertLess(time.monotonic()-started,.2,'main input inherited the five-second busy timeout')
            self.assertFalse(self.connection.in_transaction)
            self.assertFalse(self.writes.fatal)
            blocker.rollback()
        with self.writes.frame() as frame:self.assertTrue(frame.ready)
        self.assertFalse(self.connection.in_transaction)

    def test_flags_publish_only_in_a_matching_frame_and_do_not_rebuild_health(self):
        item=self.first()
        command=flag_writes.freeze('a',item,'saved',True,dashboard.item_id)
        self.assertTrue(self.writes.submit(command))
        events=self.events()
        self.assertTrue(events[0].accepted)
        self.assertEqual(item['_saved'],'0','commit receipt alone cannot mutate an old UI row')
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready and frame.changed)
            self.assertFalse(frame.content or frame.health)
            self.assertEqual(self.store.rows(source_id='a')[0]['_saved'],'1')
            self.assertEqual(self.store.counts(),self.store._count_values())

    def test_filter_change_recounts_off_thread_without_moving_sources_or_flags(self):
        before=self.connection.execute('SELECT item_id,read,saved,hidden FROM items').fetchall()
        self.writes.want(True,0)
        self.events()
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready and frame.changed)
            self.assertEqual(len(self.store.rows(source_id='a')),2)
            self.assertEqual(self.store.counts(),self.store._count_values())
        self.assertEqual(self.connection.execute('SELECT item_id,read,saved,hidden FROM items').fetchall(),before)
        self.writes.want(False,0)
        self.events()
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready)
            self.assertEqual(len(self.store.rows(source_id='a')),1)

    def test_author_panel_uses_committed_epoch_not_readonly_connection_counter(self):
        item=self.first()
        panel=AuthorPanel(self.sources[0],'person',('items','post',0,-1),item)
        revision=self.connection.total_changes
        with self.writes.frame():panel.refresh(self.connection,self.sources[0],revision=self.store.generation)
        self.assertEqual(panel.choices[0].action,'mute')
        self.assertTrue(self.writes.submit(cache_jobs.Author('a','person',True)))
        self.assertTrue(self.events()[0].accepted)
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready and frame.changed)
            panel.refresh(self.connection,self.sources[0],revision=self.store.generation)
            self.assertEqual(panel.choices[0].action,'unmute')
            self.assertEqual(self.store.counts(),self.store._count_values())
        self.assertEqual(self.connection.total_changes,revision)

    def test_hide_and_receipt_undo_keep_exact_identity_and_counts(self):
        item=self.first()
        hidden=flag_writes.freeze('a',item,'hidden',True,dashboard.item_id)
        self.assertTrue(self.writes.submit(hidden))
        effect=self.events()[0].effect
        self.assertEqual(effect.targets,(('a',item['_item_id']),))
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready)
            self.assertEqual(len(self.store.rows(source_id='a')),0)
        self.assertTrue(self.writes.submit(cache_jobs.Undo(effect.targets)))
        restored=self.events()[0]
        self.assertTrue(restored.accepted)
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready)
            self.assertEqual(self.store.rows(source_id='a')[0]['_item_id'],item['_item_id'])
            self.assertEqual(self.store.counts(),self.store._count_values())

    def test_refresh_then_failure_publish_health_and_keep_original_bodies_and_preferences(self):
        source=self.sources[0]
        update=dashboard.SourceRefresh(dashboard.prepare_cache_items('a',[post('First',body='OWN_NEW_END')]))
        self.assertTrue(self.writes.submit(cache_jobs.Refresh.freeze('a',update),user=False))
        self.assertTrue(self.events()[0].accepted)
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready and frame.content and frame.health)
            self.assertEqual(dashboard.item_body(self.store.rows(source_id='a')[0]),'OWN_NEW_END')
        before=self.connection.execute('SELECT data,read,saved,hidden FROM items').fetchall()
        self.assertTrue(self.writes.submit(cache_jobs.Failure('a','Owned source unavailable','owned'),user=False))
        self.events()
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready and frame.health)
            self.assertFalse(frame.content or frame.changed)
            self.assertEqual(source['_error'],'Owned source unavailable')
            self.assertEqual(source['_failures'],'1')
        self.assertEqual(self.connection.execute('SELECT data,read,saved,hidden FROM items').fetchall(),before)


if __name__=='__main__':unittest.main()
