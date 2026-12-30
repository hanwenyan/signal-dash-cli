"""Cross-feed model hints: literal rules, independent membership and controls."""
from contextlib import closing,ExitStack
import curses
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import dashboard
import cache_jobs
from cache_lease import CacheLease
import flag_writes
from item_store import BodyStore,item_body
import model_signals
import source_groups
import ui_writes
import test_financial_signals as fixtures
from test_dashboard import GridWindow,TerminalHarness


AI='ai-updates'
NOW=fixtures.NOW
NVIDIA_TITLE='Open From Data Center to Desktop: NVIDIA Expands Nemotron Family With Highest Efficiency Super VL and Bolt Models'
POSITIVE=(NVIDIA_TITLE,'Lab releases a new model','Company introduces open models',
    'New vision model unveiled today','Company expands its model family','Lab launches a multimodal model')
NEGATIVE=('', 'Company reports quarterly earnings','Company introduces a new pricing model',
    'Company announces business model changes','Company unveils new car models',
    'Company launches smartphone models','Company releases a financial model',
    'Company unveils laptop models','Modeling systems introduced','Model evaluation results',
    'Labs release newmodelfeatures','Company preannounces modelingsystems')


class ModelRuleTests(unittest.TestCase):
    def test_real_release_and_clear_financial_hardware_false_positives(self):
        for text in POSITIVE:self.assertEqual(model_signals.headline_match(text),model_signals.LABEL,text)
        for text in NEGATIVE:self.assertEqual(model_signals.headline_match(text),'',text)

    def test_sql_and_python_agree_on_boundaries_nul_case_punctuation_and_generated_titles(self):
        sql='WITH row(title) AS (VALUES (?)) SELECT '+model_signals.sql_match('title')+' FROM row'
        randomizer=random.Random(16)
        words=('model','models','modeling','new','releases','pricing','business','announced','expanded','car')
        titles=[*POSITIVE,*NEGATIVE,'model\x00 launches','Launches models\x00 hidden',
            "Company's new models announced",'🔥 model—release','ＭＯＤＥＬ announced']
        titles.extend(' '.join(randomizer.choices(words,k=7)) for _ in range(160))
        with closing(sqlite3.connect(':memory:')) as connection:
            for title in titles:
                for text in (title,title.upper(),'['+title+']','prefix'+title+'suffix'):
                    with self.subTest(title=text):
                        self.assertEqual(connection.execute(sql,(text.casefold(),)).fetchone()[0],model_signals.headline_match(text))

    def test_label_is_a_headline_hint_not_event_verification(self):
        self.assertEqual(model_signals.headline_match('Company says it will not release new models'),model_signals.LABEL)
        self.assertEqual(model_signals.LABEL,'model update')


