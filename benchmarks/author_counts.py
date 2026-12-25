#!/usr/bin/env python3
"""Finite whole-action mute/undo probe; generated data, no accounts or network.

Keep one small Reddit source fixed while unrelated archives grow. Timing includes
scope capture, durable preference write, badges, first queue page and author panel.
Full recount parity and complete item/flag hashes are checked outside timings.
"""
import argparse
import contextlib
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
import weakref

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
parser.add_argument('--counts', type=int, nargs='+', default=[5000, 15000, 50000])
parser.add_argument('--sources', type=int, default=28)
parser.add_argument('--repetitions', type=int, default=3)
parser.add_argument('--cycles', type=int, default=0)
parser.add_argument('--output', type=Path)
args = parser.parse_args()
if (not 3 <= args.sources <= 100 or not 1 <= args.repetitions <= 10 or not 0 <= args.cycles <= 100 or
        any(not 100 + args.sources <= count <= 50000 for count in args.counts)):
    parser.error('use 3..100 sources, 1..10 repetitions, 0..100 cycles and 100+source-count..50000 records')
sys.path.insert(0, str(args.repo.resolve()))
import author_mutes
from author_panel import AuthorPanel
import dashboard
from item_store import BodyStore
from benchmarks.queue_counts import archive_digest, native_allocator

BASE = datetime(2026, 10, 11, tzinfo=timezone.utc)
NOW = BASE.timestamp()


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def seed(connection, total):
    sources = []
    for number in range(args.sources):
        identity = 'reddit' if number == 0 else f'feed-{number}'
        source = {'id': identity, 'title': identity, 'type': 'rss',
                  'url': 'https://www.reddit.com/r/fixture/.rss' if number == 0 else f'https://fixture.invalid/{number}/feed',
                  'group': ('Daily brief', 'AI labs & APIs', 'Workflows & ideas', 'Business & finance')[number % 4],
                  'exclude_title_terms': '["meme", "a%b_", "STRASSE"]',
                  'exclude_authors': '["u/noise", "STRASSE"]', 'exclude_categories': '["résumé", "noise"]'}
        if number >= args.sources - 2:
            source.update(type='gmail' if number == args.sources - 2 else 'local', group='')
        sources.append(source)
        indices = range(100) if number == 0 else range(number - 1, total - 100, args.sources - 1)
        items = []
        for offset, index in enumerate(indices):
            url = (f'https://fixture.invalid/shared/{index // 5}' if number == 0 and index % 5 == 0 else
                   f'https://fixture.invalid/shared/{offset}' if number != 0 and offset < 6 else
                   f'https://fixture.invalid/{identity}/{index}')
            items.append({'title': ('Meme ' if index % 19 == 0 else 'Post ') + str(index), 'url': url,
                          'author': '/u/repeat' if number == 0 and index % 5 == 0 else '/u/other',
                          'published': '' if index % 13 == 0 else (BASE - timedelta(hours=index % 72)).isoformat(),
                          'image': 'https://fixture.invalid/pic.png' if index % 17 == 0 else '',
                          'categories': '["RÉSUMÉ"]' if index % 23 == 0 else '[]',
                          'body': f'OWN_{identity}_{index}_START ' + 'Supplied fixture text. ' * 180 + f' OWN_{identity}_{index}_END'})
        with mock.patch.object(dashboard.time, 'time', return_value=NOW):
            dashboard.cache_items(connection, identity, items, retain_days=30)
    with connection:
        connection.execute('UPDATE items SET read=(position%4=0),saved=(position%11=0),hidden=(position%29=0)')
    assert connection.execute('SELECT COUNT(*) FROM items').fetchone()[0] == total
    return sources


