"""Source admission/input budgets, queued force intent and safe result cleanup."""
from collections import deque
import contextlib
import gc
import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import weakref
from datetime import datetime, timezone

import dashboard
from test_dashboard import TerminalHarness

def source(identity):
    return {'id':identity,'title':identity,'type':'rss','url':f'https://fixture.invalid/{identity}','refresh_minutes':'5','_items':[]}

class LimitedWorker:
    def __init__(self,limit=2):
        self.pending,self.calls,self.closed,self.max_pending = set(),[],False,limit
    def submit(self,key,function,*args):
        if self.closed or key in self.pending or len(self.pending)>=self.max_pending:
            return False
        self.pending.add(key)
        self.calls.append((key,function,*args))
        return True
    def consume(self,identity):
        self.pending.remove(('refresh',identity))

class SourceAdmissionTests(unittest.TestCase):
    def test_capacity_defers_without_dropping_any_due_source_or_certifying_fetch(self):
        sources = [source(identity) for identity in 'abcde']
        schedule,worker = dashboard.RefreshSchedule(sources,now=0),LimitedWorker()
        self.assertEqual(schedule.submit_due(worker,now=0),2)
        self.assertEqual(schedule.next_due['c'],0)
        self.assertFalse(sources[2].get('_refreshing'))
        for identity in 'abcd':
            worker.consume(identity)
            schedule.finished(identity,'',now=1)
            schedule.submit_due(worker,now=1)
            self.assertLessEqual(len(worker.pending),2)
        self.assertEqual([call[0][1] for call in worker.calls],list('abcde'))
        self.assertNotIn('_checked_at',sources[2])

    def test_oldest_due_source_precedes_a_recently_due_earlier_config_source(self):
        schedule,worker = dashboard.RefreshSchedule([source('early'),source('old')],now=0),LimitedWorker(1)
        schedule.next_due.update(early=10,old=0)
        self.assertEqual(schedule.submit_due(worker,now=20),1)
        self.assertEqual(worker.calls[0][0],('refresh','old'))

    def test_equal_startup_deadlines_admit_shorter_poll_intervals_before_config_order(self):
        sources = [{**source('expert'), 'refresh_minutes':'30'},
                   {**source('finance'), 'refresh_minutes':'15'},
                   {**source('model'), 'refresh_minutes':'5'}]
        schedule,worker = dashboard.RefreshSchedule(sources,now=0),LimitedWorker(1)
        self.assertEqual(schedule.submit_due(worker,now=0),1)
        self.assertEqual(worker.calls[0][0],('refresh','model'))
        self.assertEqual(schedule.next_due['expert'],0)
        self.assertEqual(schedule.next_due['finance'],0)
        for identity in ('model','finance'):
            worker.consume(identity)
            schedule.finished(identity,'',now=1)
            self.assertEqual(schedule.submit_due(worker,now=1),1)
        self.assertEqual([call[0][1] for call in worker.calls],['model','finance','expert'])
        self.assertTrue(all(not call[4] for call in worker.calls))

    def test_older_overdue_slow_cadence_is_not_starved_by_frequent_source(self):
        sources = [{**source('model'), 'refresh_minutes':'5'},
                   {**source('older'), 'refresh_minutes':'30'}]
        schedule,worker = dashboard.RefreshSchedule(sources,now=0),LimitedWorker(1)
        schedule.next_due.update(model=10,older=0)
        self.assertEqual(schedule.submit_due(worker,now=20),1)
        self.assertEqual(worker.calls[0][0],('refresh','older'))

    def test_manual_intent_precedes_a_shorter_periodic_interval(self):
        sources = [{**source('active'), 'refresh_minutes':'5'},
                   {**source('manual'), 'refresh_minutes':'30'},
                   {**source('model'), 'refresh_minutes':'5'}]
        schedule,worker = dashboard.RefreshSchedule(sources,now=0),LimitedWorker(1)
        schedule.submit_due(worker,now=0)
        self.assertFalse(schedule.request(worker,'manual',force=True))
        worker.consume('active')
        schedule.finished('active','',now=1)
        self.assertEqual(schedule.submit_due(worker,now=1),1)
        self.assertEqual(worker.calls[-1][0],('refresh','manual'))
        self.assertTrue(worker.calls[-1][4])
        self.assertEqual(schedule.next_due['model'],0)

    def test_equal_deadlines_and_intervals_preserve_config_order_without_future_requests(self):
        sources = [source(identity) for identity in ('first','second','future')]
        schedule,worker = dashboard.RefreshSchedule(sources,now=0),LimitedWorker(3)
        schedule.next_due['future'] = 1
        self.assertEqual(schedule.submit_due(worker,now=0),2)
        self.assertEqual([call[0][1] for call in worker.calls],['first','second'])
        self.assertEqual(schedule.next_due['future'],1)
        self.assertFalse(sources[2]['_refreshing'])

    def test_full_or_closed_worker_skips_ordering_without_dropping_due_or_manual_intent(self):
        sources = [source('active'),source('waiting')]
        schedule,worker = dashboard.RefreshSchedule(sources,now=0),LimitedWorker(1)
        schedule.submit_due(worker,now=0)
        schedule.request(worker,'waiting',force=True)
        before = dict(schedule.next_due)
        with mock.patch.object(schedule,'interval',side_effect=AssertionError('unneeded sort')):
            self.assertEqual(schedule.submit_due(worker,now=100),0)
            worker.closed = True
            worker.consume('active')
            self.assertEqual(schedule.submit_due(worker,now=100),0)
        self.assertEqual(schedule.next_due,before)
        self.assertEqual(list(schedule.manual),['waiting'])
        self.assertEqual([call[0][1] for call in worker.calls],['active'])

    def test_queued_manual_refresh_is_coalesced_prioritized_and_uses_current_state_at_admission(self):
        sources = [source(identity) for identity in 'abc']
        schedule,worker = dashboard.RefreshSchedule(sources,now=0),LimitedWorker(1)
        schedule.submit_due(worker,now=0)
        sources[2]['_etag'] = 'old'
        for _ in range(50):
            self.assertFalse(schedule.request(worker,'c',force=True))
        self.assertEqual(list(schedule.manual),['c'])
        self.assertEqual(dashboard.source_health_status(sources[2]),'QUEUED')
        self.assertNotIn('_checked_at',sources[2])
        sources[2]['_etag'] = 'latest'
        worker.consume('a')
        schedule.finished('a','',now=1)
        self.assertEqual(schedule.submit_due(worker,now=1),1)
        call = worker.calls[-1]
        self.assertEqual((call[0],call[3]['etag'],call[4]),(('refresh','c'),'latest',True))
        self.assertEqual(list(schedule.manual),[])
        self.assertFalse(sources[2]['_refresh_queued'])
        self.assertEqual(dashboard.source_health_status(sources[2]),'UPDATING')

    def test_manual_request_during_inflight_fetch_runs_one_forced_followup_after_failure(self):
        sources = [source('a')]
        schedule,worker = dashboard.RefreshSchedule(sources,now=0),LimitedWorker(1)
        schedule.submit_due(worker,now=0)
        for _ in range(20):
            self.assertFalse(schedule.request(worker,'a',force=True))
        self.assertEqual(len(worker.calls),1)
        self.assertEqual(list(schedule.manual),['a'])
        self.assertEqual(dashboard.source_health_status(sources[0]),'UPDATING')
        worker.consume('a')
        schedule.finished('a','timeout',now=2)
        self.assertEqual(schedule.next_due['a'],2)
        self.assertEqual(schedule.failures['a'],1)
        schedule.submit_due(worker,now=2)
        self.assertEqual(len(worker.calls),2)
        self.assertTrue(worker.calls[-1][4])
        worker.consume('a')
        schedule.finished('a','',now=3)
        self.assertEqual(schedule.next_due['a'],303)
        self.assertNotIn('a',schedule.failures)

    def test_manual_queue_preserves_fifo_between_sources_and_copies_no_runtime_payloads(self):
        sources = [source(identity) for identity in 'abcd']
        sources[3].update(_items=[{'body':'PRIVATE_RUNTIME'}],_private='PRIVATE_RUNTIME')
        schedule,worker = dashboard.RefreshSchedule(sources,now=0),LimitedWorker(1)
        schedule.submit_due(worker,now=0)
        schedule.request(worker,'d',force=True)
        schedule.request(worker,'c',force=True)
        schedule.request(worker,'d',force=True)
        self.assertEqual(list(schedule.manual),['d','c'])
        for identity in 'ad':
            worker.consume(identity)
            schedule.finished(identity,'',now=1)
            schedule.submit_due(worker,now=1)
        self.assertEqual([call[0][1] for call in worker.calls],['a','d','c'])
        self.assertFalse(any(key.startswith('_') for key in worker.calls[1][2]))
        self.assertNotIn('PRIVATE_RUNTIME',repr(worker.calls))

    def test_local_manual_intent_has_no_unrequested_periodic_polling(self):
        local = {'id':'local','title':'Local','type':'local'}
        schedule,worker = dashboard.RefreshSchedule([local],now=0),LimitedWorker(1)
        self.assertEqual(schedule.submit_due(worker,now=999),0)
        self.assertTrue(schedule.request(worker,'local',force=True))
        self.assertFalse(schedule.request(worker,'local',force=True))
        worker.consume('local')
        schedule.finished('local','',now=1000)
        self.assertEqual(schedule.submit_due(worker,now=1000),1)
        worker.consume('local')
        schedule.finished('local','',now=1001)
        self.assertEqual(schedule.next_due['local'],float('inf'))

    def test_closed_worker_does_not_accept_or_queue_manual_work(self):
        sources = [source('a')]
        schedule,worker = dashboard.RefreshSchedule(sources,now=0),LimitedWorker()
        worker.closed = True
        self.assertFalse(schedule.request(worker,'a',force=True))
        self.assertEqual(list(schedule.manual),[])
        self.assertFalse(sources[0].get('_refresh_queued'))

    def test_new_session_clears_old_ephemeral_refresh_and_queue_flags_only(self):
        sources = [{**source('a'),'_refreshing':'1','_refresh_queued':'1','_error':'previous error','_checked_at':'10'}]
        schedule = dashboard.RefreshSchedule(sources,now=0)
        self.assertFalse(sources[0]['_refreshing'] or sources[0]['_refresh_queued'])
        self.assertEqual((sources[0]['_error'],sources[0]['_checked_at']),('previous error','10'))
        self.assertEqual(schedule.next_due['a'],0)

    def test_queued_health_explains_wait_without_changing_attempt_or_content_dates(self):
        pending = {**source('a'),'_refresh_queued':'1','_refreshed_at':'1000','_checked_at':'1000',
                   '_newest_at':'900','_item_count':'1'}
        row = dashboard.source_health_item(pending,1001)
        self.assertIn('QUEUED',row['title'])
        self.assertIn('waiting for a source slot',row['body'])
        self.assertEqual((pending['_refreshed_at'],pending['_checked_at'],pending['_newest_at']),('1000','1000','900'))

