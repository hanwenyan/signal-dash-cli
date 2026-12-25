"""One configured HTTP host must not monopolize the reader's source workers."""
import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

import dashboard
from test_dashboard import TerminalHarness
from test_refresh_budget import LimitedWorker


def source(identity, host='bridge.invalid', **values):
    return {'id':identity,'title':identity,'type':'rss',
            'url':f'https://{host}/{identity}','refresh_minutes':'30',**values}


def sources():
    return [source('one'),source('two'),source('three'),source('model','lab.invalid',refresh_minutes='5')]


class RefreshHostTests(unittest.TestCase):
    def test_manual_batch_on_one_host_leaves_a_slot_for_a_due_model_source(self):
        rows = sources()
        schedule,worker = dashboard.RefreshSchedule(rows,now=0),LimitedWorker(3)
        for identity in ('one','two','three'):
            schedule.queue_manual(identity)
        self.assertEqual(schedule.submit_due(worker,now=0),3)
        self.assertEqual([call[0][1] for call in worker.calls],['one','two','model'])
        self.assertEqual(list(schedule.manual),['three'])
        self.assertEqual(dashboard.source_health_status(rows[2]),'QUEUED')
        self.assertNotIn('_checked_at',rows[2])

    def test_only_one_host_waits_without_dropping_work_or_inventing_fetch_state(self):
        rows = sources()[:3]
        schedule,worker = dashboard.RefreshSchedule(rows,now=0),LimitedWorker(3)
        self.assertEqual(schedule.submit_due(worker,now=0),2)
        for _ in range(20):
            self.assertEqual(schedule.submit_due(worker,now=1),0)
        self.assertEqual(schedule.next_due['three'],0)
        self.assertFalse(rows[2]['_refreshing'])
        worker.consume('one')
        schedule.finished('one','',now=1)
        self.assertEqual(schedule.submit_due(worker,now=1),1)
        self.assertEqual([call[0][1] for call in worker.calls],['one','two','three'])

    def test_hostname_case_scheme_paths_and_ports_share_the_host_budget(self):
        rows = [source('one','Bridge.Invalid'),source('two','bridge.invalid:443'),
                source('three',url='http://bridge.invalid:8080/different'),source('model','lab.invalid')]
        schedule,worker = dashboard.RefreshSchedule(rows,now=0),LimitedWorker(3)
        self.assertEqual(schedule.submit_due(worker,now=0),3)
        self.assertEqual([call[0][1] for call in worker.calls],['one','two','model'])

    def test_three_distinct_hosts_still_fill_the_existing_global_budget(self):
        rows = [source(identity,identity+'.invalid') for identity in ('one','two','three','four')]
        schedule,worker = dashboard.RefreshSchedule(rows,now=0),LimitedWorker(3)
        self.assertEqual(schedule.submit_due(worker,now=0),3)
        self.assertEqual([call[0][1] for call in worker.calls],['one','two','three'])
        self.assertEqual(schedule.submit_due(worker,now=1),0)
        self.assertEqual(schedule.next_due['four'],0)

    def test_blocked_manual_refresh_coalesces_and_copies_state_only_when_admitted(self):
        rows = sources()[:3]
        schedule,worker = dashboard.RefreshSchedule(rows,now=0),LimitedWorker(3)
        schedule.submit_due(worker,now=0)
        for _ in range(30):
            self.assertFalse(schedule.request(worker,'three',force=True))
        self.assertEqual(list(schedule.manual),['three'])
        rows[2].update(_etag='latest',_items=[{'body':'PRIVATE_RUNTIME'}])
        worker.consume('one')
        schedule.finished('one','',now=1)
        self.assertEqual(schedule.submit_due(worker,now=1),1)
        call = worker.calls[-1]
        self.assertEqual((call[0],call[3]['etag'],call[4]),(('refresh','three'),'latest',True))
        self.assertNotIn('PRIVATE_RUNTIME',repr(call))
        self.assertEqual(list(schedule.manual),[])

    def test_unconsumed_results_hold_host_capacity_until_the_owner_polls(self):
        schedule,worker = dashboard.RefreshSchedule(sources(),now=0),LimitedWorker(3)
        schedule.next_due['model'] = 100
        schedule.submit_due(worker,now=0)
        # pending includes finished but not yet consumed results, not just
        # executing threads. Completion flags alone must not release capacity.
        schedule.finished('one','',now=1)
        self.assertFalse(schedule.request(worker,'three'))
        worker.consume('one')
        self.assertTrue(schedule.request(worker,'three'))

    def test_failed_admission_does_not_reserve_a_host_slot(self):
        rows = sources()
        worker = LimitedWorker(3)
        submit = worker.submit
        def refuse_first(key,*args):
            return False if key == ('refresh','one') else submit(key,*args)
        worker.submit = refuse_first
        schedule = dashboard.RefreshSchedule(rows,now=0)
        self.assertEqual(schedule.submit_due(worker,now=0),3)
        self.assertEqual([call[0][1] for call in worker.calls],['model','two','three'])
        self.assertEqual(schedule.next_due['one'],0)
        self.assertFalse(rows[0]['_refreshing'])

    def test_non_http_jobs_and_malformed_optional_urls_do_not_share_a_host_slot(self):
        for kind,url in (('gmail','https://mail.invalid/path'),('local','https://local.invalid/path'),
                         ('rss',None),('rss','https://[bad')):
            with self.subTest(kind=kind,url=url):
                rows = [source(identity,type=kind,url=url) for identity in ('one','two','three')]
                schedule,worker = dashboard.RefreshSchedule(rows,now=0),LimitedWorker(3)
                for row in rows:
                    self.assertTrue(schedule.request(worker,row['id'],force=True))
                self.assertEqual(len(worker.pending),3)

    def test_due_work_from_another_host_is_not_held_behind_an_older_blocked_host(self):
        rows = sources()
        schedule,worker = dashboard.RefreshSchedule(rows,now=0),LimitedWorker(3)
        self.assertTrue(schedule.request(worker,'one'))
        self.assertTrue(schedule.request(worker,'two'))
        schedule.next_due.update(three=0,model=5)
        self.assertEqual(schedule.submit_due(worker,now=10),1)
        self.assertEqual(worker.calls[-1][0],('refresh','model'))
        self.assertEqual(schedule.next_due['three'],0)
        worker.consume('one')
        schedule.finished('one','',now=11)
        self.assertEqual(schedule.submit_due(worker,now=11),1)
        self.assertEqual(worker.calls[-1][0],('refresh','three'))

    def test_actual_workers_start_the_model_before_blocked_manual_feeds_are_released(self):
        release,model_started = threading.Event(),threading.Event()
        def fetch(config,*args):
            if config['id'] != 'model':
                release.wait(2)
            else:
                model_started.set()
            return dashboard.SourceRefresh([])
        worker = dashboard.BackgroundWorker(concurrency=3,max_pending=3)
        try:
            with mock.patch.object(dashboard,'refresh_prepared_source',side_effect=fetch):
                schedule = dashboard.RefreshSchedule(sources(),now=0)
            for identity in ('one','two','three'):
                schedule.queue_manual(identity)
            schedule.submit_due(worker,now=0)
            self.assertTrue(model_started.wait(.5),'model waited behind three jobs on the same host')
            self.assertFalse(release.is_set())
            self.assertEqual(worker.pending,{('refresh','one'),('refresh','two'),('refresh','model')})
        finally:
            release.set()
            worker.close()
            for thread in worker.threads:
                thread.join(2)
            self.assertFalse(any(thread.is_alive() for thread in worker.threads))