class ModelQueueTests(unittest.TestCase):
    def setUp(self):
        self.case=fixtures.FinanceQueueTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.connection,self.sources,self.bodies=self.case.connection,self.case.sources,self.case.bodies
        self.sources[2]['exclude_title_terms']='["noise"]'
        self.business=[fixtures.post(NVIDIA_TITLE,identity='model',url='https://fixture.invalid/model',published='2026-10-15'),
            fixtures.post('Company introduces open models',identity='older',published='2026-01-01'),
            fixtures.post('Company unveils a new model',identity='undated',published=''),
            fixtures.post('Company reports earnings',identity='earnings'),
            fixtures.post('Company introduces a new pricing model',identity='pricing'),
            fixtures.post('Noise company releases models',identity='noise'),
            fixtures.post('Saved noise company launches models',identity='saved-noise'),
            fixtures.post('Company releases already read models',identity='read'),
            fixtures.post('Company releases hidden models',identity='hidden'),
            fixtures.post('Company technical update',identity='body-only',body='Company releases a new model in the body only')]
        dashboard.cache_items(self.connection,'finance',self.business,retain_days=365)
        for identity in ('expert','reddit','mail','local'):
            dashboard.cache_items(self.connection,identity,[fixtures.post('Company releases a new model',identity=identity+'-model')])
        with self.connection:
            for flag,title in (('read','Company releases already read models'),('hidden','Company releases hidden models'),
                    ('saved','Saved noise company launches models')):
                self.connection.execute('UPDATE items SET '+flag+'=1 WHERE source_id=? AND json_extract(data,\'$.title\')=?',('finance',title)).close()
        self.store=dashboard.make_queue_store(self.connection,self.sources,self.bodies)
        self.addCleanup(self.store.close)
        self.store.tick(NOW)
        self.before=self.originals()

    def originals(self):return self.case.originals()

    def oracle(self,view):
        sources=[{**source,'_items':dashboard.cached_items(self.connection,source['id'])} for source in self.sources]
        for source in sources:dashboard.apply_source_filters(source)
        return dashboard.view_items(view,sources,now=NOW,include_filtered=self.store.include_filtered)

    def parity(self,view=AI):
        actual=list(self.store.rows(view=view));expected=self.oracle(view)
        self.assertEqual([(row['title'],row.get('_model_match','')) for row in actual],
            [(row['title'],row.get('_model_match','')) for row in expected])
        self.assertEqual(self.store.counts(),self.store._count_values())
        self.assertEqual(self.store.counts()[1][view],(len(actual),len(actual)))
        return actual

    def change(self,item,flag,value):
        before=self.store.flag_snapshot(item)
        dashboard.set_item_flag(self.connection,'virtual',item,flag,value)
        self.store.flags_changed(before,flag=flag)

    def test_business_models_join_ai_updates_with_only_local_hint_fields(self):
        rows=self.parity()
        matches=[row for row in rows if row.get('_model_match')]
        self.assertEqual({row['title'] for row in matches},{self.business[index]['title'] for index in (0,1,2,6)})
        self.assertEqual({row['_model_match'] for row in matches},{model_signals.LABEL})
        self.assertEqual(self.originals(),self.before)
        self.assertEqual(self.bodies.cache_stats()['misses'],0)

    def test_counts_and_keys_need_no_original_json_or_summary(self):
        def authorize(action,table,column,*args):
            return sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_READ and table=='items' and column in {'data','summary'} else sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            self.store.counts()
            query=self.store.query_plan(view=AI)
            sql,args=query.key_page(64)
            self.assertTrue(self.connection.execute(sql,args).fetchall())
        finally:self.connection.set_authorizer(None)
        self.assertEqual(self.bodies.cache_stats()['misses'],0)

    def test_hints_do_not_bleed_into_original_collections_finance_or_other_views(self):
        self.parity()
        for view in ('today','unread','saved','finance-updates','topic:business & finance','topic:ai labs & apis'):
            self.assertFalse(any(row.get('_model_match') for row in self.store.rows(view=view)),view)
        self.assertFalse(any(row.get('_model_match') for row in self.store.rows(source_id='finance')))
        self.assertEqual(self.originals(),self.before)

    def test_read_save_hide_and_filter_changes_reconcile_both_shortcuts(self):
        for flag,value,title in (('read',True,NVIDIA_TITLE),('saved',False,self.business[6]['title']),
                ('hidden',True,self.business[1]['title'])):
            row=next(row for row in self.store.rows(view=AI) if row['title']==title)
            self.change(row,flag,value)
            self.parity();self.parity('finance-updates')
        self.store.set_include_filtered(True)
        self.assertIn(self.business[5]['title'],[row['title'] for row in self.parity()])
        self.store.set_include_filtered(False)
        self.parity()

    def test_refresh_members_include_both_groups_without_reassigning_sources(self):
        dashboard.add_combined_views(self.sources,self.store)
        source=next(source for source in self.sources if source.get('view')==AI)
        self.assertEqual({row['id'] for row in source_groups.refresh_members(source,self.sources)},{'ai','ai2','finance'})
        self.assertEqual(next(source for source in self.sources if source['id']=='finance')['group'],'Business & finance')

    def test_duplicate_release_members_keep_full_bodies_and_read_only_the_scoped_group(self):
        dashboard.cache_items(self.connection,'ai',[fixtures.post('Official release notice',identity='duplicate',
            url='https://fixture.invalid/model',published='2026-10-14')])
        self.store.invalidate()
        item=next(row for row in self.parity() if row['title']==NVIDIA_TITLE)
        self.assertEqual({row['_source_id'] for row in item['_group_items']},{'ai','finance'})
        self.assertIn('OWN_model_END',item_body(item))
        self.change(item,'read',True)
        self.assertNotIn(NVIDIA_TITLE,[row['title'] for row in self.parity()])
        self.parity('finance-updates')
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM items WHERE read=1 AND json_extract(data,'$.url')=?",('https://fixture.invalid/model',)).fetchone()[0],2)

    def test_reader_label_and_empty_help_fit_existing_controls(self):
        item=next(row for row in self.store.rows(view=AI) if row['title']==NVIDIA_TITLE)
        self.assertIn('Headline match: model update','\n'.join(line for line,_ in dashboard.preview_lines(item,50)))
        for width in (96,180):
            with self.subTest(width=width), mock.patch.object(curses,'ACS_HLINE',0,create=True), \
                    mock.patch.object(curses,'ACS_VLINE',0,create=True):
                window=GridWindow(width,32)
                _,edge=dashboard.pane_layout(width)
                dashboard.draw(window,self.sources,2,[item],0,0,'Owned model hint','preview','post',None)
                self.assertIn('OPEN ORIGINAL',window.line(29))
                self.assertIn('COPY LINK',window.line(29))
                source={'id':'__ai-updates__','title':'AI updates','type':'combined','view':AI,'_items':[]}
                dashboard.draw(window,[source],0,[],0,0,'Owned empty','items','post',None)
                text=' '.join(' '.join(window.line(row)[edge+2:] for row in range(2,29)).split())
                self.assertIn('can be wrong',text)
                self.assertIn('Business & finance',text)


