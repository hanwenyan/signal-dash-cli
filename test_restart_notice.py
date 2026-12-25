"""Passive restart hints must not reload config, leak paths or disrupt input."""
import contextlib
import curses
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
import sys
from unittest import mock

import dashboard
import restart_notice
from test_dashboard import GridWindow,TerminalHarness


class RestartNoticeTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory(prefix='signal-dash-notice-')
        self.addCleanup(self.directory.cleanup)
        self.root=Path(self.directory.name)
        self.code=self.root/'reader.py'
        self.config=self.root/'private-secret-config.toml'
        self.code.write_text('old code')
        self.config.write_text('PRIVATE_CONTENT_MUST_NOT_BE_READ')

    def test_idle_polls_stat_only_on_cadence_and_stop_after_a_sticky_notice(self):
        with mock.patch.object(restart_notice,'_signature',wraps=restart_notice._signature) as inspect:
            notice=restart_notice.RestartNotice([self.code,self.config],now=0)
            self.assertEqual(inspect.call_count,2)
            for now in (0,1,29.999):
                self.assertFalse(notice.poll(now))
            self.assertEqual(inspect.call_count,2)
            self.assertFalse(notice.poll(30))
            self.assertEqual(inspect.call_count,4)
            self.code.write_text('new code with changed metadata')
            self.assertFalse(notice.poll(59.999))
            self.assertTrue(notice.poll(60))
            calls=inspect.call_count
            for now in (60,61,1000):
                self.assertFalse(notice.poll(now))
            self.assertEqual(inspect.call_count,calls)
            self.assertEqual(notice.message,restart_notice.NOTICE)

    def test_same_size_replacement_with_same_mtime_still_detects_new_inode(self):
        notice=restart_notice.RestartNotice([self.code],now=0)
        before=self.code.stat()
        replacement=self.root/'replacement.py'
        replacement.write_text('new code')
        os.utime(replacement,ns=(before.st_atime_ns,before.st_mtime_ns))
        replacement.replace(self.code)
        self.assertTrue(notice.poll(30))

    def test_changed_config_removed_file_or_unavailable_metadata_never_exposes_private_details(self):
        for action in ('edit','remove','unavailable'):
            with self.subTest(action=action):
                self.config.write_text('PRIVATE_CONTENT_MUST_NOT_BE_READ')
                notice=restart_notice.RestartNotice([self.config],now=0)
                if action=='edit':
                    self.config.write_text('CHANGED_PRIVATE_CONTENT_MUST_NOT_BE_READ')
                elif action=='remove':
                    self.config.unlink()
                with (mock.patch.object(Path,'stat',side_effect=PermissionError(str(self.config)))
                      if action=='unavailable' else contextlib.nullcontext()):
                    self.assertTrue(notice.poll(30))
                self.assertEqual(notice.message,restart_notice.NOTICE)
                self.assertNotIn(str(self.root),notice.message)
                self.assertNotIn('PRIVATE_',notice.message)

    def test_missing_baseline_file_does_not_warn_until_it_appears(self):
        missing=self.root/'created-later.toml'
        notice=restart_notice.RestartNotice([missing],now=0)
        self.assertFalse(notice.poll(30))
        missing.write_text('owned')
        self.assertTrue(notice.poll(60))

    def test_session_tracks_only_loaded_project_python_active_config_and_shared_catalogue(self):
        vendor=self.root/'vendor'
        vendor.mkdir()
        modules={'own':SimpleNamespace(__file__=str(self.code)),
                 'duplicate':SimpleNamespace(__file__=str(self.code)),
                 'vendor':SimpleNamespace(__file__=str(vendor/'other.py')),
                 'data':SimpleNamespace(__file__=str(self.root/'credentials.json')),
                 'compiled':SimpleNamespace(__file__=str(self.root/'unloaded.pyc')),
                 'builtin':SimpleNamespace()}
        with mock.patch.object(restart_notice,'sys',SimpleNamespace(modules=modules)):
            notice=restart_notice.RestartNotice.for_session(self.root,self.config)
        self.assertEqual(notice.paths,(self.code,self.root.resolve()/'dashboard.toml',self.config))
        self.assertEqual(len(notice.baseline),3)

    def test_no_contents_directory_scan_or_writes_are_used(self):
        with mock.patch.object(Path,'read_text',side_effect=AssertionError('read private contents')), \
             mock.patch.object(Path,'read_bytes',side_effect=AssertionError('read private bytes')), \
             mock.patch.object(Path,'glob',side_effect=AssertionError('directory scan')), \
             mock.patch.object(Path,'iterdir',side_effect=AssertionError('directory scan')), \
             mock.patch('builtins.open',side_effect=AssertionError('opened file')):
            notice=restart_notice.RestartNotice([self.code,self.config],now=0)
            self.assertFalse(notice.poll(30))
        self.assertEqual(self.config.read_text(),'PRIVATE_CONTENT_MUST_NOT_BE_READ')

    def test_unwatched_credentials_and_local_data_changes_do_not_warn(self):
        notice=restart_notice.RestartNotice([self.code,self.config],now=0)
        (self.root/'credentials.json').write_text('SECRET')
        (self.root/'posts.json').write_text('changed data')
        self.assertFalse(notice.poll(30))


class RestartNoticeDrawTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_only_status_row_changes_and_narrow_warning_keeps_error_counter_and_actions(self):
        for width in (96,180):
            for height in (12,24):
                with self.subTest(width=width,height=height):
                    item={'title':'Own selected title','body':'<p>OWN_SELECTED_BODY_END</p>',
                          'url':'https://fixture.invalid/story','published':'2026-10-15','_kind':'feed'}
                    sources=[{'id':'owned','title':'Owned source','type':'rss','_items':[item]}]
                    grids=[]
                    with mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True):
                        for notice in ('',restart_notice.NOTICE):
                            grid=GridWindow(width,height)
                            dashboard.draw(grid,sources,0,[item],0,0,'Item state not saved. Retry later.',
                                           'preview','post',[],reader_action=1,restart_notice=notice)
                            grids.append(grid)
                    self.assertEqual(grids[0].cells[:-2],grids[1].cells[:-2])
                    self.assertEqual(grids[0].cells[-1],grids[1].cells[-1])
                    status=grids[1].line(height-2)
                    self.assertIn(restart_notice.NOTICE,status)
                    self.assertIn('1 source warning',status)
                    self.assertIn('Item state not saved',status)
                    self.assertTrue(status.rstrip().endswith('1/1'))
                    self.assertTrue(grids[1].cells[height-2][1][1]&curses.A_BOLD)


