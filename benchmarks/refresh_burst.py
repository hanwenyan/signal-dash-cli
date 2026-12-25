#!/usr/bin/env python3
"""Controlled ready-source burst through the actual curses UI loop.

Immediate fake I/O results and an optional injected write delay expose batching;
they are not native Ghostty/input/network timing. Full bodies and SQL are real,
in a disposable cache; input pulses are synthesized and no media is downloaded.
"""
import argparse
from collections import deque
import contextlib
import curses
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest import mock

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo',type=Path,default=Path(__file__).resolve().parents[1])
parser.add_argument('--sources',type=int,default=28)
parser.add_argument('--items',type=int,default=120)
parser.add_argument('--write-delay-ms',type=float,default=2)
args = parser.parse_args()
if not 2<=args.sources<=40 or not 1<=args.items<=1287 or not 0<=args.write_delay_ms<=20:
    parser.error('sources 2..40, items 1..1287, write delay 0..20ms')
sys.path.insert(0,str(args.repo.resolve()))
import item_cache
import dashboard
from item_store import BodyStore
from test_dashboard import GridWindow

NOW = 1791676800
sources = [{'id':f'feed-{i:02}','title':f'Feed {i:02}','type':'rss',
            # Independent hosts exercise the global source budget; the
            # same-host limit has its own held-provider benchmark.
            'url':f'https://feed-{i:02}.fixture.invalid/{i}/feed','refresh_minutes':'5','_items':[]} for i in range(args.sources)]
updates = {}
for source in sources:
    items = [{'source':source['title'],'title':f'Post {i:04}',
              'body':f'<p>OWN_{source["id"]}_{i:04}_COMPLETE_END</p>',
              'url':f'https://fixture.invalid/{source["id"]}/{i}','published':'2026-10-11T00:00:00Z','_kind':'feed'}
             for i in range(args.items)]
    updates[source['id']] = dashboard.SourceRefresh(dashboard.prepare_cache_items(source['id'],items),'fixture','','','fixture','fixture')
committed,workers,input_pulses,frame_commits = [],[],[],[]
original = dashboard.cache_items

class ImmediateWorker:
    def __init__(self,concurrency=1,on_close=None,max_pending=None,*,daemon=True):
        self.pending,self.ready,self.closed,self.max_pending = set(),deque(),False,max_pending
        self.threads,self.on_close,self.peak = [],on_close,0
        workers.append(self)
    def submit(self,key,function,*values,replace_queued=False):
        if self.closed or key in self.pending or (self.max_pending is not None and len(self.pending)>=self.max_pending):
            return False
        self.pending.add(key)
        self.peak = max(self.peak,len(self.pending))
        self.ready.append(dashboard.WorkResult(key,updates[key[1]],''))
        return True
    def poll(self,limit=None):
        result = []
        while self.ready and (limit is None or len(result)<limit):
            row = self.ready.popleft()
            self.pending.discard(row.key)
            result.append(row)
        return result
    def close(self):
        if self.closed:
            return
        self.closed = True
        self.pending.clear()
        self.ready.clear()
        if self.on_close:
            self.on_close()

class PulseWindow(GridWindow):
    def __init__(self):
        super().__init__(180,40)
        self.last_refresh = time.perf_counter()
        self.previous_commits = 0
        self.calls = 0
    def timeout(self,value): pass
    def keypad(self,value): pass
    def clearok(self,value): pass
    def refresh(self):
        now = time.perf_counter()
        input_pulses.append((now-self.last_refresh)*1000)
        self.last_refresh = now
        frame_commits.append(len(committed)-self.previous_commits)
        self.previous_commits = len(committed)
    def getch(self):
        self.calls += 1
        assert self.calls<args.sources*4+20,'source admission stalled under continuous keyboard input'
        return ord('q') if len(committed)==args.sources else ord('j')

def commit(connection,identity,*values,**options):
    if args.write_delay_ms:
        time.sleep(args.write_delay_ms/1000)
    original(connection,identity,*values,**options)
    committed.append(identity)

with tempfile.TemporaryDirectory(prefix='signal-dash-refresh-burst-') as directory, \
        contextlib.closing(dashboard.open_cache(Path(directory)/'fixture.sqlite3')) as connection, \
        contextlib.ExitStack() as stack:
    stack.enter_context(mock.patch.object(dashboard.time,'time',return_value=NOW))
    stack.enter_context(mock.patch.object(dashboard.time,'monotonic',return_value=100))
    stack.enter_context(mock.patch.object(dashboard,'BackgroundWorker',ImmediateWorker))
    stack.enter_context(mock.patch.object(item_cache,'cache_items',side_effect=commit))
    stack.enter_context(mock.patch.object(dashboard,'InlineImage'))
    stack.enter_context(mock.patch.object(dashboard,'clear_terminal_graphics'))
    stack.enter_context(mock.patch.object(curses,'ACS_HLINE',0,create=True))
    stack.enter_context(mock.patch.object(curses,'ACS_VLINE',0,create=True))
    stack.enter_context(mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('live request')))
    with contextlib.closing(BodyStore(connection)) as bodies, \
            contextlib.closing(dashboard.make_queue_store(connection,sources,bodies)) as store:
        for source in sources:
            source['_items'] = store.rows(source_id=source['id'],raw=True)
            source['_display_items'] = store.rows(source_id=source['id'])
        sources[:0] = [{'id':f'__{view}__','title':title,'type':'combined','view':view,
                       '_items':store.rows(view=view) if view!='health' else []}
                       for view,title in dashboard.VIRTUAL_VIEWS]
        window = PulseWindow()
        dashboard._run_ui(window,sources,connection,'Controlled ready-source review',bodies,store)
    assert committed==[f'feed-{i:02}' for i in range(args.sources)]
    assert connection.execute('SELECT COUNT(*) FROM items').fetchone()[0]==args.sources*args.items
    digest = hashlib.sha256()
    for row in connection.execute('SELECT * FROM items ORDER BY source_id,item_id'):
        digest.update(repr(row).encode())
    assert len(workers)==3 and all(worker.closed for worker in workers)
    report = {'python':sys.version.split()[0],'sources':args.sources,'items_per_source':args.items,
              'injected_write_delay_ms':args.write_delay_ms,'input_pulses':len(input_pulses),
              'max_commits_between_input':max(frame_commits),'max_pulse_ms':max(input_pulses),
              'source_peak_pending':workers[0].peak,'all_sources_reached_during_continuous_input':True,
              'original_complete_rows_sha256':digest.hexdigest(),
              'all_workers_closed':True,'scope':'Controlled fake-ready sources and synthesized key input through actual UI loop '
              'with paginated queues and lazy complete bodies; real disposable SQLite, optional injected delay. '
              'Not native Ghostty latency, network, FPS or process RSS.'}
dashboard.clear_content_caches()
print(json.dumps(report,indent=2))