def probe(total):
    with tempfile.TemporaryDirectory(prefix='signal-dash-author-count-probe-') as directory, \
            contextlib.closing(dashboard.open_cache(Path(directory) / 'fixture.sqlite3')) as connection, \
            contextlib.closing(BodyStore(connection)) as bodies:
        sources = seed(connection, total)
        original = archive_digest(connection)
        with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
            store.tick(NOW)
            store.counts()
            panel = AuthorPanel(sources[0], 'repeat', ('items', 'post', 0, -1))
            panel.refresh(connection, sources[0])
            incremental = hasattr(store, 'author_snapshot')
            samples, signatures, plans = [], [], []

            def action(muted):
                started = time.perf_counter()
                snapshot = store.author_snapshot('reddit', 'repeat') if incremental else None
                captured = time.perf_counter()
                author_mutes.set_muted(connection, sources[0], 'repeat', muted)
                settings = dashboard.queue_store.policies(sources, dashboard.filter_values)
                if incremental:
                    assert snapshot.delta is not None, 'small fixed author scope unexpectedly fell back'
                    store.authors_changed(snapshot, settings)
                else:
                    store.settings = settings
                    store.invalidate()
                actual = store.counts()
                preference_and_badges = time.perf_counter()
                rows = store.rows(source_id='reddit')
                assert len(rows) == actual[0]['reddit'][1]
                if rows:
                    rows[0]
                panel.refresh(connection, sources[0])
                finished = time.perf_counter()
                reference = weakref.ref(snapshot) if snapshot is not None else None
                del snapshot
                if reference is not None:
                    assert reference() is None, 'consumed author snapshot retained'
                return actual, [(captured - started) * 1000,
                                (preference_and_badges - captured) * 1000,
                                (finished - preference_and_badges) * 1000]

            with mock.patch.object(bodies, 'read', side_effect=AssertionError('body load')):
                for _ in range(args.repetitions):
                    pair = []
                    for muted in (True, False):
                        actual, timing = action(muted)
                        assert actual == store._count_values()
                        signatures.append(signature(actual))
                        pair.append(timing)
                    samples.append(pair)
                statements = []
                connection.set_trace_callback(statements.append)
                try:
                    action(True)
                    action(False)
                finally:
                    connection.set_trace_callback(None)
                for sql in statements:
                    if 'i.rowid IN' in sql:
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
                        action(cycle % 2 == 0)
                        if cycle in {0, args.cycles // 2, args.cycles - 1}:
                            gc.collect()
                            current, peak = tracemalloc.get_traced_memory()
                            resources.append({'cycles': cycle + 1, 'traced_python_bytes': current,
                                              'traced_python_peak_bytes': peak,
                                              'native_sqlite_bytes': allocator.sqlite3_memory_used() if allocator else None})
                finally:
                    tracemalloc.stop()
                assert store.counts() == store._count_values()
                if args.cycles % 2:
                    action(False)
                assert bodies.cache_stats()['misses'] == 0
                assert archive_digest(connection) == original
                stats = store.cache_stats()
                assert stats['entries'] <= stats['max_entries'] and stats['estimated_bytes'] <= stats['max_bytes']
            with contextlib.closing(connection.execute("SELECT sql FROM sqlite_master WHERE name='items_author_filter'")) as cursor:
                index = cursor.fetchone()
            try:
                with contextlib.closing(connection.execute("SELECT SUM(pgsize) FROM dbstat WHERE name='items_author_filter'")) as cursor:
                    index_bytes = cursor.fetchone()[0]
            except dashboard.sqlite3.Error:
                index_bytes = None
            return {'configured_archive_records': total, 'sources': args.sources, 'reddit_records': 100,
                    'incremental': incremental, 'whole_mute_median_ms': statistics.median(sum(pair[0]) for pair in samples),
                    'whole_undo_median_ms': statistics.median(sum(pair[1]) for pair in samples),
                    'samples_capture_preference_badges_page_ms': samples, 'count_signatures': signatures,
                    'original_item_signature': original, 'original_data_and_flags': 'unchanged',
                    'full_recount_parity': 'passed', 'body_reads': 0, 'page_cache': stats,
                    'consumed_snapshot_release': 'passed' if incremental else 'not applicable',
                    'resource_checkpoints': resources, 'author_index': index[0] if index else None,
                    'author_index_bytes': index_bytes, 'plan': sorted(set(plans))}


with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')):
    report = {'python': sys.version.split()[0], 'sqlite': dashboard.sqlite3.sqlite_version,
              'scope': 'Finite warm generated disk caches, complete action with fixed 100-row Reddit source. '
                       'No private cache/config/accounts/network. Not native Ghostty input-to-paint, cold disk, '
                       'process RSS, hours-long memory proof or video performance.',
              'fixtures': [probe(total) for total in args.counts]}
if args.output:
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({**{key: report[key] for key in ('python', 'sqlite', 'scope')},
                      'fixtures': [{key: row[key] for key in ('configured_archive_records', 'incremental',
                                    'whole_mute_median_ms', 'whole_undo_median_ms', 'full_recount_parity',
                                    'original_data_and_flags', 'author_index_bytes')}
                                   for row in report['fixtures']]}, indent=2))
else:
    print(json.dumps(report, indent=2))
