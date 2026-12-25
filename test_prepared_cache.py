"""Prepared imports: worker/UI ownership, complete content and atomic state."""
import contextlib
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timezone
import gc
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock
import weakref

import item_cache
import dashboard
from cache_snapshot import PreparedItems
from item_store import BodyStore, item_body
from test_dashboard import TerminalHarness

SOURCE = {'id':'feed','title':'Releases','type':'rss','url':'https://fixture.invalid/feed'}

def post(title,body=None,date='2026-10-11T00:00:00Z',url=None):
    return {'source':'Releases','title':title,'body':body or f'<p>OWN_{title}_COMPLETE_END</p>',
            'published':date,'url':url or f'https://fixture.invalid/{title}','_kind':'feed'}

class PreparedCacheTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')

    def tearDown(self):
        self.connection.close()
        dashboard.clear_content_caches()

    def test_prepared_sequence_is_immutable_and_decoded_items_do_not_change_cached_content(self):
        original = post('α', '<p>Own complete context</p><img src="https://fixture.invalid/image.png"/>')
        prepared = dashboard.prepare_cache_items('feed',[original])
        self.assertIsInstance(prepared,PreparedItems)
        self.assertEqual((len(prepared),prepared[0],prepared[-1],prepared[:]),(1,original,original,[original]))
        prepared[0]['body'] = 'WRONG_BODY'
        original['body'] = 'LATER_MUTATION'
        self.assertIn('Own complete context',prepared[0]['body'])
        with self.assertRaises(FrozenInstanceError):
            prepared.source_id = 'wrong'
        with self.assertRaises(IndexError):
            prepared[1]

    def test_prepared_commit_does_no_json_html_identity_projection_or_timestamp_preparation(self):
        prepared = dashboard.prepare_cache_items('feed',[post('one'),post('two')])
        with contextlib.ExitStack() as stack:
            for owner,name in ((dashboard,'item_summary'),(dashboard,'enrich_media'),(dashboard,'item_id'),
                               (dashboard,'timestamp_seconds'),(dashboard.queue_store,'projection'),
                               (dashboard.json,'dumps'),(dashboard.json,'loads')):
                stack.enter_context(mock.patch.object(owner,name,side_effect=AssertionError(name+' on UI thread')))
            dashboard.cache_items(self.connection,'feed',prepared,retain_days=30)
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone()[0],2)
        self.assertEqual(self.connection.execute('SELECT newest_at FROM source_state').fetchone()[0],prepared.newest_at)

    def test_raw_and_prepared_imports_preserve_original_rows_summaries_projections_and_http_state(self):
        initial = [post('saved'),post('hidden'),post('read')]
        changed = [post('read','UPDATED_COMPLETE_BODY'),post('new'),post('read','LAST_DUPLICATE_COMPLETE_BODY')]
        for retain_days,retain_unread in ((0,True),(30,True),(30,False)):
            with self.subTest(retain_days=retain_days,retain_unread=retain_unread), \
                    contextlib.closing(dashboard.open_cache(':memory:')) as raw, \
                    contextlib.closing(dashboard.open_cache(':memory:')) as ready:
                for connection in (raw,ready):
                    with mock.patch.object(dashboard.time,'time',return_value=1000):
                        dashboard.cache_items(connection,'feed',initial)
                    loaded = dashboard.cached_items(connection,'feed')
                    for item,flag in zip(loaded,('saved','hidden','read')):
                        dashboard.set_item_flag(connection,'feed',item,flag,True)
                prepared = dashboard.prepare_cache_items('feed',changed)
                with mock.patch.object(dashboard.time,'time',return_value=2000):
                    for connection,items in ((raw,changed),(ready,prepared)):
                        update = dashboard.SourceRefresh(items,'key','"tag"','date','attempt','digest')
                        dashboard.cache_items(connection,'feed',items,retain_days,http_state=update,retain_unread=retain_unread)
                self.assertEqual(raw.execute('SELECT * FROM items ORDER BY item_id').fetchall(),ready.execute('SELECT * FROM items ORDER BY item_id').fetchall())
                self.assertEqual(raw.execute('SELECT * FROM source_state').fetchall(),ready.execute('SELECT * FROM source_state').fetchall())

    def test_flag_changes_after_background_preparation_survive_the_commit(self):
        original = [post('one'),post('two'),post('three')]
        dashboard.cache_items(self.connection,'feed',original,retain_days=30)
        prepared = dashboard.prepare_cache_items('feed',[{**item,'body':'UPDATED_'+item['body']} for item in original])
        loaded = dashboard.cached_items(self.connection,'feed')
        for item,flag in zip(loaded,('saved','hidden','read')):
            dashboard.set_item_flag(self.connection,'feed',item,flag,True)
        dashboard.cache_items(self.connection,'feed',prepared,retain_days=30)
        for flag,title in (('saved','one'),('hidden','two'),('read','three')):
            data,state = self.connection.execute(f'SELECT data,{flag} FROM items WHERE item_id=?',
                (dashboard.item_id('feed',post(title)),)).fetchone()
            self.assertEqual(state,1)
            self.assertEqual(json.loads(data)['body'],'UPDATED_'+post(title)['body'])

    def test_mismatched_source_or_metadata_version_is_rejected_before_any_write(self):
        prepared = dashboard.prepare_cache_items('feed',[post('one')])
        for candidate in (replace(prepared,source_id='other'),replace(prepared,summary_version=-1),replace(prepared,projection_version=-1)):
            with self.subTest(candidate=candidate.source_id),self.assertRaisesRegex(ValueError,'do not match'):
                dashboard.cache_items(self.connection,'feed',candidate)
            self.assertEqual(self.connection.total_changes,0)

    def test_preparation_failure_never_changes_previous_content_flags_or_validators(self):
        dashboard.cache_items(self.connection,'feed',[post('old')],http_state=dashboard.SourceRefresh([],etag='old'))
        before = self.connection.execute('SELECT * FROM items').fetchall(),self.connection.execute('SELECT * FROM source_state').fetchall()
        original = dashboard.item_summary
        def summarize(item):
            if item['title']=='broken':
                raise ValueError('controlled preparation failure')
            return original(item)
        with mock.patch.object(item_cache,'item_summary',side_effect=summarize),self.assertRaisesRegex(ValueError,'controlled preparation'):
            dashboard.cache_items(self.connection,'feed',[post('new'),post('broken')])
        self.assertEqual((self.connection.execute('SELECT * FROM items').fetchall(),self.connection.execute('SELECT * FROM source_state').fetchall()),before)

    def test_late_sql_failure_rolls_back_all_prepared_rows_flags_pruning_and_digest(self):
        dashboard.cache_items(self.connection,'feed',[post('old'),post('saved')],http_state=dashboard.SourceRefresh([],feed_digest='old-digest'))
        dashboard.set_item_flag(self.connection,'feed',dashboard.cached_items(self.connection,'feed')[1],'saved',True)
        before = self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(),self.connection.execute('SELECT * FROM source_state').fetchall()
        prepared = dashboard.prepare_cache_items('feed',[post('saved','UPDATED'),post('new')])
        self.connection.execute("CREATE TRIGGER reject_prepared_state BEFORE INSERT ON source_state BEGIN SELECT RAISE(ABORT,'controlled state failure'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError,'controlled state'):
            dashboard.cache_items(self.connection,'feed',prepared,http_state=dashboard.SourceRefresh(prepared,feed_digest='new-digest'))
        self.assertEqual((self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(),self.connection.execute('SELECT * FROM source_state').fetchall()),before)

    def test_empty_epoch_and_pre_epoch_snapshots_keep_valid_dates_without_inventing_missing_ones(self):
        for items,expected in (([],None),([post('early',date='1969-12-31T23:59:00Z')],-60),
                               ([post('early',date='1969-12-31T23:59:00Z'),post('missing',date='')],-60),
                               ([post('epoch',date='1970-01-01T00:00:00Z'),post('missing',date='')],0)):
            with self.subTest(expected=expected):
                prepared = dashboard.prepare_cache_items('feed',items)
                dashboard.cache_items(self.connection,'feed',prepared)
                self.assertEqual(self.connection.execute('SELECT newest_at,item_count FROM source_state').fetchone(),(expected,len(items)))

    def test_worker_preparation_refuses_body_references_without_loading_their_store(self):
        dashboard.cache_items(self.connection,'feed',[post('one')])
        with contextlib.closing(BodyStore(self.connection)) as bodies:
            projected = dashboard.cached_items(self.connection,'feed',body_store=bodies)
            with mock.patch.object(bodies,'read',side_effect=AssertionError('body store on worker')),self.assertRaisesRegex(ValueError,'body references'):
                dashboard.prepare_cache_items('feed',projected)
            dashboard.cache_items(self.connection,'feed',projected)
            self.assertEqual(item_body(dashboard.cached_items(self.connection,'feed',body_store=bodies)[0]),post('one')['body'])

    def test_unchanged_and_304_worker_results_do_not_prepare_rows(self):
        for update in (dashboard.SourceRefresh(None,feed_digest='complete'),dashboard.SourceRefresh(None,etag='"tag"')):
            with mock.patch.object(dashboard,'refresh_source',return_value=update), \
                    mock.patch.object(item_cache,'prepare_cache_items',side_effect=AssertionError('unchanged preparation')):
                self.assertIs(dashboard.refresh_prepared_source(SOURCE),update)

    def test_actual_worker_prepares_off_main_thread_without_sql_and_releases_consumed_snapshot(self):
        threads = []
        original = dashboard.item_summary
        def summarize(item):
            threads.append(threading.get_ident())
            return original(item)
        worker = dashboard.BackgroundWorker()
        try:
            with mock.patch.object(dashboard,'refresh_source',return_value=dashboard.SourceRefresh([post('one')])), \
                    mock.patch.object(item_cache,'item_summary',side_effect=summarize), \
                    mock.patch.object(dashboard.sqlite3,'connect',side_effect=AssertionError('SQL on worker')):
                self.assertTrue(worker.submit(('refresh','feed'),dashboard.refresh_prepared_source,SOURCE))
                results = []
                deadline = time.monotonic()+2
                while not results and time.monotonic()<deadline:
                    results = worker.poll()
                    if not results:
                        time.sleep(.001)
                self.assertTrue(results)
                self.assertEqual(results[0].error,'')
                self.assertIsInstance(results[0].value.items,PreparedItems)
                self.assertTrue(threads and all(identity!=threading.get_ident() for identity in threads))
                snapshot_ref = weakref.ref(results[0].value.items)
                dashboard.cache_items(self.connection,'feed',results[0].value.items)
                results.clear()
                gc.collect()
                self.assertIsNone(snapshot_ref(),'consumed worker snapshot retained')
        finally:
            worker.close()
            for thread in worker.threads:
                thread.join(1)

    def test_headless_collection_commits_prepared_rows_and_preserves_older_complete_bodies(self):
        source = dict(SOURCE)
        dashboard.cache_items(self.connection,'feed',[post('old')],retain_days=30)
        original_cache = dashboard.cache_items
        def commit(connection,identity,items,*args,**kwargs):
            self.assertIsInstance(items,PreparedItems)
            return original_cache(connection,identity,items,*args,**kwargs)
        with mock.patch.object(dashboard,'refresh_source',return_value=dashboard.SourceRefresh([post('new')])), \
                mock.patch.object(item_cache,'cache_items',side_effect=commit), \
                mock.patch.object(dashboard.time,'time',return_value=time.time()+1000):
            report = dashboard.refresh_once(self.connection,[source],timeout_seconds=3)
        self.assertEqual(report['updated'],1)
        self.assertEqual([row['body'] for row in dashboard.cached_items(self.connection,'feed')],[post('new')['body'],post('old')['body']])

    def test_headless_worker_preparation_failure_keeps_good_rows_flags_and_digest(self):
        source = dict(SOURCE)
        dashboard.cache_items(self.connection,'feed',[post('old')],retain_days=30,
                              http_state=dashboard.SourceRefresh([],feed_digest='previous-good'))
        dashboard.set_item_flag(self.connection,'feed',dashboard.cached_items(self.connection,'feed')[0],'saved',True)
        before = self.connection.execute('SELECT * FROM items').fetchall()
        with mock.patch.object(dashboard,'refresh_source',return_value=dashboard.SourceRefresh([post('new')])), \
                mock.patch.object(item_cache,'item_summary',side_effect=ValueError('controlled worker preparation failure')), \
                mock.patch.object(dashboard.time,'time',return_value=time.time()+1000):
            report = dashboard.refresh_once(self.connection,[source],timeout_seconds=3)
        self.assertEqual(report['failed'],1)
        self.assertEqual(self.connection.execute('SELECT * FROM items').fetchall(),before)
        self.assertEqual(self.connection.execute('SELECT feed_digest,failures FROM source_state').fetchone(),('previous-good',1))
        dashboard.load_source_state(self.connection,source)
        self.assertEqual(dashboard.source_health_status(source),'ERROR')

    def test_curses_navigation_save_and_read_continue_while_worker_preparation_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache,config,started,gate = (root/name for name in ('cache.sqlite3','config.toml','started','gate'))
            date = datetime.now(timezone.utc).isoformat()
            old = [post('Old A','OLD_A_END',date,'https://fixture.invalid/a'),post('Old B','OLD_B_END',date,'https://fixture.invalid/b')]
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection,'feed',old,retain_days=30)
            config.write_text('[[sources]]\nid="feed"\ntitle="Releases"\ntype="rss"\nurl="https://fixture.invalid/feed"\n')
            payload = ('<rss><channel>'+''.join(f'<item><title>Old {label}</title><link>https://fixture.invalid/{label.lower()}</link>'
                f'<pubDate>{date}</pubDate><description>NEW_{label}_END</description></item>' for label in ('A','B'))+'</channel></rss>').encode()
            bootstrap = f'''import item_cache, dashboard,threading,time
from pathlib import Path
owner=threading.get_ident()
original=dashboard.item_summary
def summarize(item):
    if item['body'].startswith('NEW_'):
        assert threading.get_ident()!=owner, 'preparation blocked UI'
        Path({str(started)!r}).write_text('started')
        deadline=time.monotonic()+4
        while not Path({str(gate)!r}).exists() and time.monotonic()<deadline: time.sleep(.005)
        assert Path({str(gate)!r}).exists(), 'preparation test gate timed out'
    return original(item)
item_cache.item_summary=summarize
dashboard.fetch_url=lambda *args,**kwargs:{payload!r}
dashboard.main()
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OLD_A_END')
                deadline = time.monotonic()+2
                while not started.exists() and time.monotonic()<deadline:
                    time.sleep(.005)
                self.assertTrue(started.exists(),'actual source worker did not start preparation')
                terminal.write(b'\t\x1b[B\x1b[Cs')
                terminal.read_until(b'Saved')
                self.assertFalse(gate.exists())
                gate.write_text('release')
                terminal.read_until(b'NEW_B_END')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(),0)
                self.assertNotIn(b'Traceback',terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                data,saved = connection.execute('SELECT data,saved FROM items WHERE saved=1').fetchone()
                self.assertEqual((json.loads(data)['body'],saved),('NEW_B_END',1))

if __name__ == '__main__':
    unittest.main()
