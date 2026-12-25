"""Admitted image-job priority and raw input, with no live platform/account."""
import gc
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import weakref

import dashboard
import image_previews as previews
from test_dashboard import TerminalHarness
from test_image_previews import png
from test_preview_processes import pulse, wait_for_file


def priority_probe(*, navigation='arrows', return_to_first=False):
    """Actual metadata helpers, sips and PTY; reports commands, not native pixels."""
    with tempfile.TemporaryDirectory(prefix='signal-dash-priority-') as directory:
        root = Path(directory)
        fixture = root / 'posts.json'
        fixture.write_text(json.dumps([
            {'title': f'Post {index:03}', 'body': f'PRIORITY_BODY_{index:03}',
             'image': f'poster:https://fixture.invalid/video/{index}'} for index in range(12)
        ]))
        helper = (
            'import hashlib,json,sys,time; from pathlib import Path\n'
            'url,root=sys.argv[1],Path(sys.argv[2]); index=int(url.rsplit("/",1)[-1])\n'
            'name=hashlib.sha256(url.encode()).hexdigest()\n'
            'started=root/(name+".started"); first=not started.is_file()\n'
            'started.write_text(str(time.time_ns()))\n'
            'if index<2 and first:\n    time.sleep(2.5)\n'
            'print(json.dumps({"thumbnail":"https://fixture.invalid/poster/"+str(index)}),flush=True)\n'
            '(root/(name+".finished")).write_text(str(time.time_ns()))\n'
        )
        bootstrap = (
            'import dashboard,json,sys\nfrom pathlib import Path\nfrom test_image_previews import png\n'
            f'helper={helper!r}; root={str(root)!r}\n'
            'stats={"pending":0,"jobs":0,"image_errors":0}\n'
            'workers=[]\n'
            'original_submit,original_init,original_draw=dashboard.BackgroundWorker.submit,dashboard.BackgroundWorker.__init__,dashboard.draw\n'
            'def init(self,*args,**kwargs):\n'
            '    original_init(self,*args,**kwargs)\n    workers.append(self)\n'
            'def submit(self,*args,**kwargs):\n'
            '    admitted=original_submit(self,*args,**kwargs)\n'
            '    if args[0][0]=="image":\n        stats["pending"]=max(stats["pending"],len(self.pending))\n'
            '    return admitted\n'
            'def draw(*args,**kwargs):\n'
            '    frame=vars(sys._getframe(1).f_locals["self"])\n'
            '    stats["jobs"]=max(stats["jobs"],len(frame["image_processes"]._jobs))\n'
            '    stats["image_errors"]=max(stats["image_errors"],len(frame["image_errors"]))\n'
            '    return original_draw(*args,**kwargs)\n'
            'dashboard.BackgroundWorker.__init__,dashboard.BackgroundWorker.submit,dashboard.draw=init,submit,draw\n'
            'dashboard.video_thumbnail_command=lambda url: [sys.executable,"-c",helper,url,root]\n'
            'def fetch(url,*args,**kwargs):\n'
            '    assert url.startswith("https://fixture.invalid/poster/")\n    return png(120,80)\n'
            'http_worker="import json,sys; from test_image_previews import png; packet=json.loads(sys.stdin.buffer.read()); assert packet[\\\"url\\\"].startswith(\\\"https://fixture.invalid/poster/\\\"); sys.stdout.buffer.write(png(120,80))"\n'
            'dashboard.image_http_command=lambda: [sys.executable,"-c",http_worker]\n'
            'original_show=dashboard.InlineImage.show\n'
            'def show(self,path,pane):\n'
            '    result=original_show(self,path,pane)\n'
            '    for index in (0,9):\n'
            '        digest=dashboard.hashlib.sha256(("https://fixture.invalid/video/"+str(index)).encode()).hexdigest()+".png"\n'
            '        if Path(path).name==digest:\n            print("PRIORITY_IMAGE_READY_"+str(index),flush=True)\n'
            '    return result\n'
            'dashboard.InlineImage.show=show\n'
            'dashboard.main()\n'
            'for worker in workers:\n    for thread in worker.threads:\n        thread.join(2)\n'
            'stats["workers_closed"]=all(w.closed and not w.pending and not any(t.is_alive() for t in w.threads) for w in workers)\n'
            'print("PRIORITY_METRICS="+json.dumps(stats))\n'
        )
        first = [root / (hashlib.sha256(f'https://fixture.invalid/video/{index}'.encode()).hexdigest() + '.started') for index in range(2)]
        with TerminalHarness('--json', str(fixture), '--cache', ':memory:', bootstrap=bootstrap) as terminal:
            terminal.read_until(b'PRIORITY_BODY_000')
            deadline = time.monotonic() + 3
            while not all(path.is_file() for path in first) and time.monotonic() < deadline:
                time.sleep(.005)
            if not all(path.is_file() for path in first):
                raise AssertionError('two local slow helpers did not start')
            terminal.select_source('json')
            started = time.perf_counter()
            moves = b'\x1b[B' * 9 if navigation == 'arrows' else b'\x1b[<65;45;10M' * 3 + b'\x1b[<0;45;12M'
            terminal.write(b'\t' + moves)
            terminal.read_until(b'PRIORITY_BODY_009')
            body_ms = (time.perf_counter() - started) * 1000
            terminal.read_until(b'PRIORITY_IMAGE_READY_9', timeout=2)
            image_ms = (time.perf_counter() - started) * 1000
            obsolete_finished = sum(path.with_suffix('.finished').is_file() for path in first)
            retried = False
            if return_to_first:
                terminal.write(b'\x1b[A' * 9)
                terminal.read_until(b'PRIORITY_IMAGE_READY_0', timeout=2)
                retried = True
            terminal.write(b'q')
            terminal.read_until(b'PRIORITY_METRICS=')
            if terminal.wait() != 0:
                raise AssertionError('priority UI exited with an error')
            stats = json.loads(terminal.output.split(b'PRIORITY_METRICS=',1)[1].splitlines()[0])
            return {'navigation':navigation,'selected_body_ms':round(body_ms,2),
                    'selected_image_command_ms':round(image_ms,2),'obsolete_helpers_finished':obsolete_finished,
                    'cancelled_post_retried':retried,'resource_warning':b'ResourceWarning' in terminal.output,
                    **stats,'scope':'Local 2.5-second helpers, bounded HTTP stub, actual sips and curses/PTY; image-command timing, not native rendering/network.'}


