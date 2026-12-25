#!/usr/bin/env python3
"""Finite source-refresh badge probe; generated archives and disposable caches.

The old and new code paths share the same prepared import. Timings separate
source SQL from badge maintenance; they are not native terminal input latency.
"""
import argparse
import contextlib
from datetime import datetime, timezone
import gc
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
import tracemalloc
from unittest import mock
import weakref

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
parser.add_argument('--counts', type=int, nargs='+', default=[5000, 15000, 50000])
parser.add_argument('--sources', type=int, default=28)
parser.add_argument('--repetitions', type=int, default=3)
parser.add_argument('--cycles', type=int, default=0, help='optional finite badge-cache allocation cycles, separate from timings')
parser.add_argument('--output', type=Path)
args = parser.parse_args()
if (not 2 <= args.sources <= 100 or not 1 <= args.repetitions <= 10 or not 0 <= args.cycles <= 100 or
        any(not args.sources <= count <= 50000 for count in args.counts)):
    parser.error('use 2..100 sources, 1..10 repetitions and source-count..50000 records')
sys.path.insert(0, str(args.repo.resolve()))
import dashboard
from benchmarks.queue_counts import seed, NOW, native_allocator
from item_store import BodyStore


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def probe(count):
    with tempfile.TemporaryDirectory(prefix='signal-dash-refresh-count-probe-') as directory, \
            contextlib.closing(dashboard.open_cache(Path(directory) / 'fixture.sqlite3')) as connection, \
            contextlib.closing(BodyStore(connection)) as bodies:
        sources = seed(connection, count, args.sources, True)
        with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
            store.tick(NOW)
            store.counts()
            prepared = dashboard.prepare_cache_items(sources[0]['id'], [
                {'title': f'Fresh {number}', 'url': f'https://fixture.invalid/fresh/{number}',
                 'body': f'OWN_NEW_{number}_COMPLETE_END',
                 'published': datetime.fromtimestamp(NOW, timezone.utc).isoformat(),
                 'image': 'https://fixture.invalid/new.png' if number % 2 else ''}
                for number in range(20)])
            incremental = hasattr(store, 'source_snapshot')
            timings, counts = [], []
            for _ in range(args.repetitions):
                started = time.perf_counter()
                snapshot = store.source_snapshot(sources[0]['id'], prepared) if incremental else None
                before_ms = (time.perf_counter() - started) * 1000
                started = time.perf_counter()
                with mock.patch.object(dashboard.time, 'time', return_value=NOW):
                    dashboard.cache_items(connection, sources[0]['id'], prepared, retain_days=30)
                sql_ms = (time.perf_counter() - started) * 1000
                started = time.perf_counter()
                store.source_changed(snapshot) if incremental else store.invalidate()
                actual = store.counts()
                after_ms = (time.perf_counter() - started) * 1000
                # Independently force a complete native recount, outside timings.
                expected = store._count_values()
                assert actual == expected
                counts.append(signature(actual))
                timings.append((before_ms, sql_ms, after_ms))
                del snapshot, actual, expected
            assert bodies.cache_stats()['misses'] == 0 and store.cache_stats()['decoded_rows'] == 0
            statements = []
            connection.set_trace_callback(statements.append)
            try:
                if incremental:
                    snapshot = store.source_snapshot(sources[0]['id'], prepared)
                    store.source_changed(snapshot)
                    del snapshot
                else:
                    store.invalidate()
                    store.counts()
            finally:
                connection.set_trace_callback(None)
            plans = []
            for sql in statements:
                with contextlib.closing(connection.execute('EXPLAIN QUERY PLAN ' + sql)) as cursor:
                    plans.extend(row[-1] for row in cursor)
            resources = []
            allocator = native_allocator()
            if allocator is not None and allocator.sqlite3_memory_used() <= 0:
                allocator = None
            gc.collect()
            tracemalloc.start()
            try:
                for cycle in range(args.cycles):
                    if incremental:
                        snapshot = store.source_snapshot(sources[0]['id'], prepared)
                        reference = weakref.ref(snapshot) if snapshot is not None else None
                        store.source_changed(snapshot)
                        del snapshot
                        if reference is not None:
                            assert reference() is None, 'consumed source snapshot retained'
                    else:
                        store.invalidate()
                    store.counts()
                    if cycle in {0, args.cycles // 2, args.cycles - 1}:
                        gc.collect()
                        current, peak = tracemalloc.get_traced_memory()
                        resources.append({'cycles': cycle + 1, 'traced_python_bytes': current,
                                          'traced_python_peak_bytes': peak,
                                          'native_sqlite_bytes': allocator.sqlite3_memory_used() if allocator else None})
            finally:
                tracemalloc.stop()
            data_digest = hashlib.sha256()
            with contextlib.closing(connection.execute(
                    'SELECT source_id,item_id,position,data,read,saved,hidden,summary FROM items ORDER BY source_id,item_id')) as cursor:
                for row in cursor:
                    data_digest.update(repr(row).encode())
            return {'configured_archive_records': count, 'sources': args.sources,
                    'refresh_records': len(prepared), 'incremental': incremental,
                    'badge_maintenance_median_ms': statistics.median(row[0] + row[2] for row in timings),
                    'source_sql_median_ms': statistics.median(row[1] for row in timings),
                    'total_refresh_median_ms': statistics.median(sum(row) for row in timings),
                    'samples': timings, 'count_signatures': counts, 'archive_signature': data_digest.hexdigest(),
                    'full_recount_parity': 'passed', 'body_reads': 0, 'decoded_rows': 0,
                    'resource_checkpoints': resources,
                    'plan': plans}


with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')):
    report = {'python': sys.version.split()[0], 'sqlite': dashboard.sqlite3.sqlite_version,
              'scope': 'Finite warm generated archives with a 20-record refresh; no original cache/config/accounts/network/media. '
                       'Complete native recount parity is checked outside timings. Not native Ghostty input latency or long-session leak proof.',
              'fixtures': [probe(count) for count in args.counts]}
if args.output:
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({**{key: report[key] for key in ('python', 'sqlite', 'scope')},
                      'fixtures': [{key: row[key] for key in
                                    ('configured_archive_records', 'incremental', 'badge_maintenance_median_ms',
                                     'source_sql_median_ms', 'total_refresh_median_ms', 'full_recount_parity')}
                                   for row in report['fixtures']]}, indent=2))
else:
    print(json.dumps(report, indent=2))
