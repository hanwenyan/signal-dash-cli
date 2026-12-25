"""Finite generated Unread input-to-readable probe; no native terminal/network."""
import argparse
import contextlib
from collections import deque
import curses
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
from item_store import BodyStore
from test_dashboard import GridWindow

NOW = 1791676800


def run(records=15000, source_count=40, steps=12):
    if not (1 <= source_count <= 100 and source_count * (steps + 2) <= records <= 50000 and 1 <= steps <= 80):
        raise ValueError('use 1..100 sources, 1..80 steps and enough records, at most 50000')
    workers, samples = [], []
    state = {'readable': False, 'pending': None, 'expected': 0}
    sources = [{'id': f'fixture-{number}', 'title': f'Fixture {number}', 'type': 'rss',
                'url': f'https://fixture.invalid/{number}.rss'} for number in range(source_count)]

    class IdleSourceWorker:
        def __init__(self, *args, on_close=None, max_pending=3, **kwargs):
            self.pending, self.closed, self.threads = set(), False, []
            self.max_pending, self.on_close = max_pending, on_close
        def submit(self, key, *args, **kwargs):
            if self.closed or key in self.pending or len(self.pending) >= self.max_pending:
                return False
            self.pending.add(key)
            return True
        def poll(self, limit=None): return []
        def close(self):
            if not self.closed:
                self.closed = True
                self.pending.clear()
                if self.on_close:
                    self.on_close()

    real_worker = dashboard.BackgroundWorker
    def worker_factory(*args, **kwargs):
        worker = IdleSourceWorker(*args, **kwargs) if not workers else real_worker(*args, **kwargs)
        workers.append(worker)
        return worker

    class InputWindow(GridWindow):
        def __init__(self):
            super().__init__(180, 40)
            self.commands = deque([curses.KEY_RIGHT, *[ord('j')] * steps, ord('q')])
            self.deadline = time.monotonic() + 30
        def timeout(self, value): pass
        def keypad(self, value): pass
        def clearok(self, value): pass
        def refresh(self): pass
        def getch(self):
            if time.monotonic() >= self.deadline:
                raise AssertionError('finite input/read workload did not settle')
            if not state['readable']:
                time.sleep(.001)
                return -1
            if not self.commands:
                raise AssertionError('quit did not finish')
            key = self.commands.popleft()
            if key == ord('j'):
                state['expected'] += source_count
                state['pending'] = (time.perf_counter(), time.thread_time(), store.cache_stats())
            return key

    with tempfile.TemporaryDirectory(prefix='signal-dash-unread-input-') as directory, \
         contextlib.closing(dashboard.open_cache(Path(directory) / 'generated.sqlite3')) as connection, \
         mock.patch.object(dashboard.time, 'time', return_value=NOW), \
         contextlib.ExitStack() as stack:
        for number, source in enumerate(sources):
            dashboard.cache_items(connection, source['id'], [
                {'title': f'Post #{index}', 'url': f'https://fixture.invalid/story/{index // 3}',
                 'published': '2026-10-10T00:00:00Z', 'body': f'OWN_{index}_COMPLETE_END', '_kind': 'feed'}
                for index in range(number, records, source_count)], 30)
        with contextlib.closing(BodyStore(connection)) as bodies, \
             contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
            for source in sources:
                source['_items'] = store.rows(source_id=source['id'], raw=True)
                source['_display_items'] = store.rows(source_id=source['id'])
            virtual = [{'id': '__' + view + '__', 'title': title, 'type': 'combined', 'view': view,
                        '_items': store.rows(view=view) if view != 'health' else []}
                       for view, title in dashboard.VIRTUAL_VIEWS]
            virtual.sort(key=lambda source: source['view'] != 'unread')
            sources[:0] = virtual
            original_draw = dashboard.draw
            def draw(*args, **kwargs):
                result = original_draw(*args, **kwargs)
                state['readable'] = args[13].readable
                if state['readable']:
                    row = args[3][args[4]]
                    assert row['title'] == f'Post #{state["expected"]}'
                    assert f'OWN_{state["expected"]}_COMPLETE_END' in '\n'.join(line for line, _ in args[13].lines)
                    if state['pending'] is not None:
                        wall, cpu, before = state['pending']
                        stats = store.cache_stats()
                        samples.append({'wall_ms': (time.perf_counter() - wall) * 1000,
                                        'cpu_ms': (time.thread_time() - cpu) * 1000,
                                        'page_queries': stats['page_queries'] - before['page_queries'],
                                        'decoded_rows': stats['decoded_rows'] - before['decoded_rows']})
                        state['pending'] = None
                return result
            for name, value in (('draw', draw), ('BackgroundWorker', worker_factory)):
                stack.enter_context(mock.patch.object(dashboard, name, value))
            stack.enter_context(mock.patch.object(dashboard, 'InlineImage'))
            stack.enter_context(mock.patch.object(dashboard, 'clear_terminal_graphics'))
            stack.enter_context(mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')))
            stack.enter_context(mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True))
            try:
                dashboard._run_ui(InputWindow(), sources, connection, 'Generated Unread input.', bodies, store)
            finally:
                for worker in workers:
                    worker.close()
                    for thread in worker.threads:
                        thread.join(2)
                dashboard.clear_content_caches()
            assert len(samples) == steps and state['pending'] is None
            assert all(worker.closed and not worker.pending and not any(thread.is_alive() for thread in worker.threads)
                       for worker in workers)
            assert store.counts() == store._count_values()
            assert connection.execute('SELECT COUNT(*) FROM items').fetchone()[0] == records
            stats = store.cache_stats()
            assert stats['entries'] <= stats['max_entries'] and stats['estimated_bytes'] <= stats['max_bytes']
            signature = hashlib.sha256(repr(connection.execute(
                'SELECT source_id,item_id,position,data,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall()).encode()).hexdigest()
            counts_hash = hashlib.sha256(repr(store.counts()).encode()).hexdigest()
            return {'records': records, 'sources': source_count, 'steps': steps, 'samples': samples,
                    'median_wall_ms': statistics.median(sample['wall_ms'] for sample in samples),
                    'median_cpu_ms': statistics.median(sample['cpu_ms'] for sample in samples),
                    'mean_wall_ms': statistics.mean(sample['wall_ms'] for sample in samples),
                    'p95_wall_ms': sorted(sample['wall_ms'] for sample in samples)[min(steps - 1, int(steps * .95))],
                    'max_wall_ms': max(sample['wall_ms'] for sample in samples),
                    'page_queries': sum(sample['page_queries'] for sample in samples),
                    'decoded_rows': sum(sample['decoded_rows'] for sample in samples),
                    'archive_and_flags_sha256': signature, 'counts_sha256': counts_hash,
                    'full_count_parity': True, 'complete_own_bodies': True, 'workers_closed': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--records', type=int, default=15000)
    parser.add_argument('--sources', type=int, default=40)
    parser.add_argument('--steps', type=int, default=12)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = run(args.records, args.sources, args.steps)
    report['scope'] = 'Generated fixed-work input/draw loop with real reader workers and idle source worker. Not native Ghostty, public network, RSS or all-day proof.'
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({key: value for key, value in report.items() if key != 'samples'}, indent=2))


if __name__ == '__main__':
    main()
