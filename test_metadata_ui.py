"""Delayed metadata through the real controller; no native UI or live sources."""
from collections import deque
from contextlib import ExitStack, closing
import curses
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

import cache_jobs
from cache_lease import CacheLease
import dashboard
from item_store import BodyStore
import metadata_pages
from test_dashboard import GridWindow
import ui_writes


def post(index, source='a'):
    return {'title':f'{source} {index:03}', 'url':f'https://fixture.invalid/{source}/{index}',
            'body':f'OWN_{source}_{index:03}_COMPLETE_END'}


class MetadataUITests(unittest.TestCase):
    def exercise(self, script, *, hold=lambda job:False, fail=False, writer_kind=None, on_open=None, details=None):
        entered, released=threading.Event(),threading.Event()
        state={'loading':False,'error':'','index':0,'source':'','title':'','text':'','step':0}
        readers,workers,frames,keys=[],[],[],deque()
        owner=threading.get_ident()
        actual_pages,actual_worker=metadata_pages.Pages,dashboard.BackgroundWorker
        actual_draw,actual_page=dashboard.draw,dashboard.queue_store.QueueStore.read_page

        def reader(*args,**kwargs):
            value=None
            def prepare(connection,job):
                if fail and not released.is_set():raise ValueError('PRIVATE_METADATA_ERROR')
                if hold(job):
                    entered.set()
                    while not released.wait(.005):job.check()
                return value._read(connection,job)
            value=actual_pages(*args,prepare=prepare,**kwargs)
            readers.append(value)
            return value

        def page(*args):
            self.assertNotEqual(threading.get_ident(),owner,'cold metadata read on the UI thread')
            return actual_page(*args)

        def worker(*args,**kwargs):
            value=actual_worker(*args,**kwargs);workers.append(value);return value

        def draw(*args,**kwargs):
            result=actual_draw(*args,**kwargs)
            visible=args[3]
            state.update(loading=kwargs.get('metadata_pending',False),error=kwargs.get('metadata_error',''),
                         index=args[4],source=args[1][args[2]]['id'],
                         title=visible[args[4]].get('title','') if visible else '',focus=args[7],
                         layout_retained=args[13].key is not None)
            return result

        class Window(GridWindow):
            def keypad(self,*_):pass
            def timeout(self,*_):pass
            def clearok(self,*_):pass
            def refresh(inner):
                self.assertFalse(connection.in_transaction,'read frame survived terminal output')
                state['text']='\n'.join(inner.line(row) for row in range(inner.height))
                frames.append((dict(state),[row.copy() for row in inner.cells]))
                del frames[:-128]
            def getch(inner):
                self.assertFalse(connection.in_transaction,'read frame survived input')
                self.assertLess(time.monotonic(),deadline,repr(state))
                if not keys:
                    command=script(state,entered,released)
                    if isinstance(command,dashboard.MouseEvent):
                        button=64 if command.wheel<0 else 65 if command.wheel else 0
                        keys.extend(map(ord,f'\x1b[<{button};{command.x+1};{command.y+1}M'))
                    elif isinstance(command,(list,tuple)):keys.extend(command)
                    elif command is not None:keys.append(command)
                if keys:return keys.popleft()
                time.sleep(.001)
                return -1

        with tempfile.TemporaryDirectory(prefix='signal-dash-metadata-ui-') as directory, ExitStack() as stack:
            path=Path(directory)/'fixture.sqlite3'
            lease=stack.enter_context(CacheLease(path))
            connection=stack.enter_context(closing(dashboard.open_cache(path)))
            sources=[{'id':identity,'title':identity.upper(),'type':'rss','url':f'https://fixture.invalid/{identity}'}
                     for identity in ('a','b')]
            for source in sources:dashboard.cache_items(connection,source['id'],[post(i,source['id']) for i in range(140)],30)
            bodies=stack.enter_context(closing(BodyStore(connection)))
            store=stack.enter_context(closing(dashboard.make_queue_store(connection,sources,bodies)))
            for source in sources:
                source['_items']=store.rows(source_id=source['id'],raw=True)
                source['_display_items']=store.rows(source_id=source['id'])
            dashboard.add_combined_views(sources,store)
            # Start on A; retain every virtual view, including source health.
            sources.sort(key=lambda source:0 if source['id']=='a' else 1 if source['id']=='b' else 2)
            catalog=cache_jobs.Catalog.freeze(sources,store.settings,dashboard.filter_values)
            helpers=cache_jobs.Helpers(dashboard.commit_source_refresh,dashboard.SourceRefresh,
                                      dashboard.record_source_error,dashboard.load_source_state)
            connect=(lambda:sqlite3.connect(path,factory=writer_kind)) if writer_kind else None
            writes=ui_writes.Writes(path,catalog,helpers,store,sources,cache_jobs.View(False,0),pin=lease.pin(),connect=connect)
            stack.callback(writes.close,2)
            if on_open is not None:on_open(writes,stack)
            schedule=dashboard.RefreshSchedule(sources)
            schedule.submit_due=mock.Mock(return_value=0)
            schedule.request=mock.Mock(return_value=False)
            for name,value in (('RefreshSchedule',lambda *args,**kwargs:schedule),('BackgroundWorker',worker),
                               ('draw',draw),('clear_terminal_graphics',lambda:None),('InlineImage',mock.Mock),
                               ('fetch_url',mock.Mock(side_effect=AssertionError('live source forbidden')))):
                stack.enter_context(mock.patch.object(dashboard,name,value))
            stack.enter_context(mock.patch.object(metadata_pages,'Pages',reader))
            stack.enter_context(mock.patch.object(dashboard.queue_store.QueueStore,'read_page',page))
            for name in ('ACS_HLINE','ACS_VLINE'):stack.enter_context(mock.patch.object(curses,name,0,create=True))
            deadline=time.monotonic()+5
            try:dashboard._run_ui(Window(180,24),sources,connection,'Owned metadata fixture',bodies,store,writes=writes)
            finally:
                released.set()
                self.assertTrue(writes.close(2))
                for value in readers:self.assertTrue(value.close(2))
                for value in workers:
                    value.close()
                    for thread in value.threads:thread.join(2)
                dashboard.clear_content_caches()
            flags=connection.execute('SELECT source_id,position,read,saved,hidden FROM items ORDER BY source_id,position').fetchall()
            if details is not None:
                details['saved_ids']=connection.execute('SELECT source_id,item_id FROM items WHERE saved=1').fetchall()
            self.assertTrue(all(not value.thread.is_alive() for value in readers))
            self.assertTrue(all(not thread.is_alive() for value in workers for thread in value.threads))
        return flags,frames,readers

    def test_arrow_and_edge_navigation_and_quit_work_while_disk_read_is_held(self):
        def script(state,entered,released):
            if state['step']==0 and entered.is_set():
                state['step']=1
                return [curses.KEY_RIGHT,curses.KEY_DOWN,curses.KEY_DOWN,ord('G'),curses.KEY_UP,ord('q')]
        started=time.monotonic()
        flags,frames,readers=self.exercise(script,hold=lambda job:True)
        self.assertLess(time.monotonic()-started,1.5)
        self.assertTrue(any(frame['loading'] and frame['index']==138 for frame,_ in frames))
        self.assertTrue(all(not any(row[2:]) for row in flags),'loading placeholders marked read')
        self.assertEqual(readers[0].completed,0)

    def test_cold_destination_preserves_the_seen_auto_read_even_on_immediate_quit(self):
        def script(state,entered,released):
            if state['step']==0 and state['title']=='a 000':
                state['step']=1
                return [curses.KEY_RIGHT,ord('G')]
            if state['step']==1 and entered.is_set():
                state['step']=2
                return ord('q')
        flags,frames,_=self.exercise(script,hold=lambda job:job.selected>=64)
        read=[row[:2] for row in flags if row[2]]
        self.assertEqual(read,[('a',0)])
        self.assertTrue(any(frame['loading'] and frame['index']==139 for frame,_ in frames))

    def test_navigation_cancels_a_waiting_action_instead_of_retargeting_it(self):
        def script(state,entered,released):
            if state['step']==0 and entered.is_set():
                state['step']=1
                return [curses.KEY_RIGHT,ord('s'),curses.KEY_DOWN]
            if state['step']==1 and 'not applied' in state['text']:
                state['step']=2
                released.set()
            if state['step']==2 and state['title']=='a 001':
                state['step']=3
                return ord('q')
        flags,_,_=self.exercise(script,hold=lambda job:True)
        self.assertTrue(all(not row[3] for row in flags))

    def test_save_and_quit_wait_for_the_same_unknown_row_then_confirm_its_write(self):
        def script(state,entered,released):
            if state['step']==0 and entered.is_set():
                state['step']=1
                return [curses.KEY_RIGHT,ord('s'),ord('q')]
            if state['step']==1 and 'before exit' in state['text']:
                state['step']=2
                released.set()
        flags,frames,_=self.exercise(script,hold=lambda job:True)
        self.assertEqual([row[:2] for row in flags if row[3]],[('a',0)])
        self.assertTrue(any('Writing changes' in frame['text'] for frame,_ in frames))

    def test_second_quit_cancels_an_unsubmitted_action_without_waiting_for_metadata(self):
        def script(state,entered,released):
            if state['step']==0 and entered.is_set():
                state['step']=1
                return [curses.KEY_RIGHT,ord('s'),ord('q'),ord('q')]
        flags,_,_=self.exercise(script,hold=lambda job:True)
        self.assertTrue(all(not any(row[2:]) for row in flags))

    def test_held_source_cancels_and_cannot_replace_a_new_source(self):
        def script(state,entered,released):
            if state['step']==0 and entered.is_set():
                state['step']=1
                return curses.KEY_DOWN
            if state['step']==1 and state['title']=='b 000':
                state['step']=2
                return [curses.KEY_RIGHT,ord('s'),ord('q')]
        flags,frames,readers=self.exercise(script,hold=lambda job:job.source_id=='a')
        self.assertEqual([row[:2] for row in flags if row[3]],[('b',0)])
        self.assertFalse(any(frame['source']=='b' and frame['title'].startswith('a ') for frame,_ in frames))
        self.assertGreaterEqual(readers[0].cancelled,1)

    def test_ready_cold_item_can_be_saved_with_its_complete_own_body(self):
        def script(state,entered,released):
            if state['step']==0 and state['title']=='a 000':
                state['step']=1
                return [curses.KEY_RIGHT,ord('G')]
            if state['step']==1 and entered.is_set():released.set()
            if state['step']==1 and state['title']=='a 139':
                state['step']=2
                self.assertIn('OWN_a_139_COMPLETE_END',state['text'])
                return [ord('s'),ord('q')]
        flags,_,_=self.exercise(script,hold=lambda job:job.selected>=64)
        self.assertEqual([row[:2] for row in flags if row[3]],[('a',139)])

    def test_read_failure_is_sanitized_and_manual_retry_recovers(self):
        def script(state,entered,released):
            if state['step']==0 and state['error']:
                self.assertNotIn('PRIVATE_',state['text'])
                state['step']=1
                released.set()
                return ord('r')
            if state['step']==1 and state['title']=='a 000':return ord('q')
        _,frames,readers=self.exercise(script,fail=True)
        self.assertTrue(any(frame['error'] for frame,_ in frames))
        self.assertEqual(readers[0].failed,1)
        self.assertEqual(readers[0].completed,1)

    def test_quit_drains_an_accepted_background_commit_instead_of_interrupting_it(self):
        begun,released,finished=threading.Event(),threading.Event(),threading.Event()
        premature=[]
        owners=[]
        class Connection(sqlite3.Connection):
            def commit(inner):
                mark=inner.execute('SELECT revision FROM cache_write_epoch').fetchone()
                if mark and mark[0] and not begun.is_set():
                    begun.set()
                    if not released.wait(2):raise AssertionError('background commit did not receive post-quit input')
                super().commit()
                if begun.is_set():finished.set()
        def opened(writes,stack):
            owners.append(writes)
            close=writes.close
            def guarded(*args,**kwargs):
                if begun.is_set() and not finished.is_set():
                    premature.append(True)
                    released.set()
                return close(*args,**kwargs)
            stack.enter_context(mock.patch.object(writes,'close',guarded))
        def script(state,entered,release):
            if state['step']==0 and state['title']=='a 000':
                state['step']=1
                self.assertTrue(owners[0].submit(cache_jobs.Failure('a','Owned unavailable','fixture'),user=False))
            if state['step']==1 and begun.is_set():
                state['step']=2
                return ord('q')
            if state['step']==2:
                state['step']=3
                released.set()
                return 0
        try:self.exercise(script,writer_kind=Connection,on_open=opened)
        finally:released.set()
        self.assertFalse(premature,'quit interrupted an already accepted cache commit')
        self.assertTrue(finished.is_set())
        self.assertFalse(owners[0].fatal)

    def test_known_save_survives_a_body_refresh_while_the_replacement_page_is_held(self):
        owners=[]
        details={}
        def opened(writes,stack):owners.append(writes)
        def script(state,entered,released):
            if state['step']==0 and state['title']=='a 000':
                state['step']=1
                items=[post(index) for index in range(140)]
                items[0]['body']='OWN_FRESH_A_000_END'
                update=dashboard.SourceRefresh(dashboard.prepare_cache_items('a',items))
                self.assertTrue(owners[0].submit(cache_jobs.Refresh.freeze('a',update),user=False))
            if state['step']==1 and state['loading'] and entered.is_set():
                state['step']=2
                return [ord('s'),ord('q')]
        flags,_,_=self.exercise(script,on_open=opened,details=details,hold=lambda job:job.snapshot.mark.items_revision>0)
        self.assertEqual(details['saved_ids'],[('a',dashboard.item_id('a',post(0)))])
        self.assertTrue(all(not row[2] for row in flags),'an unseen refreshed body became read')

    def test_metadata_only_reload_hides_but_does_not_cancel_the_same_active_layout(self):
        owners=[]
        def opened(writes,stack):owners.append(writes)
        def script(state,entered,released):
            if state['step']==0 and state['title']=='a 000':
                state['step']=1
                writes=owners[0]
                with writes.frame() as frame:
                    self.assertTrue(frame.ready)
                    item=writes.store.rows(source_id='a')[0]
                    command=dashboard.flag_writes.freeze('a',item,'saved',True,dashboard.item_id)
                self.assertTrue(writes.submit(command))
            if state['step']==1 and state['loading'] and entered.is_set():
                self.assertTrue(state['layout_retained'],'metadata reload discarded the unchanged active body')
                state['step']=2
                released.set()
            if state['step']==2 and state['title']=='a 000':
                self.assertIn('OWN_a_000_COMPLETE_END',state['text'])
                return ord('q')
        flags,_,_=self.exercise(script,on_open=opened,hold=lambda job:job.snapshot.mark.items_revision>0)
        self.assertEqual([row[:2] for row in flags if row[3]],[('a',0)])


if __name__=='__main__':unittest.main()
