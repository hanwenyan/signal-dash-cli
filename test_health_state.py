"""Unknown refresh timestamps cannot crash the UI or imply healthy collection."""
import contextlib
import curses
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard
import source_groups
from item_store import BodyStore
from test_dashboard import GridWindow


NOW=1791676800


def source(value,**extra):
    return {'id':'ai','title':'AI fixture','type':'rss','url':'https://fixture.invalid/ai',
            'group':'AI labs & APIs','refresh_minutes':'15','_refreshed_at':value,
            '_checked_at':str(NOW-5),'_item_count':'1','_items':[],**extra}


class RefreshHealthStateTests(unittest.TestCase):
    def test_invalid_and_future_success_times_are_unknown_not_ok_or_exceptions(self):
        for value in ('not-a-number','nan','inf','-inf','1e100','-1',str(NOW+1)):
            with self.subTest(value=value):
                self.assertEqual(dashboard.source_health_status(source(value),NOW),'UNKNOWN')

    def test_missing_zero_and_valid_success_times_keep_existing_states(self):
        for value,state in (('','NEVER'),('0','NEVER'),(None,'NEVER'),(str(NOW),'OK'),
                            (str(NOW-2700),'OK'),(str(NOW-2701),'OVERDUE')):
            with self.subTest(value=value):
                self.assertEqual(dashboard.source_health_status(source(value),NOW),state)

    def test_active_failure_and_local_state_precedence_is_unchanged(self):
        for extra,state in (({'_refreshing':'1'},'UPDATING'),({'_refresh_queued':'1'},'QUEUED'),
                            ({'_error':'Controlled failure'},'ERROR'),({'type':'local'},'LOCAL')):
            with self.subTest(state=state):
                self.assertEqual(dashboard.source_health_status(source('invalid',**extra),NOW),state)

    def test_diagnostic_explains_unknown_clock_without_inventing_publication_or_network_error(self):
        for value in ('invalid','nan',str(NOW+3600)):
            with self.subTest(value=value):
                row=dashboard.source_health_item(source(value,_newest_at=str(NOW-86400)),NOW)
                body=dashboard.html_to_text(row['body'])
                self.assertEqual(row['title'],'UNKNOWN · AI fixture')
                self.assertEqual(row['_health_age'],'1d')
                self.assertIn('Refresh time is invalid or ahead of the current clock',body)
                self.assertIn('r retries this source',body)
                self.assertNotIn('Last error:',body)
                self.assertNotIn('published',row)

    def test_draw_keeps_unknown_warning_visible_for_collapsed_groups_and_image_status(self):
        for width in (96,180):
            for value in ('invalid','nan',str(NOW+3600)):
                with self.subTest(width=width,value=value):
                    row=source(value,_items=[{'title':'Owned AI note','body':'OWN_BODY_END','_read':'0'}])
                    sources=[row]
                    dashboard.add_combined_views(sources)
                    sidebar=source_groups.Sidebar(sources)
                    selected=sidebar.views['ai-updates']
                    grid=GridWindow(width,24)
                    with mock.patch.object(dashboard.time,'time',return_value=NOW), \
                         mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True):
                        dashboard.draw(grid,sources,selected,sources[selected]['_items'],0,0,
                                       'Loading image in the background…','items','post',[],sidebar=sidebar)
                    text='\n'.join(grid.line(index) for index in range(24))
                    self.assertIn('~ AI updates',text)
                    self.assertIn('1 source warning',grid.line(22))
                    self.assertIn('i Health',grid.line(22))
                    self.assertIn('Loading image',grid.line(22))
        dashboard.clear_content_caches()

    def test_invalid_persisted_health_survives_inspection_without_changing_story_flags(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as cache:
            dashboard.cache_items(cache,'ai',[{'title':'Owned note','body':'OWN_END','published':'2026-10-10'}])
            with cache: cache.execute("UPDATE source_state SET refreshed_at='bad timestamp' WHERE source_id='ai'")
            before=cache.execute('SELECT * FROM items').fetchall()
            row=source('')
            row['_items']=dashboard.cached_items(cache,'ai')
            dashboard.load_source_state(cache,row)
            health=dashboard.source_health_item(row,NOW)
            self.assertTrue(health['title'].startswith('UNKNOWN'))
            self.assertEqual(cache.execute('SELECT * FROM items').fetchall(),before)

    def test_unknown_reason_and_retry_are_visible_on_the_first_diagnostic_page(self):
        for width in (96,180):
            with self.subTest(width=width):
                sources=[source('nan',_newest_at=str(NOW-86400))]
                with mock.patch.object(dashboard.time,'time',return_value=NOW), \
                     mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True):
                    dashboard.add_combined_views(sources)
                    sidebar=source_groups.Sidebar(sources)
                    selected=sidebar.views['health']
                    grid=GridWindow(width,24)
                    dashboard.draw(grid,sources,selected,sources[selected]['_items'],0,0,
                                   'Owned diagnostics','items','post',[],sidebar=sidebar)
                left=dashboard.pane_layout(width)[1]+2
                text=' '.join(' '.join(grid.line(row)[left:] for row in range(2,22)).split())
                self.assertIn('Refresh time is invalid',text)
                self.assertIn('check the clock',text)
                self.assertIn('r retries this source',text)
        dashboard.clear_content_caches()


