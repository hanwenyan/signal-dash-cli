"""Source-scoped personal rules and inline controls; disposable data only."""
import contextlib
import curses
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import author_mutes
from author_panel import AuthorPanel
import dashboard
from test_dashboard import GridWindow, TerminalHarness

SOURCE = {'id':'reddit', 'title':'Reddit fixture', 'type':'rss', 'url':'https://www.reddit.com/r/fixture/.rss', 'group':''}


def posts():
    date = datetime.now(timezone.utc).isoformat()
    return [{'title':title, 'author':'/u/'+author, 'body':body, 'source':SOURCE['title'], 'published':date,
             'url':f'https://www.reddit.com/r/fixture/comments/post{index}/', '_reddit_id':f'post{index}', '_kind':'feed'}
            for index,(title,author,body) in enumerate((('Target first','Repeat','FIRST_AUTHOR_OWN_END'),
                                                       ('Different author','Other','UNRELATED_AUTHOR_OWN_END'),
                                                       ('Target saved','Repeat','SAVED_AUTHOR_OWN_END'),
                                                       ('Target hidden','Repeat','HIDDEN_AUTHOR_OWN_END')))]


class AuthorMuteTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.source = dict(SOURCE)
        dashboard.cache_items(self.connection, SOURCE['id'], posts())
        rows = dashboard.cached_items(self.connection, SOURCE['id'])
        dashboard.set_item_flag(self.connection, SOURCE['id'], rows[2], 'saved', True)
        dashboard.set_item_flag(self.connection, SOURCE['id'], rows[3], 'hidden', True)

    def tearDown(self):
        self.connection.close()
        dashboard.clear_content_caches()

    def test_mute_and_undo_do_not_write_posts_flags_or_source_health(self):
        before = self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
        health = self.connection.execute('SELECT * FROM source_state').fetchall()
        self.assertEqual(author_mutes.set_muted(self.connection, self.source, '/u/REPEAT', True), ('repeat',))
        rows = dashboard.cached_items(self.connection, SOURCE['id'])
        self.source['_items'] = rows
        dashboard.apply_source_filters(self.source)
        self.assertEqual([item['title'] for item in rows if dashboard.item_visible(item)], ['Different author','Target saved'])
        self.assertEqual([item['title'] for item in rows if dashboard.item_visible(item, True)], ['Target first','Different author','Target saved'])
        self.assertEqual(author_mutes.set_muted(self.connection, self.source, 'u/repeat', False), ())
        dashboard.apply_source_filters(self.source)
        self.assertFalse(any(item.get('_filter_reason') for item in rows))
        self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)
        self.assertEqual(self.connection.execute('SELECT * FROM source_state').fetchall(), health)

    def test_source_id_and_endpoint_isolation_with_cosmetic_rename_preserved(self):
        author_mutes.set_muted(self.connection,self.source,'repeat',True)
        self.assertEqual(author_mutes.read(self.connection,{**SOURCE,'title':'Renamed'}),('repeat',))
        for other in ({**SOURCE,'id':'different'}, {**SOURCE,'url':'https://www.reddit.com/r/other/.rss'}):
            self.assertEqual(author_mutes.read(self.connection,other),())

    def test_toml_rules_survive_personal_rule_removal_and_repeated_merge(self):
        self.source['exclude_authors'] = '["u/configured"]'
        for _ in range(3):
            author_mutes.set_muted(self.connection,self.source,'repeat',True)
            author_mutes.apply(self.connection,self.source)
        self.assertEqual(json.loads(self.source['exclude_authors']),['u/configured','repeat'])
        author_mutes.set_muted(self.connection,self.source,'repeat',False)
        self.assertEqual(json.loads(self.source['exclude_authors']),['u/configured'])

    def test_failed_write_cannot_publish_a_personal_filter(self):
        author_mutes.apply(self.connection,self.source)
        before = dict(self.source)
        self.connection.execute('PRAGMA query_only=ON')
        with self.assertRaises(sqlite3.Error):
            author_mutes.set_muted(self.connection,self.source,'repeat',True)
        self.assertEqual(self.source,before)
        self.assertEqual(author_mutes.read(self.connection,self.source),())

    def test_limit_duplicate_normalization_and_invalid_authors(self):
        for index in range(author_mutes.MAX_MUTES):
            author_mutes.set_muted(self.connection,self.source,f'author{index}',True)
        self.assertEqual(len(author_mutes.set_muted(self.connection,self.source,'/u/AUTHOR0',True)),100)
        with self.assertRaisesRegex(ValueError,'100 author mutes'):
            author_mutes.set_muted(self.connection,self.source,'overflow',True)
        for name in ('','[deleted]','x\ny',"SQL'--",'x'*33):
            with self.subTest(name=name),self.assertRaises(ValueError):
                author_mutes.set_muted(self.connection,self.source,name,True)

    def test_group_representative_ownership_never_uses_borrowed_reddit_metadata(self):
        reddit = {'_source_id':'reddit','author':'/u/repeat','_reddit_id':'abc'}
        news = {'id':'news','type':'rss','url':'https://fixture.invalid/feed'}
        primary = {'_source_id':'news','author':'Publisher'}
        grouped = {**primary,'_reddit_id':'abc','_group_items':[primary,reddit]}
        combined = {'id':'today','type':'combined'}
        self.assertIsNone(author_mutes.owner(combined,grouped,[self.source,news]))
        self.assertEqual(author_mutes.current_author(grouped,self.source),'')
        self.assertIs(author_mutes.owner(combined,{'_group_items':[reddit,primary]},[self.source,news]),self.source)
        self.assertEqual(author_mutes.current_author(reddit,self.source),'repeat')
        self.assertIs(author_mutes.owner(combined,{'_health_source_id':'reddit'},[self.source]),self.source)

    def test_persisted_rules_reload_without_body_or_account_access(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'cache.sqlite3'
            with contextlib.closing(dashboard.open_cache(path)) as connection:
                author_mutes.set_muted(connection,dict(SOURCE),'repeat',True)
            with contextlib.closing(dashboard.open_cache(path)) as connection:
                source = dict(SOURCE)
                author_mutes.apply(connection,source)
                self.assertEqual(json.loads(source['exclude_authors']),['repeat'])

    def test_paged_queues_match_list_semantics_without_decoding_bodies(self):
        from item_store import BodyStore
        author_mutes.set_muted(self.connection,self.source,'repeat',True)
        with contextlib.closing(BodyStore(self.connection)) as bodies:
            store = dashboard.make_queue_store(self.connection,[self.source],bodies)
            try:
                with mock.patch.object(bodies,'read',side_effect=AssertionError('body decoded')):
                    self.assertEqual([item['title'] for item in store.rows(source_id='reddit')],['Different author','Target saved'])
                    self.assertEqual(store.rows(source_id='reddit').unread_count,2)
                    store.set_include_filtered(True)
                    self.assertEqual(len(store.rows(source_id='reddit')),3)
            finally:
                store.close()

    def test_panel_counts_exclude_saved_hidden_and_queries_do_not_repeat_on_navigation(self):
        panel = AuthorPanel(self.source,'repeat',('items','post',0,-1))
        panel.refresh(self.connection,self.source)
        self.assertEqual((panel.choices[0].action,panel.choices[0].count),('mute',1))
        queries=[]
        self.connection.set_trace_callback(queries.append)
        try:
            for _ in range(100):
                panel.move(1)
                panel.refresh(self.connection,self.source)
                panel.render(45,36)
        finally:
            self.connection.set_trace_callback(None)
        self.assertEqual(queries,[])

    def test_panel_removes_expired_authors_and_explains_configured_rules(self):
        author_mutes.set_muted(self.connection,self.source,'expired',True)
        self.source['_configured_exclude_authors']='["u/repeat"]'
        panel=AuthorPanel(self.source,'repeat',('items','post',0,-1))
        panel.refresh(self.connection,self.source)
        self.assertEqual([(choice.action,choice.count) for choice in panel.choices],[('unmute',0),('configured',1)])
        panel.render(45,36)
        self.assertTrue(panel.click(next(iter(panel.targets))))
        panel.move(1)
        self.assertEqual(panel.choices[panel.selected].action,'configured')

    def test_actual_draw_is_bounded_and_has_no_post_actions_or_stale_body(self):
        panel=AuthorPanel(self.source,'repeat',('items','post',0,-1))
        panel.refresh(self.connection,self.source)
        item=dashboard.cached_items(self.connection,'reddit')[0]
        for width in (96,180):
            window=GridWindow(width)
            with mock.patch.object(curses,'ACS_HLINE',0,create=True),mock.patch.object(curses,'ACS_VLINE',0,create=True):
                dashboard.draw(window,[self.source],0,[item],0,0,'Author controls','preview','post',None,author_panel=panel)
            text='\n'.join(window.line(row) for row in range(window.height))
            self.assertIn('[AUTHOR FILTERS]',text)
            self.assertIn('Mute u/repeat',text)
            self.assertNotIn('FIRST_AUTHOR_OWN_END',text)
            self.assertNotIn('OPEN ORIGINAL',text)
            self.assertIn('Esc Back',text)
            self.assertIn('q Quit',text)
            self.assertLessEqual(len(dashboard.controls_text(width,'items',item,author_available=True)),width-1)

    def test_error_and_configured_states_do_not_promise_an_available_mutation(self):
        panel=AuthorPanel(self.source,'repeat',('items','post',0,-1))
        panel.refresh(self.connection,self.source)
        panel.choices=[]
        panel.error='Author controls unavailable. Esc returns.'
        lines='\n'.join(line for line,_ in panel.render(45,36))
        self.assertIn('unavailable',lines)
        self.assertNotIn('No personal author mutes',lines)
        self.source['_configured_exclude_authors']='["repeat"]'
        panel._revision=None
        panel.refresh(self.connection,self.source)
        window=GridWindow(96)
        item=dashboard.cached_items(self.connection,'reddit')[0]
        with mock.patch.object(curses,'ACS_HLINE',0,create=True),mock.patch.object(curses,'ACS_VLINE',0,create=True):
            dashboard.draw(window,[self.source],0,[item],0,0,'','preview','post',None,author_panel=panel)
        self.assertIn('read-only',window.line(window.height-1))
        self.assertNotIn('Enter Mute',window.line(window.height-1))


class AuthorMuteInputTests(unittest.TestCase):
    def seed(self,root):
        cache,config=root/'cache.sqlite3',root/'source.toml'
        config.write_text('[[sources]]\nid="reddit"\ntitle="Reddit fixture"\ntype="rss"\nurl="https://www.reddit.com/r/fixture/.rss"\ngroup=""\n')
        with contextlib.closing(dashboard.open_cache(cache)) as connection:
            dashboard.cache_items(connection,'reddit',posts())
            rows=dashboard.cached_items(connection,'reddit')
            dashboard.set_item_flag(connection,'reddit',rows[2],'saved',True)
            dashboard.set_item_flag(connection,'reddit',rows[3],'hidden',True)
        return config,cache

    def test_keyboard_open_apply_undo_and_escape_restore_reader_without_quitting(self):
        with tempfile.TemporaryDirectory() as directory:
            config,cache=self.seed(Path(directory))
            bootstrap="import dashboard\ndashboard.refresh_source=lambda *args:dashboard.SourceRefresh(None)\ndashboard.main()\n"
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'FIRST_AUTHOR_OWN_END')
                terminal.select_source('reddit')
                terminal.write(b'\ta')
                terminal.read_until(b'AUTHOR FILTERS')
                terminal.read_until(b'Mute u/repeat')
                terminal.write(b'\r')
                terminal.read_until(b'Unmute u/repeat')
                terminal.write(b'\r')
                terminal.output.clear()
                terminal.write(b'\x1b')
                terminal.read_until(b'FIRST_AUTHOR_OWN_END')
                self.assertIsNone(terminal.process.poll())
                terminal.write(b'q')
                self.assertEqual(terminal.wait(),0)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(author_mutes.read(connection,SOURCE),())
                self.assertEqual(connection.execute('SELECT read,saved,hidden FROM items ORDER BY position').fetchall(),
                                 [(0,0,0),(0,0,0),(0,1,0),(0,0,1)])

    def test_mouse_selects_without_mutating_and_q_quits_author_controls(self):
        with tempfile.TemporaryDirectory() as directory:
            config,cache=self.seed(Path(directory))
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                author_mutes.set_muted(connection,dict(SOURCE),'expired',True)
            bootstrap='''import dashboard,json
selected=[]
original=dashboard.AuthorPanel.click
def click(self,row):
    original(self,row)
    selected.append(self.choices[self.selected].author)
dashboard.AuthorPanel.click=click
dashboard.refresh_source=lambda *args:dashboard.SourceRefresh(None)
dashboard.main()
print('PANEL_SELECTED='+json.dumps(selected),flush=True)
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'FIRST_AUTHOR_OWN_END')
                terminal.select_source('reddit')
                terminal.write(b'a')
                terminal.read_until(b'Unmute u/expired')
                terminal.write(b'\x1b[<65;100;10M')
                terminal.write(b'\x1b[<0;100;8M')
                terminal.write(b'q')
                terminal.read_until(b'PANEL_SELECTED=')
                self.assertEqual(terminal.wait(),0)
                self.assertEqual(json.loads(terminal.output.split(b'PANEL_SELECTED=',1)[1].splitlines()[0]),['expired'])
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(author_mutes.read(connection,SOURCE),('expired',))

    def test_left_and_shift_tab_leave_controls_for_items_not_two_panes_back(self):
        for key in (b'\x1b[D',b'\x1b[Z'):
            with self.subTest(key=key),tempfile.TemporaryDirectory() as directory:
                config,cache=self.seed(Path(directory))
                bootstrap="import dashboard\ndashboard.refresh_source=lambda *args:dashboard.SourceRefresh(None)\ndashboard.main()\n"
                with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                    terminal.read_until(b'FIRST_AUTHOR_OWN_END')
                    terminal.select_source('reddit')
                    terminal.write(b'\ta')
                    terminal.read_until(b'AUTHOR FILTERS')
                    terminal.write(key+b'j')
                    terminal.read_until(b'UNRELATED_AUTHOR_OWN_END')
                    terminal.write(b'q')
                    self.assertEqual(terminal.wait(),0)

    def test_failed_author_write_keeps_controls_usable_without_echoing_private_error(self):
        with tempfile.TemporaryDirectory() as directory:
            config,cache=self.seed(Path(directory))
            bootstrap='''import dashboard,sqlite3
def fail(*args):
    raise sqlite3.OperationalError('PRIVATE_PREFERENCE_DETAILS')
dashboard.author_mutes.set_muted=fail
dashboard.refresh_source=lambda *args:dashboard.SourceRefresh(None)
dashboard.main()
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'FIRST_AUTHOR_OWN_END')
                terminal.select_source('reddit')
                terminal.write(b'a')
                terminal.read_until(b'Mute u/repeat')
                terminal.write(b'\r')
                terminal.read_until(b'Author filter not saved')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(),0)
                self.assertNotIn(b'PRIVATE_PREFERENCE_DETAILS',terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(author_mutes.read(connection,SOURCE),())


if __name__=='__main__':
    unittest.main()