class PreviewJobTests(unittest.TestCase):
    def test_queued_obsolete_job_is_rejected_before_work(self):
        manager = previews.PreviewProcesses()
        manager.keep({'current'})
        with mock.patch.object(dashboard,'materialize_image',side_effect=AssertionError('stale work')):
            with self.assertRaises(previews.PreviewCancelled):
                manager.prepare('old',dashboard.materialize_image,'url',Path('/unused'))
        self.assertFalse(manager._jobs)
        manager.close()

    def test_successful_job_releases_token_and_preserves_current_interest(self):
        manager, references = previews.PreviewProcesses(), []
        manager.keep({'current','next'})
        def prepare(url,directory,job):
            job.check()
            references.append(weakref.ref(job))
            self.assertEqual(job.identity,'current')
            return 'prepared'
        self.assertEqual(manager.prepare('current',prepare,'url',Path('/unused')),'prepared')
        gc.collect()
        self.assertFalse(manager._jobs)
        self.assertIsNone(references[0]())
        self.assertEqual(manager._wanted,{'current','next'})
        manager.close()

    def test_cancelled_job_cannot_launch_a_later_helper(self):
        manager = previews.PreviewProcesses()
        manager.keep({'old'})
        def prepare(url,directory,job):
            manager.keep({'new'})
            return job(['ignored'],timeout=1)
        with mock.patch.object(previews.subprocess,'Popen',side_effect=AssertionError('spawned')):
            with self.assertRaises(previews.PreviewCancelled):
                manager.prepare('old',prepare,'url',Path('/unused'))
        self.assertFalse(manager._jobs)
        manager.close()

    def test_returning_to_cancelled_identity_gets_a_fresh_token(self):
        manager, started, release = previews.PreviewProcesses(),threading.Event(),threading.Event()
        tokens, errors = [],[]
        manager.keep({'old'})
        def prepare(url,directory,job):
            tokens.append(job)
            started.set()
            release.wait(2)
            job.check()
        def execute():
            try: manager.prepare('old',prepare,'url',Path('/unused'))
            except BaseException as error: errors.append(error)
        thread=threading.Thread(target=execute)
        try:
            thread.start()
            self.assertTrue(started.wait(1))
            manager.keep({'new'})
            manager.keep({'old'})
            release.set()
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertIsInstance(errors[0],previews.PreviewCancelled)
            def retry(url,directory,job):
                self.assertIsNot(job,tokens[0])
                self.assertFalse(job.cancelled.is_set())
                job.check()
                return 'retried'
            self.assertEqual(manager.prepare('old',retry,'url',Path('/unused')),'retried')
        finally:
            release.set()
            manager.close()
            thread.join(2)

    def test_repeated_stop_does_not_signal_an_exiting_group_again(self):
        process=mock.Mock(pid=123)
        with mock.patch.object(previews.os,'killpg',side_effect=[None,PermissionError('second signal')]) as signal_group:
            previews.PreviewProcesses._stop(process)
            previews.PreviewProcesses._stop(process)
            self.assertEqual(signal_group.call_count,1)

    def test_many_interest_changes_do_not_retain_completed_jobs(self):
        manager,references=previews.PreviewProcesses(),[]
        def prepare(url,directory,job):
            references.append(weakref.ref(job))
            return url
        for index in range(200):
            identity=str(index)
            manager.keep({identity,str(index+1)})
            manager.prepare(identity,prepare,identity,Path('/unused'))
        gc.collect()
        self.assertEqual(len(manager._wanted),2)
        self.assertFalse(manager._jobs)
        self.assertTrue(all(reference() is None for reference in references))
        manager.close()

    def test_cancelled_metadata_does_not_start_a_new_poster_fetch(self):
        with tempfile.TemporaryDirectory() as directory:
            manager=previews.PreviewProcesses()
            manager.keep({'old'})
            def metadata(*args,**kwargs):
                manager.keep({'new'})
                return subprocess.CompletedProcess([],0,stdout='{"thumbnail":"https://example.com/poster.jpg"}',stderr='')
            with mock.patch.object(manager,'run',side_effect=metadata), \
                 mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('fetch')):
                with self.assertRaises(previews.PreviewCancelled):
                    manager.prepare('old',dashboard.materialize_image,'poster:https://example.com/video',Path(directory))
            self.assertEqual(list(Path(directory).iterdir()),[])
            self.assertFalse(manager._jobs)
            manager.close()

    def test_cancelled_fetch_result_is_not_published(self):
        with tempfile.TemporaryDirectory() as directory:
            manager,started,release=previews.PreviewProcesses(),threading.Event(),threading.Event()
            manager.keep({'old'})
            errors=[]
            def fetch(*args):
                started.set()
                release.wait(2)
                return png(20,30)
            def execute():
                try: manager.prepare('old',dashboard.materialize_image,'https://example.com/image.png',Path(directory))
                except BaseException as error: errors.append(error)
            thread=threading.Thread(target=execute)
            try:
                with mock.patch.object(dashboard,'fetch_image_bytes',side_effect=fetch):
                    thread.start()
                    self.assertTrue(started.wait(1))
                    manager.keep({'new'})
                    self.assertTrue(thread.is_alive(),'controlled callback is held until release')
                    release.set()
                    thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertIsInstance(errors[0],previews.PreviewCancelled)
                self.assertEqual(list(Path(directory).iterdir()),[])
                self.assertFalse(manager._jobs)
            finally:
                release.set()
                manager.close()
                thread.join(2)