class WorkerPollTests(unittest.TestCase):
    def wait_ready(self,worker,count):
        deadline = time.monotonic()+2
        while worker.results.qsize()<count and time.monotonic()<deadline:
            time.sleep(.001)
        self.assertGreaterEqual(worker.results.qsize(),count)

    def finish(self,worker):
        worker.close()
        for thread in worker.threads:
            thread.join(2)
            self.assertFalse(thread.is_alive())

    def test_limited_poll_leaves_unconsumed_keys_pending_and_backpressures_new_submissions(self):
        worker = dashboard.BackgroundWorker(max_pending=2)
        try:
            for key in 'ab':
                worker.submit(('refresh',key),lambda value:value,key)
            self.wait_ready(worker,2)
            self.assertEqual(worker.poll(limit=0),[])
            self.assertEqual(len(worker.pending),2)
            self.assertFalse(worker.submit(('refresh','c'),lambda:None))
            self.assertEqual([row.key[1] for row in worker.poll(limit=1)],['a'])
            self.assertEqual(worker.pending,{('refresh','b')})
            self.assertTrue(worker.submit(('refresh','c'),lambda:'c'))
            self.wait_ready(worker,2)
            self.assertEqual([row.key[1] for row in worker.poll()],['b','c'])
            self.assertEqual(worker.pending,set())
        finally:
            self.finish(worker)

    def test_invalid_poll_limits_do_not_acknowledge_any_result(self):
        worker = dashboard.BackgroundWorker()
        try:
            worker.submit(('refresh','a'),lambda:'a')
            self.wait_ready(worker,1)
            for limit in (-1,True,'1',1.5):
                with self.subTest(limit=limit),self.assertRaises(ValueError):
                    worker.poll(limit=limit)
            self.assertEqual(worker.pending,{('refresh','a')})
            self.assertEqual(worker.poll()[0].value,'a')
        finally:
            self.finish(worker)

    def test_close_drops_unconsumed_completed_payloads(self):
        class Payload: pass
        refs = []
        def create():
            payload = Payload()
            refs.append(weakref.ref(payload))
            return payload
        worker = dashboard.BackgroundWorker()
        worker.submit(('refresh','a'),create)
        self.wait_ready(worker,1)
        self.finish(worker)
        gc.collect()
        self.assertEqual(worker.poll(),[])
        self.assertIsNone(refs[0]())

    def test_idle_worker_releases_completed_and_rejected_prepared_snapshots_before_close(self):
        entered, release, idle = threading.Event(), threading.Event(), threading.Event()
        references = []
        rows = [{'title': f'Prepared {index}', 'body': f'OWN_{index}_' + 'x' * 8192,
                 'url': f'https://fixture.invalid/prepared/{index}'} for index in range(4)]
        worker = dashboard.BackgroundWorker(max_pending=1)
        self.addCleanup(dashboard.clear_content_caches)

        def gate():
            entered.set()
            if not release.wait(2):
                raise RuntimeError('controlled setup gate timed out')

        def prepare(error_type):
            payload = dashboard.prepare_source_items('feed', rows)
            references.append(weakref.ref(payload))
            if error_type:
                raise error_type('controlled rejection after preparation')
            return dashboard.SourceRefresh(payload)

        try:
            self.assertTrue(worker.submit(('setup', 'gate'), gate))
            self.assertTrue(entered.wait(2))
            get = worker.requests.get
            def observe_idle(*args, **kwargs):
                # Reaching the next blocking get proves publication and its
                # local cleanup have finished; no sleep/GC timing race.
                idle.set()
                return get(*args, **kwargs)
            worker.requests.get = observe_idle
            release.set()
            self.assertTrue(idle.wait(2))
            self.assertEqual(worker.poll()[0].error, '')

            for iteration in range(24):
                error_type = (None, TimeoutError, ValueError)[iteration % 3]
                idle.clear()
                self.assertTrue(worker.submit(('refresh', str(iteration)), prepare, error_type))
                self.assertTrue(idle.wait(2), 'worker did not return to idle')
                result, = worker.poll()
                if error_type:
                    self.assertIsNone(result.value)
                    self.assertTrue(result.error.startswith(error_type.__name__ + ':'))
                else:
                    self.assertEqual(len(result.value.items), 4)
                del result
                gc.collect()
                self.assertTrue(references[-1]() is None, 'idle worker retained a completed or rejected snapshot')
                self.assertEqual(worker.pending, set())
            self.assertEqual(len(references), 24)
        finally:
            release.set()
            self.finish(worker)

    def test_close_and_publication_are_serialized_so_no_late_result_survives(self):
        entered,release,closing = threading.Event(),threading.Event(),threading.Event()
        worker = dashboard.BackgroundWorker()
        original = worker.results
        class GatedResults:
            def put(self,value):
                entered.set()
                if not release.wait(2):
                    raise RuntimeError('publication gate timed out')
                original.put(value)
            def get_nowait(self): return original.get_nowait()
        worker.results = GatedResults()
        worker.submit(('refresh','a'),lambda:object())
        self.assertTrue(entered.wait(2))
        def close():
            closing.set()
            worker.close()
        closer = threading.Thread(target=close)
        closer.start()
        self.assertTrue(closing.wait(2))
        release.set()
        closer.join(2)
        self.assertFalse(closer.is_alive())
        self.finish(worker)
        self.assertEqual(worker.poll(),[])

