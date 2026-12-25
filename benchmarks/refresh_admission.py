#!/usr/bin/env python3
"""Finite scheduler/real-worker admission check; generated jobs, no network.

The preceding scheduler file can be supplied for a paired comparison. Delays
are injected fixture waits, not public request or native terminal measurements.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import statistics
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
import refresh_schedule


def exercise(schedule_type, slow_count, delay_ms):
    sources = [{'id':f'slow-{index}', 'type':'rss', 'refresh_minutes':'30'} for index in range(slow_count)]
    targets = ('model', 'finance', 'frequent-feed')
    sources += [{'id':identity, 'type':'rss', 'refresh_minutes':cadence}
                for identity, cadence in zip(targets, ('5','15','5'))]
    started = {}
    guard = threading.Lock()
    active = peak = 0
    reference = time.perf_counter()

    def fetch(config, state, force):
        nonlocal active, peak
        identity = config['id']
        assert not state or all(not value for value in state.values())
        assert force is False
        with guard:
            assert identity not in started, 'duplicate periodic job'
            started[identity] = (time.perf_counter()-reference)*1000
            active += 1
            peak = max(peak, active)
        try:
            if identity.startswith('slow-'):
                threading.Event().wait(delay_ms/1000)
            return identity
        finally:
            with guard:
                active -= 1

    schedule = schedule_type(sources,fetch=fetch,interval=dashboard.refresh_interval,
                             remote_types=dashboard.REMOTE_SOURCE_TYPES,
                             http_fields=dashboard.HTTP_STATE_FIELDS,now=0)
    worker = dashboard.BackgroundWorker(concurrency=3,max_pending=3)
    completed = []
    pending_peak = 0
    deadline = time.monotonic()+5
    try:
        while len(completed)<len(sources):
            assert time.monotonic()<deadline, 'fixture did not finish'
            schedule.submit_due(worker,now=1)
            pending_peak = max(pending_peak,len(worker.pending))
            for result in worker.poll(limit=1):
                assert not result.error and result.value==result.key[1]
                completed.append(result.key[1])
                schedule.finished(result.key[1],'',now=1)
            assert len(worker.pending)<=3
            time.sleep(.001)
        assert set(completed)=={source['id'] for source in sources}
        assert len(completed)==len(set(completed))
        assert len(started)==len(sources)
        assert not schedule.manual
    finally:
        worker.close()
        for thread in worker.threads:
            thread.join(2)
            assert not thread.is_alive(), 'worker survived fixture cleanup'
    return {'first_three_started':sorted(started,key=started.get)[:3],
            'target_start_ms':{identity:round(started[identity],3) for identity in targets},
            'completed':len(completed), 'peak_active':peak,'peak_pending':pending_peak,
            'workers_closed':worker.closed and not worker.pending}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scheduler',type=Path,help='Explicit local preceding scheduler snapshot')
    parser.add_argument('--slow-sources',type=int,default=9)
    parser.add_argument('--delay-ms',type=int,default=100)
    parser.add_argument('--samples',type=int,default=3)
    parser.add_argument('--output',type=Path)
    args = parser.parse_args()
    if not 3<=args.slow_sources<=30 or not 1<=args.delay_ms<=200 or not 1<=args.samples<=5:
        parser.error('use 3..30 slow jobs, 1..200 ms delay and 1..5 samples')
    module = refresh_schedule
    if args.scheduler:
        spec = importlib.util.spec_from_file_location('admission_baseline',args.scheduler.resolve())
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    samples = [exercise(module.RefreshSchedule,args.slow_sources,args.delay_ms) for _ in range(args.samples)]
    result = {'python':sys.version.split()[0], 'slow_sources':args.slow_sources,'injected_delay_ms':args.delay_ms,
              'scheduler_sha256':hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest(),
              'samples':samples,
              'median_target_start_ms':{identity:round(statistics.median(row['target_start_ms'][identity] for row in samples),3)
                                        for identity in ('model','finance','frequent-feed')},
              'scope':'Generated jobs through current three-thread bounded worker and selected scheduler. No HTTP, '
                      'accounts, config/cache, bodies or media. Not public-network latency, native Ghostty or leak proof.'}
    rendered = json.dumps(result,indent=2)+'\n'
    if args.output:
        args.output.write_text(rendered)
    print(rendered,end='')


if __name__=='__main__':
    main()
