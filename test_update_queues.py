"""Unread topic shortcuts must reduce noise without changing feeds or item state."""
import contextlib
import curses
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore, item_body
import source_groups
import queue_search
from test_dashboard import GridWindow, TerminalHarness


NOW=1791676800
AI='ai-updates'
FINANCE='finance-updates'


def configured():
    return [
        {'id':'reddit','title':'r/accelerate','type':'json','group':''},
        {'id':'ai','title':'AI lab','type':'json','group':'AI labs & APIs','exclude_title_terms':'["noise"]'},
        {'id':'ai-other','title':'Other AI lab','type':'json','group':'AI labs & APIs'},
        {'id':'finance','title':'Finance','type':'json','group':'Business & finance'},
        {'id':'expert','title':'Expert','type':'json','group':'Workflows & ideas'},
    ]


def post(title,*,url='',published='2026-10-11T00:00:00Z'):
    return {'title':title,'body':title+'_OWN_BODY_END','url':url,'published':published}


class UpdateQueueTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache=dashboard.open_cache(Path(self.directory.name)/'cache.sqlite3')
        self.addCleanup(self.cache.close)
        self.bodies=BodyStore(self.cache)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources=configured()
        rows={
            'reddit':[post(f'Meme {index}',url=f'https://fixture.invalid/meme-{index}') for index in range(100)],
            'ai':[post('MODEL_RELEASE',url='https://fixture.invalid/release',published='2026-10-01'),
                  post('READ_AI'),post('noise AI'),post('saved noise AI')],
            'ai-other':[post('OTHER_OWN_RELEASE',url='https://fixture.invalid/release',published='2026-10-02')],
            'finance':[post('EARNINGS',published=''),post('READ_FINANCE')],
            'expert':[post('WORKFLOW_TIP')],
        }
        for identity,items in rows.items(): dashboard.cache_items(self.cache,identity,items)
        with self.cache:
            self.cache.execute("UPDATE items SET read=1 WHERE source_id IN ('ai','finance') AND position=1")
            self.cache.execute("UPDATE items SET saved=1 WHERE source_id='ai' AND position=3")
        self.store=dashboard.make_queue_store(self.cache,self.sources,self.bodies)
        self.addCleanup(self.store.close)
        self.store.tick(NOW)
        self.before=self.originals()

    def originals(self):
        return self.cache.execute('SELECT source_id,item_id,data,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall()

    def change(self,row,flag,value):
        snapshot=self.store.flag_snapshot(row)
        dashboard.set_item_flag(self.cache,'virtual',row,flag,value)
        self.store.flags_changed(snapshot,flag=flag)

    def oracle(self,view):
        physical=[{**source,'_items':dashboard.cached_items(self.cache,source['id'])} for source in self.sources if source['type']!='combined']
        for source in physical: dashboard.apply_source_filters(source)
        return dashboard.view_items(view,physical,now=NOW,include_filtered=self.store.include_filtered)

    def assert_oracle(self,view):
        actual=self.store.rows(view=view)
        expected=self.oracle(view)
        self.assertEqual([row['title'] for row in actual],[row['title'] for row in expected])
        self.assertEqual((len(actual),actual.unread_count),(len(expected),len(expected)))
        self.assertEqual(self.store.counts(),self.store._count_values())

    def test_topic_shortcuts_exclude_noise_and_read_items_but_keep_old_and_undated_updates(self):
        self.assert_oracle(AI)
        self.assert_oracle(FINANCE)
        self.assertEqual([row['title'] for row in self.store.rows(view=AI)],['saved noise AI','OTHER_OWN_RELEASE'])
        self.assertEqual([row['title'] for row in self.store.rows(view=FINANCE)],['EARNINGS'])
        self.assertEqual(self.originals(),self.before)
        self.assertEqual(self.bodies.cache_stats()['misses'],0)

    def test_badges_reuse_existing_topic_unread_counts_without_another_archive_pass(self):
        physical,combined=self.store.counts()
        self.assertEqual(combined[AI],(2,2))
        self.assertEqual(combined[FINANCE],(1,1))
        sql=[]
        self.cache.set_trace_callback(sql.append)
        try:
            for _ in range(30):
                self.assertEqual(len(self.store.rows(view=AI)),2)
                self.assertEqual(self.store.rows(view=FINANCE).unread_count,1)
        finally: self.cache.set_trace_callback(None)
        self.assertEqual(sql,[])

    def test_reading_removes_only_scoped_unread_group_and_does_not_retain_stale_pages(self):
        rows=self.store.rows(view=AI)
        item=next(row for row in rows if row['title']=='OTHER_OWN_RELEASE')
        before=[member['_source_id'] for member in item['_group_items']]
        self.assertEqual(set(before),{'ai','ai-other'})
        self.change(item,'read',True)
        self.assertNotIn('OTHER_OWN_RELEASE',[row['title'] for row in rows])
        self.assert_oracle(AI)
        self.assertEqual(item_body(item),'OTHER_OWN_RELEASE_OWN_BODY_END')
        self.assertEqual(len(self.store.rows(source_id='reddit')),100)

    def test_saved_filter_exceptions_filter_toggle_hide_and_unread_match_the_list_path(self):
        self.store.set_include_filtered(True)
        self.assert_oracle(AI)
        self.assertIn('noise AI',[row['title'] for row in self.store.rows(view=AI)])
        self.store.set_include_filtered(False)
        saved=next(row for row in self.store.rows(view=AI) if row['title']=='saved noise AI')
        self.change(saved,'saved',False)
        self.assertNotIn('saved noise AI',[row['title'] for row in self.store.rows(view=AI)])
        item=self.store.rows(view=FINANCE)[0]
        self.change(item,'hidden',True)
        self.assert_oracle(FINANCE)
        self.assertEqual(len(self.store.rows(view=FINANCE)),0)

    def test_existing_today_unread_sources_and_topics_are_not_redefined(self):
        for view in ('today','unread','saved','topic:ai labs & apis','topic:business & finance'):
            self.assertEqual([row['title'] for row in self.store.rows(view=view)],
                             [row['title'] for row in self.oracle(view)])
        self.assertEqual(len(self.store.rows(source_id='reddit')),100)
        self.assertIn('WORKFLOW_TIP',[row['title'] for row in self.store.rows(view='unread')])

    def test_sidebar_shows_only_applicable_queues_and_scoped_refresh_members(self):
        dashboard.add_combined_views(self.sources,self.store)
        sidebar=source_groups.Sidebar(self.sources)
        labels=[row.label for row in sidebar.rows()]
        self.assertLess(labels.index('AI updates'),labels.index('COLLECTIONS'))
        self.assertLess(labels.index('Finance updates'),labels.index('COLLECTIONS'))
        for view,expected in ((AI,{'finance','ai','ai-other'}),(FINANCE,{'finance','ai','ai-other'})):
            source=self.sources[sidebar.views[view]]
            self.assertEqual({row['id'] for row in source_groups.refresh_members(source,self.sources)},expected)
            self.assertEqual(source_groups.scope_label(source),'ALL UNREAD')
        local=[{'id':'local','type':'local','title':'Local','group':'','_items':[]}]
        dashboard.add_combined_views(local)
        self.assertNotIn(AI,source_groups.Sidebar(local).views)
        self.assertNotIn(FINANCE,source_groups.Sidebar(local).views)

    def test_virtual_view_ids_do_not_shadow_real_sources(self):
        self.sources[0]['id']='__ai-updates__'
        dashboard.add_combined_views(self.sources)
        self.assertEqual(len(self.sources),len({source['id'] for source in self.sources}))

    def test_refresh_deltas_update_shortcut_counts_and_pages_without_recounting_other_sources(self):
        rows=self.store.rows(view=FINANCE)
        self.assertEqual(rows[0]['title'],'EARNINGS')
        prepared=dashboard.prepare_cache_items('finance',[post('NEW_EARNINGS',published='2026-10-12')])
        snapshot=self.store.source_snapshot('finance',prepared)
        self.assertIsNotNone(snapshot)
        dashboard.cache_items(self.cache,'finance',prepared,retain_days=30)
        self.store.source_changed(snapshot)
        self.assert_oracle(FINANCE)
        self.assertEqual([row['title'] for row in rows],['NEW_EARNINGS','EARNINGS'])
        self.assertEqual(self.store.counts()[1][FINANCE],(2,2))
        self.assertEqual(self.bodies.cache_stats()['misses'],0)
        self.assertEqual(len(self.store.rows(source_id='reddit')),100)

    def test_list_only_read_updates_remove_members_and_auto_read_keeps_next_index(self):
        physical=[{**source,'_items':dashboard.cached_items(self.cache,source['id'])} for source in self.sources]
        for source in physical: dashboard.apply_source_filters(source)
        dashboard.add_combined_views(physical)
        source=next(row for row in physical if row.get('view')==AI)
        item=source['_items'][0]
        next_index=dashboard.mark_item_read_on_leave(self.cache,source,item,0,1)
        self.assertEqual(next_index,0)
        dashboard.refresh_read_views(physical)
        self.assertNotIn(item['_item_id'],[row['_item_id'] for row in source['_items']])

    def test_complete_body_search_is_scoped_and_read_matches_leave_the_search_snapshot(self):
        search=queue_search.QueueSearch(extract_text=dashboard.search_body_text,
                                       deduplicate=dashboard.deduplicate_items,worker_factory=dashboard.BackgroundWorker)
        self.addCleanup(search.close)
        rows=self.store.rows(view=AI)
        search.update(rows,'OTHER_OWN_RELEASE_OWN_BODY_END')
        deadline=time.monotonic()+3
        while search.pending and time.monotonic()<deadline:
            search.update(rows,'OTHER_OWN_RELEASE_OWN_BODY_END')
            time.sleep(.005)
        self.assertFalse(search.pending)
        self.assertFalse(search.error)
        self.assertEqual([row['title'] for row in search.items],['OTHER_OWN_RELEASE'])
        item=search.items[0]
        self.assertEqual(item_body(item),'OTHER_OWN_RELEASE_OWN_BODY_END')
        self.change(item,'read',True)
        search.flags_changed(item,'read',True)
        self.assertEqual(len(search.items),0)
        self.assertEqual([row['title'] for row in rows],['saved noise AI'])

    def test_empty_state_says_cached_unread_without_claiming_complete_coverage(self):
        item=self.store.rows(view=FINANCE)[0]
        self.change(item,'read',True)
        dashboard.add_combined_views(self.sources,self.store)
        sidebar=source_groups.Sidebar(self.sources)
        selected=sidebar.views[FINANCE]
        grid=GridWindow(180,24)
        with mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True):
            dashboard.draw(grid,self.sources,selected,self.sources[selected]['_items'],0,0,'Fixture','items','post',[],sidebar=sidebar)
        edge=dashboard.pane_layout(180)[1]+2
        text=' '.join(' '.join(grid.line(row)[edge:] for row in range(2,24)).split())
        self.assertIn('No unread cached updates',text)
        self.assertIn('not a complete-coverage guarantee',text)


class UpdateQueueTerminalTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='posix','requires an owned PTY')
    def test_owned_queue_navigation_auto_read_and_finance_source_scope(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-update-input-') as directory:
            root=Path(directory)
            config,record,cache=root/'config.toml',root/'state.json',root/'cache.sqlite3'
            datasets={'reddit':[post(f'Meme {index}') for index in range(100)],
                      'ai':[post('NEW_MODEL_ONE',published='2026-10-02'),post('NEW_MODEL_TWO',published='2026-10-01')],
                      'finance':[post('EARNINGS_NOTICE',published='')]}
            blocks=[]
            for identity,rows in datasets.items():
                group={'reddit':'','ai':'AI labs & APIs','finance':'Business & finance'}[identity]
                blocks.append(f'[[sources]]\nunread_days=0\nid={json.dumps(identity)}\ntitle={json.dumps(identity)}\ntype="rss"\n'
                              f'url="https://fixture.invalid/{identity}"\ngroup={json.dumps(group)}\n')
            config.write_text('\n'.join(blocks))
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                for source in dashboard.load_sources(config):
                    key=dashboard.source_request_key(source)
                    dashboard.cache_items(connection,source['id'],datasets[source['id']],
                                          http_state=dashboard.SourceRefresh(datasets[source['id']],key,attempt_key=key))
            bootstrap=f'''
import json
from pathlib import Path
import dashboard
draw=dashboard.draw
def tracked(*args,**kwargs):
    result=draw(*args,**kwargs)
    source=args[1][args[2]]
    item=args[3][args[4]] if args[3] else {{}}
    state={{'view':source.get('view',''),'title':item.get('title',''),'index':args[4],
           'items':len(args[3]),'focus':args[7]}}
    target=Path({str(record)!r})
    temporary=target.with_suffix('.tmp')
    temporary.write_text(json.dumps(state))
    temporary.replace(target)
    return result
dashboard.draw=tracked
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network'))
dashboard.source_refresh=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('collection not due'))
dashboard.main()
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                def await_state(predicate):
                    deadline=time.monotonic()+4
                    value={}
                    while time.monotonic()<deadline:
                        if record.exists():
                            value=json.loads(record.read_text())
                            if predicate(value): return value
                        self.assertIsNone(terminal.wait(timeout=.05),'reader exited before expected queue state')
                    self.fail(f'update queue state missing: {value}')
                try: terminal.read_until(b'SOURCES')
                except AssertionError as error:
                    self.fail(f'{error}; exit={terminal.process.poll()}; tail={bytes(terminal.output[-1400:])!r}')
                terminal.select_source('__ai-updates__')
                await_state(lambda row: row['view']==AI and row['items']==2)
                terminal.write(b'\x1b[Cj')
                state=await_state(lambda row: row['title']=='NEW_MODEL_TWO' and row['items']==1)
                self.assertEqual(state['index'],0)
                terminal.write(b'\x1b[D\x1b[B')
                state=await_state(lambda row: row['view']==FINANCE and row['title']=='EARNINGS_NOTICE')
                self.assertEqual(state['items'],1)
                terminal.write(b'q')
                self.assertEqual(terminal.wait(),0)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM items WHERE source_id='reddit'").fetchone()[0],100)
                self.assertEqual(connection.execute("SELECT count(*) FROM items WHERE source_id='ai' AND read=1").fetchone()[0],1)
                self.assertEqual(connection.execute("SELECT read,saved,hidden FROM items WHERE source_id='finance'").fetchone(),(0,0,0))


if __name__=='__main__':
    unittest.main()
