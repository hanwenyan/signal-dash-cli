#!/usr/bin/env python3
"""Finite offline badge-count probe on generated archives.

Uses no user configuration, original database, accounts, network or media.
Warm-file timings exclude tracing/instrumentation. Optional SQLite allocator
counters cover native allocations, not process RSS or a long-session leak test.
"""

import argparse
import contextlib
import ctypes
from datetime import datetime, timedelta, timezone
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
import _sqlite3

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
import queue_store
from item_store import BodyStore


BASE = datetime(2026, 10, 11, tzinfo=timezone.utc)
NOW = BASE.timestamp()
BODY = 'Supplied fixture text. ' * 180


def native_allocator():
    # Resolve through this interpreter's actual SQLite extension, not a second
    # system SQLite whose counters would describe a different allocator.
    try:
        library = ctypes.CDLL(_sqlite3.__file__)
        library.sqlite3_memory_used.restype = ctypes.c_longlong
        library.sqlite3_memory_highwater.restype = ctypes.c_longlong
        library.sqlite3_memory_highwater.argtypes = [ctypes.c_int]
        return library
    except (OSError, AttributeError):
        return None


def archive_digest(connection):
    digest = hashlib.sha256()
    with contextlib.closing(connection.execute('SELECT * FROM items ORDER BY source_id,item_id')) as cursor:
        for row in cursor:
            digest.update(repr(row).encode())
    return digest.hexdigest()


def seed(connection, count, source_count, rich):
    sources = []
    for number in range(source_count):
        source = {'id': f'fixture-{number}', 'title': f'Fixture {number}',
                  'type': 'gmail' if number == source_count - 2 else 'local' if number == source_count - 1 else 'rss',
                  'exclude_title_terms': '["meme"]' if number % 4 == 0 else '[]'}
        if rich:
            source.update(exclude_title_terms='["meme", "a%b_", "STRASSE"]',
                          exclude_authors='["u/noise", "STRASSE"]', exclude_categories='["résumé", "noise"]')
        sources.append(source)
        items = [{'title': ('Meme ' if index % 9 == 0 else 'Post ') + str(index),
                  'url': f'https://fixture.invalid/story/{index // 5}' if index % 7 else '',
                  'published': '' if index % 13 == 0 else (BASE - timedelta(hours=index % 72)).isoformat(),
                  'author': '/u/Noise' if index % 11 == 0 else 'Author',
                  'categories': '["RÉSUMÉ"]' if index % 19 == 0 else '[]',
                  'image': 'https://fixture.invalid/pic.png' if index % 17 == 0 else '',
                  'body': f'OWN_{index}_START {BODY} OWN_{index}_END'} for index in range(number, count, source_count)]
        with mock.patch.object(dashboard.time, 'time', return_value=NOW):
            dashboard.cache_items(connection, source['id'], items, retain_days=30)
    with mock.patch.object(dashboard.time, 'time', return_value=NOW):
        dashboard.cache_items(connection, 'removed', [{'title': 'Removed', 'body': 'UNCONFIGURED'}])
    with connection:
        connection.execute('UPDATE items SET read=(position%4=0), saved=(position%7=0), hidden=(position%23=0)')
    return sources