class RestartNoticeControllerTests(unittest.TestCase):
    def exercise(self,change):
        with tempfile.TemporaryDirectory(prefix='signal-dash-notice-ui-') as directory:
            root=Path(directory)
            config,fixture,code,cache=(root/name for name in ('sources.toml','posts.json','owned.py','cache.sqlite3'))
            items=[{'title':f'Own story {index}','body':f'OWN_BODY_{index}_END',
                    'url':f'https://fixture.invalid/story/{index}','published':'2026-10-15'} for index in range(3)]
            fixture.write_text(json.dumps(items))
            code.write_text('owned code baseline')
            config.write_text('[[sources]]\nid="owned"\ntitle="Owned source"\ntype="rss"\n'
                              'url="https://fixture.invalid/owned"\ngroup=""\n')
            rss=('<rss><channel>'+''.join('<item><title>'+row['title']+'</title><link>'+row['url']+
                 '</link><description>'+row['body']+'</description><pubDate>2026-10-15</pubDate></item>'
                 for row in items)+'</channel></rss>').encode()
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection,'owned',items)
                for flag,index in (('read',1),('saved',1),('hidden',2)):
                    dashboard.set_item_flag(connection,'owned',items[index],flag,True)
            bootstrap=f'''
import json,time
from pathlib import Path
import dashboard,restart_notice
workers=[];stats={{'refreshes':[]}}
initialize,draw,refresh=dashboard.BackgroundWorker.__init__,dashboard.draw,dashboard.refresh_prepared_source
schedule=dashboard.RefreshSchedule
session=restart_notice.RestartNotice.for_session.__func__
def fast(cls,root,config=None):
    normal=session(cls,root,config)
    return cls([*normal.paths,Path({str(code)!r})],interval=.02)
def worker(self,*args,**kwargs):
    initialize(self,*args,**kwargs)
    workers.append(self)
def fetch(source,*args):
    stats['refreshes'].append(source['id'])
    return refresh(source,*args)
def no_due(*args,**kwargs):
    result=schedule(*args,**kwargs)
    result.next_due=dict.fromkeys(result.next_due,float('inf'))
    return result
def http(url,**kwargs):
    assert url=='https://fixture.invalid/owned','unexpected network'
    return {rss!r}
def frame(*args,**kwargs):
    result=draw(*args,**kwargs)
    selected=args[3][args[4]] if args[3] else {{}}
    if kwargs.get('restart_notice'):
        stats['notice']=kwargs['restart_notice']
        stats['sources']=[row['id'] for row in args[1] if row.get('type')!='combined']
        stats['selected']=selected.get('_item_id','')
        stats['title']=selected.get('title','')
        if args[7]=='preview' and args[10]==1 and not stats.get('copy_ready'):
            stats['copy_ready']=True
            print('OWN_COPY_READY',flush=True)
        if stats.get('copy_ready') and selected.get('title')=='Own story 0' and not stats.get('wheel_up'):
            stats['wheel_up']=True
            print('OWN_WHEEL_UP_READY',flush=True)
        if stats.get('wheel_up') and selected.get('title')=='Own story 1' and not stats.get('wheel_down'):
            stats['wheel_down']=True
            print('OWN_WHEEL_DOWN_READY',flush=True)
        if args[6].startswith('Refreshed Owned source') and selected.get('title')=='Own story 1' and not stats.get('refresh_ready'):
            stats['refresh_ready']=True
            print('OWN_REFRESH_READY',flush=True)
    return result
dashboard.RestartNotice.for_session=classmethod(fast)
dashboard.BackgroundWorker.__init__=worker
dashboard.refresh_prepared_source=fetch
dashboard.RefreshSchedule=no_due
dashboard.draw=frame
dashboard.fetch_url=http
dashboard.main()
for owner in workers:
    for thread in owner.threads:
        thread.join(2)
stats['closed']=all(owner.closed and not owner.pending and not any(thread.is_alive() for thread in owner.threads) for owner in workers)
print('OWN_NOTICE_FINAL='+json.dumps(stats),flush=True)
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'SOURCES')
                terminal.select_source('owned')
                terminal.write(b'\tj')
                terminal.read_until(b'OWN_BODY_1_END')
                if change=='config':
                    config.write_text(config.read_text()+'\n[[sources]]\nid="not-loaded"\ntype="rss"\nurl="https://unapproved.invalid/feed"\n')
                elif change=='removed':
                    config.unlink()
                else:
                    code.write_text('new owned code metadata')
                # No input: the idle path must show the hint without a refresh.
                terminal.read_until(b'Restart required')
                terminal.write(b'\x1b[C\x1b[C\x1b[C')
                terminal.read_until(b'OWN_COPY_READY')
                terminal.write(b'\x1b[<64;45;10M\x1b[<0;45;3M')
                terminal.read_until(b'OWN_WHEEL_UP_READY')
                terminal.write(b'\x1b[<65;45;10M\x1b[<0;45;4M')
                terminal.read_until(b'OWN_WHEEL_DOWN_READY')
                terminal.write(b'r')
                terminal.read_until(b'OWN_REFRESH_READY')
                terminal.write(b'q')
                terminal.read_until(b'OWN_NOTICE_FINAL=')
                self.assertEqual(terminal.wait(),0)
                self.assertNotIn(b'Traceback',terminal.output)
                self.assertNotIn(b'ResourceWarning',terminal.output)
                stats=json.loads(terminal.output.split(b'OWN_NOTICE_FINAL=',1)[1].splitlines()[0])
            self.assertEqual(stats['sources'],['owned'])
            self.assertEqual(stats['title'],'Own story 1')
            self.assertEqual(stats['selected'],dashboard.item_id('owned',items[1]))
            self.assertEqual(stats['notice'],restart_notice.NOTICE)
            self.assertEqual(stats['refreshes'],['owned'])
            self.assertTrue(stats['closed'])
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                flags=dict((row[0],row[1:]) for row in connection.execute('SELECT item_id,read,saved,hidden FROM items'))
                self.assertEqual(flags[dashboard.item_id('owned',items[1])],(1,1,0))
                self.assertEqual(flags[dashboard.item_id('owned',items[2])],(0,0,1))

    def test_active_config_change_warns_while_idle_without_loading_new_sources(self):
        self.exercise('config')

    def test_loaded_code_change_keeps_current_reader_and_arrow_actions(self):
        self.exercise('code')

    def test_removed_config_warns_without_crashing_or_preventing_current_refresh(self):
        self.exercise('removed')


class RestartNoticeCommandTests(unittest.TestCase):
    def test_read_only_diagnostics_do_not_start_a_watcher(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-notice-cli-') as directory:
            config=Path(directory)/'owned.toml'
            config.write_text('[[sources]]\nid="owned"\ntype="local"\nbody="OWN_BODY_END"\n')
            for command in ('--check-sources','--check-cache'):
                with self.subTest(command=command),mock.patch.object(sys,'argv',[
                        'dashboard.py',command,'--config',str(config)]), \
                     mock.patch.object(dashboard.cache_backend,'inspect',return_value={}), \
                     mock.patch.object(dashboard.RestartNotice,'for_session',side_effect=AssertionError('diagnostic watcher')), \
                     contextlib.redirect_stdout(io.StringIO()):
                    dashboard.main()

    def test_one_shot_collection_does_not_start_a_watcher_or_ui(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-notice-cli-') as directory:
            config,cache=Path(directory)/'owned.toml',Path(directory)/'cache.sqlite3'
            config.write_text('[[sources]]\nid="owned"\ntype="local"\nbody="OWN_BODY_END"\n')
            with mock.patch.object(sys,'argv',['dashboard.py','--refresh-once','--config',str(config),'--cache',str(cache)]), \
                 mock.patch.object(dashboard.RestartNotice,'for_session',side_effect=AssertionError('headless watcher')), \
                 mock.patch.object(dashboard.curses,'wrapper',side_effect=AssertionError('headless UI')), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                dashboard.main()
            self.assertEqual(json.loads(output.getvalue())['excluded'],1)


if __name__=='__main__':
    unittest.main()
