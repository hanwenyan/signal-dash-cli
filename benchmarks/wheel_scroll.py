"""Owned curses scroll bursts during controlled source stalls/completions.

Disposable config/cache only. Source jobs use a bounded fixture gate, not HTTP.
Timings cover decoded-input to actual curses draw, not native Ghostty paint.
"""
import argparse
import contextlib
import json
import os
from pathlib import Path
import select
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
from test_dashboard import TerminalHarness


def send_burst(terminal, payload, timeout=15):
    """Pump both PTY directions: a blocking long write can deadlock on redraws."""
    blocking = os.get_blocking(terminal.master)
    deadline, sent = time.monotonic() + timeout, 0
    os.set_blocking(terminal.master, False)
    try:
        while sent < len(payload):
            if time.monotonic() >= deadline:
                raise TimeoutError('owned PTY burst sender exceeded its deadline')
            readable, writable, _ = select.select([terminal.master], [terminal.master], [], .05)
            if readable:
                try:
                    terminal.output.extend(os.read(terminal.master, 65536))
                except BlockingIOError:
                    pass
            if writable:
                try:
                    sent += os.write(terminal.master, payload[sent:sent+128])
                except BlockingIOError:
                    pass
    finally:
        os.set_blocking(terminal.master, blocking)


def scroll_probe(events=9, rows=500, completing=False):
    if not 1 <= events <= 100 or not 301 <= rows <= 3000:
        raise ValueError('use 1..100 wheel events and 301..3000 generated rows per source')
    with tempfile.TemporaryDirectory(prefix='signal-dash-wheel-') as directory:
        root = Path(directory)
        config, cache = root / 'fixture.toml', root / 'fixture.sqlite3'
        identities = ('active-a', 'active-b', 'active-c')
        config.write_text(''.join(
            f'[[sources]]\nid="{identity}"\ntitle="{identity}"\ntype="rss"\n'
            # Keep the full three-slot load: these represent independent
            # servers, not three feeds subject to one host's admission cap.
            f'url="https://{identity}.fixture.invalid/{identity}"\ngroup=""\n'
            for identity in identities))
        with contextlib.closing(dashboard.open_cache(cache)) as connection:
            for identity in identities:
                dashboard.cache_items(connection, identity, [
                    {'title': f'Story {index:04}', 'body': f'BODY_{identity}_{index:04}',
                     'url': f'https://fixture.invalid/{identity}/{index}', '_kind': 'feed'}
                    for index in range(rows)])
        bootstrap = f'''
import dashboard, json, threading, time
gate, workers = threading.Event(), []
stats = {{'events':0, 'started':None, 'selected':0, 'top':0, 'pending_on_first_wheel':0,
          'commits':0, 'draw_ms':[], 'input_to_draw_ms':None, 'commit_ms':[]}}
rows, completing = {rows!r}, {completing!r}
original_init = dashboard.BackgroundWorker.__init__
original_read = dashboard.InputReader.read
original_draw = dashboard.draw
original_commit = dashboard.commit_source_refresh
reported = False
def init(self, *args, **kwargs):
    original_init(self, *args, **kwargs)
    workers.append(self)
def refresh(source, *args):
    items = [{{'title':f'Story {{index:04}}', 'body':f'REFRESHED_{{source["id"]}}_{{index:04}}',
              'url':f'https://fixture.invalid/{{source["id"]}}/{{index}}', '_kind':'feed'}}
             for index in range(rows)]
    prepared = dashboard.prepare_cache_items(source['id'], items)
    if not gate.wait(10):
        raise RuntimeError('controlled refresh gate expired')
    return dashboard.SourceRefresh(prepared, attempt_key=dashboard.source_request_key(source))
def read(self, *args, **kwargs):
    key = original_read(self, *args, **kwargs)
    if isinstance(key, dashboard.MouseEvent) and key.wheel:
        if stats['started'] is None:
            stats['started'] = time.perf_counter()
            stats['pending_on_first_wheel'] = sum(
                sum(key[0]=='refresh' for key in worker.pending) for worker in workers)
            if completing:
                gate.set()
        stats['events'] += 1
    return key
def commit(*args, **kwargs):
    started = time.perf_counter()
    result = original_commit(*args, **kwargs)
    stats['commits'] += 1
    stats['commit_ms'].append((time.perf_counter()-started)*1000)
    return result
def draw(*args, **kwargs):
    global reported
    started = time.perf_counter()
    result = original_draw(*args, **kwargs)
    if stats['started'] is not None and args[3]:
        stats['selected'] = int(args[3][args[4]]['title'].split()[-1])
        stats['top'] = kwargs.get('items_top') or 0
        stats['draw_ms'].append((time.perf_counter()-started)*1000)
        stats['input_to_draw_ms'] = (time.perf_counter()-stats['started'])*1000
        if stats['events']=={events!r} and (not completing or stats['commits']==3) and not reported:
            reported = True
            print('WHEEL_BURST_READY', flush=True)
    return result
dashboard.BackgroundWorker.__init__, dashboard.InputReader.read = init, read
dashboard.refresh_prepared_source, dashboard.commit_source_refresh = refresh, commit
dashboard.draw = draw
try:
    dashboard.main()
finally:
    gate.set()
    for worker in workers:
        for thread in worker.threads:
            thread.join(2)
    stats['live_worker_threads_after_close'] = sum(thread.is_alive() for worker in workers for thread in worker.threads)
    print('WHEEL_METRICS=' + json.dumps(stats), flush=True)
'''
        with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
            terminal.read_until(b'TODAY')
            terminal.select_source('active-a')
            terminal.read_until(b'BODY_active-a_0000')
            started = time.perf_counter()
            send_burst(terminal, b'\x1b[<65;45;10M' * events)
            terminal.read_until(b'WHEEL_BURST_READY', timeout=15)
            burst_to_ack_ms = (time.perf_counter() - started) * 1000
            terminal.write(b'q')
            terminal.read_until(b'WHEEL_METRICS=', timeout=10)
            assert terminal.wait() == 0, 'owned reader did not exit cleanly'
            stats = json.loads(terminal.output.split(b'WHEEL_METRICS=', 1)[1].splitlines()[0])
        assert stats['events'] == events and stats['pending_on_first_wheel'] == 3
        assert stats['live_worker_threads_after_close'] == 0
        assert stats['commits'] == (3 if completing else 0)
        with contextlib.closing(dashboard.open_cache(cache)) as connection:
            read_count = connection.execute('SELECT COUNT(*) FROM items WHERE read=1').fetchone()[0]
        expected_top = min(events * 3, rows - 36)
        return {'mode': 'completing' if completing else 'stalled', 'events': events,
                'rows_per_source': rows, 'expected_top': expected_top, 'top': stats['top'],
                'selected': stats['selected'], 'read_count': read_count, 'motion_preserved': stats['top']==expected_top,
                'gesture_draws': len(stats['draw_ms']),
                'draw_median_ms': round(statistics.median(stats['draw_ms']), 3),
                'draw_max_ms': round(max(stats['draw_ms']), 3),
                'commit_max_ms': round(max(stats['commit_ms'], default=0), 3),
                'decoded_input_to_final_draw_ms': round(stats['input_to_draw_ms'], 3),
                'burst_to_fixture_ack_ms': round(burst_to_ack_ms, 3),
                'pending_sources': 3, 'commits': stats['commits'], 'live_workers_after_close': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expect', choices=('fixed', 'baseline'), default='fixed')
    parser.add_argument('--samples', type=int, default=1)
    args = parser.parse_args()
    if not 1 <= args.samples <= 3:
        parser.error('--samples must be 1..3')
    results = [scroll_probe(events, completing=completing)
               for _ in range(args.samples) for events, completing in ((9, False), (9, True), (90, True))]
    if args.expect == 'fixed':
        assert all(row['motion_preserved'] for row in results), 'wheel motion was dropped'
    print(json.dumps({'python': sys.version.split()[0], 'cases': results,
                     'scope':'Finite generated rows, bounded fixture jobs and owned curses PTY. '
                             'No private config/cache, network, media, native Ghostty paint or hours-long resource proof.'}, indent=2))


if __name__ == '__main__':
    main()