class RefreshHealthControllerTests(unittest.TestCase):
    def test_new_ai_and_finance_updates_change_badges_without_interrupting_another_source(self):
        frames,workers=[],[]
        sources=[{'id':identity,'title':identity,'type':'rss','url':f'https://fixture.invalid/{identity}',
                  'group':group} for identity,group in
                 (('reddit',''),('ai','AI labs & APIs'),('finance','Business & finance'))]
        updates={identity:dashboard.SourceRefresh(dashboard.prepare_cache_items(identity,[
                    {'title':f'New {identity} update','body':f'NEW_{identity}_OWN_END',
                     'url':f'https://fixture.invalid/{identity}/new','published':'2026-10-11'}]))
                 for identity in ('ai','finance')}
        state={'released':False,'ready':False,'source':'','focus':''}
        original_draw,original_worker,original_schedule=dashboard.draw,dashboard.BackgroundWorker,dashboard.RefreshSchedule
        def draw(*args,**kwargs):
            result=original_draw(*args,**kwargs)
            current=args[1][args[2]]
            state.update(source=current['id'],focus=args[7])
            badges={row['view']:row['_items'].unread_count for row in args[1]
                    if row.get('view') in source_groups.UPDATE_VIEWS}
            frames.append((current['id'],args[7],args[3][args[4]].get('title','') if args[3] else '',badges))
            state['ready']=badges=={'ai-updates':2,'finance-updates':2} and current['id']=='reddit'
            return result
        def worker(*args,**kwargs):
            owner=original_worker(*args,**kwargs)
            workers.append(owner)
            if kwargs.get('concurrency')==3:
                poll=owner.poll
                def release(limit=None):
                    if not state['released'] and state['source']=='reddit' and state['focus']=='preview':
                        state['released']=True
                        return [dashboard.WorkResult(('refresh',identity),update,'') for identity,update in updates.items()]
                    return poll(limit=limit)
                owner.poll=release
            return owner
        def no_due(*args,**kwargs):
            result=original_schedule(*args,**kwargs)
            result.next_due=dict.fromkeys(result.next_due,float('inf'))
            return result
        class Window(GridWindow):
            reads=0
            def timeout(self,*args): pass
            def keypad(self,*args): pass
            def clearok(self,*args): pass
            def getch(self):
                self.reads+=1
                if self.reads>200: raise AssertionError('nonselected update did not become visible')
                return keys.pop(0) if keys else ord('q') if state['ready'] else -1
        with tempfile.TemporaryDirectory() as directory, \
             contextlib.closing(dashboard.open_cache(Path(directory)/'owned.sqlite3')) as cache, \
             contextlib.closing(BodyStore(cache)) as bodies,contextlib.ExitStack() as patches:
            for row in sources:
                dashboard.cache_items(cache,row['id'],[{'title':f'Old {row["id"]} note','body':f'OLD_{row["id"]}_OWN_END',
                    'url':f'https://fixture.invalid/{row["id"]}/old','published':'2026-10-11'}],retain_days=30)
                dashboard.load_source_state(cache,row)
            with cache: cache.execute("UPDATE items SET read=1 WHERE source_id='reddit'")
            with contextlib.closing(dashboard.make_queue_store(cache,sources,bodies)) as store:
                store.tick(NOW)
                for row in sources:
                    row['_items']=store.rows(source_id=row['id'],raw=True)
                    row['_display_items']=store.rows(source_id=row['id'])
                dashboard.add_combined_views(sources,store)
                sidebar=source_groups.Sidebar(sources)
                position=next(index for index,row in enumerate(sidebar.window(sidebar.views['today'],20))
                              if row.index==sidebar.indices['reddit'])
                keys=list(f'\x1b[<0;9;{position+3}M\x1b[C\x1b[C'.encode())
                for name in ('clear_terminal_graphics','set_terminal_mouse'):
                    patches.enter_context(mock.patch.object(dashboard,name))
                patches.enter_context(mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('network')))
                patches.enter_context(mock.patch.object(dashboard,'draw',side_effect=draw))
                patches.enter_context(mock.patch.object(dashboard,'BackgroundWorker',side_effect=worker))
                patches.enter_context(mock.patch.object(dashboard,'RefreshSchedule',side_effect=no_due))
                patches.enter_context(mock.patch.object(dashboard.time,'time',return_value=NOW))
                patches.enter_context(mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True))
                dashboard._run_ui(Window(180,24),sources,cache,'Owned update visibility',bodies,store,sidebar=sidebar)
                self.assertEqual(store.counts(),store._count_values())
                self.assertEqual(cache.execute("SELECT count(*) FROM items WHERE source_id IN ('ai','finance') AND read=0").fetchone()[0],4)
                self.assertEqual(bodies.cache_stats()['misses'],1)
        self.assertTrue(state['released'])
        self.assertEqual(frames[-1],('reddit','preview','Old reddit note',{'ai-updates':2,'finance-updates':2}))
        for owner in workers:
            self.assertTrue(owner.closed)
            for thread in owner.threads:
                thread.join(1)
                self.assertFalse(thread.is_alive())
        dashboard.clear_content_caches()

    def test_health_return_and_quit_work_with_corrupt_timestamp_and_owned_workers_close(self):
        keys=list(b'iiq')
        frames,workers=[],[]
        class Window(GridWindow):
            def timeout(self,*args): pass
            def keypad(self,*args): pass
            def clearok(self,*args): pass
            def getch(self): return keys.pop(0) if keys else ord('q')
        original_draw,original_worker,original_schedule=dashboard.draw,dashboard.BackgroundWorker,dashboard.RefreshSchedule
        def draw(*args,**kwargs):
            result=original_draw(*args,**kwargs)
            frames.append('\n'.join(args[0].line(index) for index in range(24)))
            return result
        def worker(*args,**kwargs):
            result=original_worker(*args,**kwargs)
            workers.append(result)
            return result
        def no_due(*args,**kwargs):
            result=original_schedule(*args,**kwargs)
            result.next_due=dict.fromkeys(result.next_due,float('inf'))
            return result
        with tempfile.TemporaryDirectory() as directory, \
             contextlib.closing(dashboard.open_cache(Path(directory)/'owned.sqlite3')) as cache, \
             contextlib.closing(BodyStore(cache)) as bodies,contextlib.ExitStack() as patches:
            dashboard.cache_items(cache,'ai',[{'title':'Owned note','body':'OWN_END','published':'2026-10-11'}])
            with cache: cache.execute("UPDATE source_state SET refreshed_at='invalid' WHERE source_id='ai'")
            before=cache.execute('SELECT * FROM items').fetchall()
            sources=[source('')]
            dashboard.load_source_state(cache,sources[0])
            with contextlib.closing(dashboard.make_queue_store(cache,sources,bodies)) as store:
                store.tick(NOW)
                sources[0]['_items']=store.rows(source_id='ai',raw=True)
                sources[0]['_display_items']=store.rows(source_id='ai')
                dashboard.add_combined_views(sources,store)
                for name in ('clear_terminal_graphics','set_terminal_mouse'):
                    patches.enter_context(mock.patch.object(dashboard,name))
                patches.enter_context(mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('network')))
                patches.enter_context(mock.patch.object(dashboard,'draw',side_effect=draw))
                patches.enter_context(mock.patch.object(dashboard,'BackgroundWorker',side_effect=worker))
                patches.enter_context(mock.patch.object(dashboard,'RefreshSchedule',side_effect=no_due))
                patches.enter_context(mock.patch.object(dashboard.time,'time',return_value=NOW))
                patches.enter_context(mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True))
                dashboard._run_ui(Window(180,24),sources,cache,'Owned health check',bodies,store)
                self.assertEqual(cache.execute('SELECT * FROM items').fetchall(),before)
        self.assertTrue(any('UNKNOWN' in frame for frame in frames))
        self.assertIn('Owned note',frames[-1])
        for owner in workers:
            self.assertTrue(owner.closed)
            for thread in owner.threads:
                thread.join(1)
                self.assertFalse(thread.is_alive())
        dashboard.clear_content_caches()


if __name__=='__main__': unittest.main()