class ModelTerminalTests(unittest.TestCase):
    def test_queued_read_receipt_installs_matching_ai_finance_counts_and_preserves_the_collection(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-model-frame-') as directory, ExitStack() as cleanup:
            path=Path(directory)/'owned.sqlite3'
            lease=cleanup.enter_context(CacheLease(path))
            connection=cleanup.enter_context(closing(dashboard.open_cache(path)))
            sources=[{'id':'finance','title':'Business Fixture','type':'rss','group':'Business & finance'}]
            dashboard.cache_items(connection,'finance',[fixtures.post('Company releases a model',identity='release'),
                fixtures.post('Quarterly earnings',identity='earnings')])
            bodies=cleanup.enter_context(closing(BodyStore(connection)))
            store=cleanup.enter_context(closing(dashboard.make_queue_store(connection,sources,bodies)))
            catalog=cache_jobs.Catalog.freeze(sources,store.settings,dashboard.filter_values)
            helpers=cache_jobs.Helpers(dashboard.commit_source_refresh,dashboard.SourceRefresh,dashboard.record_source_error,dashboard.load_source_state)
            writes=ui_writes.Writes(path,catalog,helpers,store,sources,cache_jobs.View(False,0),pin=lease.pin())
            cleanup.callback(lambda:self.assertTrue(writes.close(2)))
            def drain():
                deadline=time.monotonic()+3
                while writes.pending and time.monotonic()<deadline:
                    writes.poll()
                    if writes.pending:writes.wait(.002)
                self.assertFalse(writes.pending)
                self.assertFalse(connection.in_transaction)
            drain()
            with writes.frame() as frame:
                self.assertTrue(frame.ready)
                self.assertEqual(store.counts()[1][AI],(1,1))
                self.assertEqual(store.counts()[1]['finance-updates'],(2,2))
                item=store.rows(view=AI)[0]
                self.assertEqual(item['_model_match'],model_signals.LABEL)
            self.assertTrue(writes.submit(flag_writes.freeze(AI,item,'read',True,dashboard.item_id)))
            drain()
            with writes.frame() as frame:
                self.assertTrue(frame.ready)
                self.assertEqual(store.counts()[1][AI],(0,0))
                self.assertEqual(store.counts()[1]['finance-updates'],(1,1))
                original=store.rows(view='topic:business & finance')[0]
                self.assertEqual(original['_read'],'1')
                self.assertNotIn('_model_match',original)
            self.assertFalse(connection.in_transaction)

    def test_owned_curses_saves_autoreads_and_keeps_keyboard_controls_on_cross_feed_models(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-model-hints-') as directory:
            root=Path(directory);config,cache=root/'sources.toml',root/'owned.sqlite3'
            config.write_text('[[sources]]\nunread_days=0\nid="finance"\ntitle="Business Fixture"\ntype="rss"\n'
                'group="Business & finance"\nurl="https://fixture.invalid/models"\n')
            payload=('<rss><channel><item><title>Company releases first model</title><link>https://fixture.invalid/first</link>'
                '<pubDate>Thu, 15 Oct 2026 10:00:00 GMT</pubDate><description>OWN_FIRST_MODEL_END</description></item>'
                '<item><title>Company introduces second model</title><link>https://fixture.invalid/second</link>'
                '<pubDate>Thu, 15 Oct 2026 09:00:00 GMT</pubDate><description>OWN_SECOND_MODEL_END</description></item>'
                '<item><title>Company reports earnings</title><link>https://fixture.invalid/earnings</link>'
                '<pubDate>Thu, 15 Oct 2026 08:00:00 GMT</pubDate><description>NOT_A_MODEL_HEADLINE</description></item></channel></rss>').encode()
            bootstrap='import dashboard\ndashboard.fetch_url=lambda *args,**kwargs:'+repr(payload)+'\ndashboard.main()\n'
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'SOURCES')
                terminal.select_source('__ai-updates__')
                terminal.read_until(b'Headline match: model update')
                terminal.read_until(b'OWN_FIRST_MODEL_END')
                terminal.write(b'\ts')
                terminal.read_until(b'Saved.')
                terminal.write(b'\x1b[B')
                terminal.read_until(b'OWN_SECOND_MODEL_END')
                terminal.write(b'\x1b[C'*3)
                terminal.read_until(b'COPY LINK selected')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(),0)
                self.assertNotIn(b'Traceback',terminal.output)
            with closing(dashboard.open_cache(cache)) as connection:
                rows={json.loads(data)['title']:(read,saved,hidden) for data,read,saved,hidden in connection.execute('SELECT data,read,saved,hidden FROM items')}
                self.assertEqual(rows,{'Company releases first model':(1,1,0),'Company introduces second model':(0,0,0),'Company reports earnings':(0,0,0)})


if __name__=='__main__':unittest.main()
