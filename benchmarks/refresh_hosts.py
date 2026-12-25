#!/usr/bin/env python3
"""Finite generated source-slot check; no HTTP, config, cache, accounts or media."""
import argparse
from collections import Counter
import json
from pathlib import Path
import statistics
import sys
import tempfile
import threading
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard
import refresh_schedule


def sample(hold):
    rows = [{'id':identity,'type':'rss','url':f'https://{host}/{identity}','refresh_minutes':cadence}
            for identity,host,cadence in (('one','bridge.invalid','30'),('two','bridge.invalid','30'),
                                          ('three','bridge.invalid','30'),('model','lab.invalid','5'))]
    release,model = threading.Event(),threading.Event()
    calls,times = [],{}
    lock = threading.Lock()
    before_threads = threading.active_count()
    def fetch(config,*args):
        identity = config['id']
        with lock:
            calls.append(identity)
        if identity == 'model':
            times['model'] = time.perf_counter()
            times['before_release'] = not release.is_set()
            model.set()
        else:
            assert release.wait(2),'owned hold not released'
        return dashboard.SourceRefresh([])
    schedule = refresh_schedule.RefreshSchedule(rows,fetch=fetch,interval=dashboard.refresh_interval,
        remote_types={'rss'},http_fields=(),now=0)
    for identity in ('one','two','three'):
        schedule.queue_manual(identity)
    worker = dashboard.BackgroundWorker(concurrency=3,max_pending=3)
    peak = same_host_peak = 0
    started = time.perf_counter()
    def observe():
        nonlocal peak,same_host_peak
        peak = max(peak,len(worker.pending))
        same_host_peak = max(same_host_peak,sum(identity!='model' for kind,identity in worker.pending))
    try:
        schedule.submit_due(worker,now=0)
        observe()
        deadline = time.monotonic()+3
        while time.monotonic()<deadline:
            if time.perf_counter()-started>=hold:
                release.set()
            for result in worker.poll():
                assert not result.error,result.error
                schedule.finished(result.key[1],'',now=1)
            schedule.submit_due(worker,now=1)
            observe()
            if model.is_set() and len(calls)==4 and not worker.pending:
                break
            time.sleep(.001)
        assert model.is_set() and Counter(calls)==Counter(row['id'] for row in rows)
        assert not worker.pending and not schedule.manual
    finally:
        release.set()
        worker.close()
        for thread in worker.threads:
            thread.join(2)
        assert not any(thread.is_alive() for thread in worker.threads)
    return {'model_start_ms':round((times['model']-started)*1000,3),
            'model_before_release':times['before_release'],'peak_source_pending':peak,
            'peak_same_host_pending':same_host_peak,'all_four_once':True,
            'thread_count_after_matches_before':threading.active_count()==before_threads}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples',type=int,default=5)
    parser.add_argument('--hold-ms',type=float,default=150)
    parser.add_argument('--expect',choices=('baseline','fair'),default='fair')
    parser.add_argument('--output',type=Path)
    args = parser.parse_args()
    if not 1<=args.samples<=20 or not 10<=args.hold_ms<=500:
        parser.error('samples must be 1-20 and hold-ms 10-500')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('--output must be inside the system temporary directory')
    samples = [sample(args.hold_ms/1000) for _ in range(args.samples)]
    expected = args.expect=='fair'
    assert all(row['model_before_release']==expected for row in samples)
    assert all(row['peak_source_pending']<=3 and row['thread_count_after_matches_before'] for row in samples)
    assert all(row['peak_same_host_pending']==(2 if expected else 3) for row in samples)
    report = {'policy':args.expect,'max_host_pending':getattr(refresh_schedule,'MAX_HOST_PENDING',None),
              'hold_ms':args.hold_ms,'samples':samples,
              'median_model_start_ms':round(statistics.median(row['model_start_ms'] for row in samples),3),
              'scope':'Generated held metadata functions and real background workers. No HTTP or user cache. '
                      'Measures source admission, not live latency, native input/paint or sustained coverage.'}
    output = json.dumps(report,indent=2)+'\n'
    if args.output:
        args.output.write_text(output)
    print(output,end='')


if __name__=='__main__':
    main()