@unittest.skipUnless(os.name=='posix','requires POSIX groups and PTY')
class LiveJobPriorityTests(unittest.TestCase):
    def test_only_offscreen_helper_is_stopped_and_nearby_helper_keeps_running(self):
        with tempfile.TemporaryDirectory() as directory:
            manager,errors=previews.PreviewProcesses(),{}
            manager.keep({'old','nearby'})
            paths={identity:Path(directory)/(identity+'.json') for identity in ('old','nearby')}
            def execute(identity):
                def prepare(url,directory,job):
                    return job([sys.executable,'-c',pulse(paths[identity],identity)],timeout=8)
                try: manager.prepare(identity,prepare,identity,Path(directory))
                except BaseException as error: errors[identity]=error
            threads={identity:threading.Thread(target=execute,args=(identity,)) for identity in paths}
            try:
                for thread in threads.values(): thread.start()
                states={identity:wait_for_file(path) for identity,path in paths.items()}
                manager.keep({'nearby'})
                threads['old'].join(2)
                self.assertFalse(threads['old'].is_alive())
                self.assertIsInstance(errors['old'],previews.PreviewCancelled)
                self.assertTrue(threads['nearby'].is_alive())
                os.kill(states['nearby']['pid'],0)
                self.assertEqual(len(manager._jobs),1)
                manager.keep({'nearby'})
                manager.close()
                threads['nearby'].join(2)
                self.assertFalse(threads['nearby'].is_alive())
                self.assertFalse(manager._jobs)
                self.assertFalse(manager._active)
            finally:
                manager.close()
                for thread in threads.values(): thread.join(2)

    def assert_probe(self,**kwargs):
        result=priority_probe(**kwargs)
        self.assertEqual(result['obsolete_helpers_finished'],0)
        self.assertLessEqual(result['pending'],dashboard.MAX_IMAGES_PREFETCHED)
        self.assertLessEqual(result['jobs'],2)
        self.assertEqual(result['image_errors'],0,'supersession poisoned future retries')
        self.assertTrue(result['workers_closed'])
        self.assertFalse(result['resource_warning'])
        return result

    def test_arrow_navigation_frees_slots_before_obsolete_helpers_finish(self):
        self.assert_probe(navigation='arrows')

    def test_mouse_wheel_navigation_frees_the_same_slots(self):
        self.assert_probe(navigation='wheel')

    def test_returning_to_cancelled_post_retries_without_unavailable_error(self):
        self.assertTrue(self.assert_probe(return_to_first=True)['cancelled_post_retried'])


if __name__=='__main__':
    unittest.main()
