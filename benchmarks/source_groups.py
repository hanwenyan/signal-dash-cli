#!/usr/bin/env python3
"""Finite, offline topic/count cost probe. Not native latency or long-session RSS.

Use --repo on the preceding public snapshot for comparable global badge cost.
Source grouping is metadata only: this probe never opens user caches/configs.
"""
import argparse
import contextlib
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
import tracemalloc
from unittest import mock

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
parser.add_argument('--counts', type=int, nargs='+', default=[5000, 50000])
parser.add_argument('--repetitions', type=int, default=3)
parser.add_argument('--cycles', type=int, default=50)
parser.add_argument('--output', type=Path)
args = parser.parse_args()
if any(not 29 <= count <= 50000 for count in args.counts) or not 1 <= args.repetitions <= 5 or not 1 <= args.cycles <= 500:
    parser.error('use 29..50000 records, 1..5 repetitions and 1..500 cycles')
repo = args.repo.resolve()
sys.path[:0] = [str(repo), str(repo / 'benchmarks')]
import dashboard
import queue_store
from item_store import BodyStore
from queue_counts import archive_digest, seed, NOW

GROUPS = ('Daily brief', 'AI labs & APIs', 'Workflows & ideas', 'Business & finance')


def measure(function):
    samples = []
    for iteration in range(args.repetitions + 1):
        started = time.perf_counter()
        function()
        if iteration:
            samples.append((time.perf_counter() - started) * 1000)
    return {'median_ms': statistics.median(samples), 'max_ms': max(samples)}


def protected_digest(connection):
    digest = hashlib.sha256()
    with contextlib.closing(connection.execute('SELECT source_id,item_id,data,summary,saved,hidden FROM items ORDER BY source_id,item_id')) as cursor:
        for row in cursor:
            digest.update(repr(row).encode())
    return digest.hexdigest()


def probe(count, rich):
    with tempfile.TemporaryDirectory(prefix='signal-dash-topic-probe-') as directory, \
         contextlib.closing(dashboard.open_cache(Path(directory) / 'generated.sqlite3')) as connection, \
         contextlib.closing(BodyStore(connection)) as bodies:
        sources = seed(connection, count, 29, rich)
        for index, source in enumerate(sources[:-2]):
            source['group'] = GROUPS[index % len(GROUPS)]
        original, changes = archive_digest(connection), connection.total_changes
        protected = protected_digest(connection)
        with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
            store.tick(NOW)
            expected = store.counts()
            def recount():
                store.invalidate()
                assert store.counts() == expected
            badges = measure(recount)
            queries = []
            connection.set_trace_callback(queries.append)
            warm_badges = measure(lambda: store.counts())
            assert not queries
            connection.set_trace_callback(None)
            views = [key for key in expected[1] if key.startswith('topic:')]
            measured_views = []
            for view in views:
                plan = store.query_plan(view=view)
                with contextlib.closing(connection.execute(plan.winners + ' SELECT ident,group_key,COALESCE(queue_time,0),source_rank,position '
                        'FROM winners ORDER BY ' + plan.order, plan.arguments)) as cursor:
                    ordered = cursor.fetchall()
                with contextlib.closing(connection.execute(plan.base + ', grouped AS (SELECT MAX(read=0) AS unread FROM eligible GROUP BY group_key) '
                        'SELECT COUNT(*),COALESCE(SUM(unread),0) FROM grouped', plan.arguments)) as cursor:
                    assert cursor.fetchone() == expected[1][view]
                sql, parameters = plan.key_page(64)
                def page_keys():
                    deadline = time.monotonic() + 5
                    connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 10000)
                    try:
                        with contextlib.closing(connection.execute(sql, parameters)) as cursor:
                            assert cursor.fetchall() == ordered[:64]
                    finally:
                        connection.set_progress_handler(None, 0)
                keys = measure(page_keys)
                row = store.rows(view=view)
                if row:
                    row[0]
                measured_views.append({'view': view, 'distinct_stories': len(row), 'unread': row.unread_count,
                    'first_page_keys': keys, 'key_digest': hashlib.sha256(repr(ordered[:64]).encode()).hexdigest()})
            # Many page switches/flag updates share the original cache bounds.
            # Complete bodies are not loaded by any of these operations.
            tracemalloc.start()
            for cycle in range(args.cycles):
                for view in views:
                    rows = store.rows(view=view)
                    if rows:
                        rows[(cycle * 64) % len(rows)]
                if views:
                    rows = store.rows(view=views[cycle % len(views)])
                    if rows:
                        row = rows[0]
                        snapshot = store.flag_snapshot(row)
                        dashboard.set_item_flag(connection, 'virtual', row, 'read', cycle % 2 == 0)
                        store.flags_changed(snapshot, flag='read')
                assert store.counts() == store._count_values()
                stats = store.cache_stats()
                assert stats['entries'] <= stats['max_entries'] and stats['estimated_bytes'] <= stats['max_bytes']
            current, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            stats = store.cache_stats()
            assert bodies.cache_stats()['misses'] == 0
            assert protected_digest(connection) == protected
            # Flags intentionally change only during the finite-cycle probe;
            # raw source data/IDs and non-read flags are never rewritten.
            before_check = connection.total_changes
            store.counts()
            assert connection.total_changes == before_check
            globals_signature = (expected[0], {key: value for key, value in expected[1].items() if not key.startswith('topic:')})
            return {'records': count, 'rich_filters': rich, 'cold_badges': badges, 'warm_badges': warm_badges,
                'topics': measured_views, 'global_badge_digest': hashlib.sha256(repr(globals_signature).encode()).hexdigest(),
                'before_archive_digest': original, 'initial_changes': changes, 'cache': stats,
                'cycles': args.cycles, 'full_recount_parity': True, 'data_ids_save_hide_unchanged': True, 'original_body_reads': 0,
                'python_current_bytes': current, 'python_peak_bytes': peak}


with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')):
    report = {'python': sys.version.split()[0], 'sqlite': dashboard.sqlite3.sqlite_version,
        'scope': 'Generated archives, warm-file SQLite timings, finite cache bounds. Not native Ghostty, network, process RSS or an absence-of-leaks claim.',
        'fixtures': [probe(count, rich) for count in args.counts for rich in (False, True)]}
if args.output:
    args.output.write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report, indent=2))