class RefreshInputTests(unittest.TestCase):
    def test_continuous_keys_reach_all_sources_with_one_commit_per_turn(self):
        result = subprocess.run([sys.executable,'-W','error::ResourceWarning',
            str(Path(dashboard.__file__).parent/'benchmarks/refresh_burst.py'),
            '--sources','8','--items','2','--write-delay-ms','0'],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report['max_commits_between_input'],report['source_peak_pending']),(1,3))
        self.assertTrue(report['all_sources_reached_during_continuous_input'])
        self.assertEqual(report['input_pulses'],8)

    def test_real_curses_queued_manual_source_gets_forced_request_when_one_slot_frees(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache,config = root/'cache.sqlite3',root/'config.toml'
            date = datetime.now(timezone.utc).isoformat()
            # Keep all three global slots occupied by independent hosts.
            # A shared host now intentionally admits only two requests.
            sources = [{**source(identity),'url':f'https://{identity}.fixture.invalid/{identity}'} for identity in 'abcd']
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                for src in sources:
                    dashboard.cache_items(connection,src['id'],[{'source':src['title'],'title':'Post '+src['id'],
                        'body':'OLD_'+src['id'].upper()+'_END','url':'https://fixture.invalid/post/'+src['id'],
                        'published':date,'_kind':'feed'}],retain_days=30)
            config.write_text('\n'.join(f'[[sources]]\nid="{src["id"]}"\ntitle="{src["title"]}"\ntype="rss"\nurl="{src["url"]}"\n' for src in sources))
            bootstrap = f'''import dashboard,time
from pathlib import Path
root=Path({str(root)!r})
def fetch(url,**options):
    identity=url.rsplit('/',1)[1]
    if identity in 'abc':
        (root/('started-'+identity)).write_text('started')
        deadline=time.monotonic()+8
        while not (root/('release-'+identity)).exists() and time.monotonic()<deadline: time.sleep(.005)
        assert (root/('release-'+identity)).exists(), 'source test gate timed out'
    else:
        assert options.get('headers',{{}}).get('Cache-Control')=='no-cache', 'queued manual force lost'
        (root/'forced-d').write_text('forced')
    return ('<rss><channel><item><title>Post '+identity+'</title><link>https://fixture.invalid/post/'+identity+
        '</link><pubDate>'+{date!r}+'</pubDate><description>NEW_'+identity.upper()+'_END</description></item></channel></rss>').encode()
dashboard.fetch_url=fetch
dashboard.main()
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OLD_A_END')
                deadline = time.monotonic()+2
                while not all((root/('started-'+key)).exists() for key in 'abc') and time.monotonic()<deadline:
                    time.sleep(.005)
                self.assertTrue(all((root/('started-'+key)).exists() for key in 'abc'))
                terminal.select_source('d')
                terminal.write(b'r')
                terminal.read_until(b'Queued 1 source')
                self.assertFalse((root/'forced-d').exists())
                terminal.write(b's')
                terminal.read_until(b'Saved.')
                (root/'release-a').write_text('release')
                deadline=time.monotonic()+2
                while not (root/'forced-d').exists() and time.monotonic()<deadline:time.sleep(.005)
                self.assertTrue((root/'forced-d').exists(),'queued source should fetch without waiting for the batch commit')
                with contextlib.closing(dashboard.open_cache(cache)) as connection:
                    data,saved=connection.execute("SELECT data,saved FROM items WHERE source_id='d'").fetchone()
                    self.assertEqual((json.loads(data)['body'],saved),('OLD_D_END',1))
                self.assertNotIn(b'NEW_D_END',terminal.output,'partial refresh must not update the reader')
                for identity in 'bc':(root/('release-'+identity)).write_text('release')
                terminal.read_until(b'NEW_D_END')
                self.assertTrue((root/'forced-d').exists())
                terminal.write(b'q')
                self.assertEqual(terminal.wait(),0)
                self.assertNotIn(b'Traceback',terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                data,saved = connection.execute("SELECT data,saved FROM items WHERE source_id='d'").fetchone()
                self.assertEqual((json.loads(data)['body'],saved),('NEW_D_END',1))

if __name__ == '__main__':
    unittest.main()