class RefreshHostInputTests(unittest.TestCase):
    def test_manual_model_refresh_mouse_navigation_and_quit_work_while_one_host_is_stalled(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-host-input-') as directory:
            root = Path(directory)
            config,cache = root/'sources.toml',root/'cache.sqlite3'
            rows = [{**row,'group':''} for row in sources()]
            config.write_text('\n'.join('[[sources]]\n'+'\n'.join(
                key+'='+json.dumps(value) for key,value in row.items()) for row in rows))
            stamp = datetime.now(timezone.utc).isoformat()
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection,'one',[
                    {'title':'First cached post','body':'ALPHA_CACHED_123','published':stamp},
                    {'title':'Second cached post','body':'ZZZ_DIFFERENT_987','published':stamp}])
                dashboard.cache_items(connection,'model',[
                    {'title':'Model update','body':'MODEL_CACHED_000','published':stamp}])
            bootstrap = (
                'import dashboard,json,threading\n'
                'from pathlib import Path\n'
                f'root=Path({str(root)!r})\n'
                'release,workers=threading.Event(),[]\n'
                'stats={"model_calls":0,"model_before_release":True,"active":0,"peak_bridge":0}\n'
                'lock=threading.Lock()\n'
                'initialize=dashboard.BackgroundWorker.__init__\n'
                'def init(self,*args,**kwargs):\n'
                '    initialize(self,*args,**kwargs)\n    workers.append(self)\n'
                'def refresh(source,*args):\n'
                '    if source["id"]!="model":\n'
                '        with lock:\n'
                '            stats["active"]+=1\n'
                '            stats["peak_bridge"]=max(stats["peak_bridge"],stats["active"])\n'
                '        release.wait(10)\n'
                '        with lock:\n            stats["active"]-=1\n'
                '        raise TimeoutError("controlled shared-host hold")\n'
                '    stats["model_calls"]+=1\n'
                '    stats["model_before_release"] &= not release.is_set()\n'
                '    body="FIRST_MODEL_UPDATE_456" if stats["model_calls"]==1 else "NEXT_RELEASE_SIGNAL_789"\n'
                '    (root/"model-fetched").write_text(body)\n'
                f'    return dashboard.SourceRefresh([{{"title":"Model update","body":body,"published":{stamp!r}}}])\n'
                'dashboard.BackgroundWorker.__init__,dashboard.refresh_source=init,refresh\n'
                'dashboard.main()\nrelease.set()\n'
                'for worker in workers:\n'
                '    for thread in worker.threads:\n        thread.join(2)\n'
                'stats["alive"]=sum(thread.is_alive() for worker in workers for thread in worker.threads)\n'
                'stats["closed"]=all(worker.closed for worker in workers)\n'
                'print("HOST_INPUT_METRICS="+json.dumps(stats))\n'
            )
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'ALPHA_CACHED_123')
                terminal.select_source('model')
                terminal.read_until(b'MODEL_CACHED_000')
                deadline=time.monotonic()+2
                while not (root/'model-fetched').exists() and time.monotonic()<deadline:time.sleep(.005)
                self.assertTrue((root/'model-fetched').exists(),'other host should still fetch while one host is held')
                self.assertNotIn(b'FIRST_MODEL_UPDATE_456',terminal.output,'partial batch must stay out of the reader')
                terminal.write(b'r')
                terminal.read_until(b'Queued 1 source')
                terminal.select_source('one')
                terminal.write(b'\tj')
                terminal.read_until(b'ZZZ_DIFFERENT_987')
                terminal.output.clear()
                terminal.write(b'\x1b[<64;45;10M\x1b[<0;45;3M')
                terminal.read_until(b'ALPHA_CACHED_123')
                terminal.write(b'q')
                terminal.read_until(b'HOST_INPUT_METRICS=')
                self.assertEqual(terminal.wait(),0)
                metrics = json.loads(terminal.output.split(b'HOST_INPUT_METRICS=',1)[1].splitlines()[0])
                self.assertEqual(metrics,{'model_calls':1,'model_before_release':True,'active':0,
                                         'peak_bridge':2,'alive':0,'closed':True})
                self.assertNotIn(b'Traceback',terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(dashboard.cached_items(connection,'model')[0]['body'],'MODEL_CACHED_000')


if __name__ == '__main__':
    unittest.main()