def probe(count, source_count, repetitions, cycles, rich, topics=False):
    allocator = native_allocator()
    with tempfile.TemporaryDirectory(prefix='signal-dash-count-probe-') as directory:
        with contextlib.closing(dashboard.open_cache(Path(directory) / 'fixture.sqlite3')) as connection, \
                contextlib.closing(BodyStore(connection)) as bodies:
            sources = seed(connection, count, source_count, rich)
            if topics:
                labels = dashboard.source_groups.DEFAULT_TOPICS[:-1]
                for index, source in enumerate(sources[:-2]):
                    source['group'] = labels[index % len(labels)]
            if allocator is not None and allocator.sqlite3_memory_used() <= 0:
                allocator = None  # This build may disable memory-status accounting.
            original, changes = archive_digest(connection), connection.total_changes
            with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
                store.tick(NOW)
                observations = []
                for include in (False, True):
                    store.set_include_filtered(include)
                    expected = store.counts()
                    def recount():
                        store.invalidate()
                        actual = store.counts()
                        assert actual == expected
                        return actual
                    samples = []
                    for _ in range(repetitions):
                        started = time.perf_counter()
                        recount()
                        samples.append((time.perf_counter() - started) * 1000)
                    statements = []
                    connection.set_trace_callback(statements.append)
                    try:
                        recount()
                    finally:
                        connection.set_trace_callback(None)
                    plans = []
                    for sql in statements:
                        with contextlib.closing(connection.execute('EXPLAIN QUERY PLAN ' + sql)) as cursor:
                            plans.extend(row[-1] for row in cursor)
                    # Warm prepared queries before resetting native high-water.
                    recount()
                    floor = allocator.sqlite3_memory_used() if allocator else None
                    if allocator:
                        allocator.sqlite3_memory_highwater(1)
                    recount()
                    peak = allocator.sqlite3_memory_highwater(0) if allocator else None
                    retained = allocator.sqlite3_memory_used() if allocator else None
                    gc.collect()
                    tracemalloc.start()
                    checkpoints = []
                    for iteration in range(cycles):
                        recount()
                        if iteration in {0, cycles // 2, cycles - 1}:
                            gc.collect()
                            current, traced_peak = tracemalloc.get_traced_memory()
                            checkpoints.append({'recounts': iteration + 1, 'traced_python_bytes': current,
                                                'traced_python_peak_bytes': traced_peak,
                                                'native_sqlite_bytes': allocator.sqlite3_memory_used() if allocator else None})
                    tracemalloc.stop()
                    calls = [0]
                    def instrument(haystack, needle):
                        calls[0] += 1
                        return None if haystack is None or needle is None else haystack.find(needle) + 1
                    connection.create_function('counted_instr', 2, instrument)
                    previous = queue_store.filter_expression
                    def counted(settings):
                        expression, arguments = previous(settings)
                        return expression.replace('instr(', 'counted_instr('), arguments
                    with mock.patch.object(queue_store, 'filter_expression', side_effect=counted):
                        recount()
                    signature = hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()
                    observations.append({'include_filtered': include, 'median_ms': round(statistics.median(samples), 3),
                                         'max_ms': round(max(samples), 3), 'count_signature': signature,
                                         'sql_statements': len(statements), 'literal_filter_evaluations': calls[0],
                                         'native_sqlite_temporary_peak_bytes': peak - floor if allocator else None,
                                         'native_sqlite_retained_delta_bytes': retained - floor if allocator else None,
                                         'resource_checkpoints': checkpoints, 'plan': plans})
                assert bodies.cache_stats()['misses'] == 0 and store.cache_stats()['decoded_rows'] == 0
            assert connection.total_changes == changes and archive_digest(connection) == original
            return {'records': count + 1, 'configured_records': count, 'sources': source_count, 'rich_filters': rich,
                    'topics': sorted({source.get('group', '') for source in sources} - {''}),
                    'observations': observations, 'queue_body_reads': 0, 'decoded_rows': 0,
                    'archive_unchanged': True, 'archive_signature': original}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts', type=int, nargs='+', default=[1000, 5000, 15000])
    parser.add_argument('--sources', type=int, default=28)
    parser.add_argument('--repetitions', type=int, default=5)
    parser.add_argument('--cycles', type=int, default=20)
    parser.add_argument('--topics', action='store_true', help='include the four default topic collections')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if (not 2 <= args.sources <= 100 or not 1 <= args.repetitions <= 20 or not 1 <= args.cycles <= 200
            or any(not args.sources <= count <= 50000 for count in args.counts)):
        parser.error('use 2-100 sources, 1-20 repetitions, 1-200 cycles and seed counts from the source count to 50,000')
    fixtures = []
    with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('count probe must not access the network')):
        for count in args.counts:
            for rich in (False, True):
                fixtures.append(probe(count, args.sources, args.repetitions, args.cycles, rich, args.topics))
    report = {'python': sys.version.split()[0], 'sqlite': dashboard.sqlite3.sqlite_version,
              'queue_store_sha256': hashlib.sha256(Path(queue_store.__file__).read_bytes()).hexdigest(),
              'scope': 'finite warm generated fixtures; no user data, network, media or native Ghostty; allocator counters are not RSS',
              'fixtures': fixtures}
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
