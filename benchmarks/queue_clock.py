#!/usr/bin/env python3
"""Finite offline probe of minute-clock work on warm queue pages.

Uses synthetic data in a disposable cache, never user configuration, accounts,
network or media. Timings do not measure native Ghostty latency or process RSS.
"""

import argparse
import contextlib
from datetime import datetime, timezone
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


NOW = 1791676800


def post(index, published):
    return {'title': f'Story {index:05}', 'url': f'https://fixture.invalid/story/{index}',
            'published': datetime.fromtimestamp(published, timezone.utc).isoformat(),
            'body': f'OWN_{index}_START ' + 'Synthetic supplied context. ' * 128 + f' OWN_{index}_END'}


def archive_digest(connection):
    digest = hashlib.sha256()
    with contextlib.closing(connection.execute(
            'SELECT source_id, item_id, data, position, read, saved, hidden, updated_at, summary '
            'FROM items ORDER BY source_id, item_id')) as cursor:
        for row in cursor:
            digest.update(repr(row).encode())
    return digest.hexdigest()


def probe(count, source_count, repetitions):
    sources = [{'id': f'fixture-{n}', 'title': f'Fixture {n}', 'type': 'rss',
                'exclude_title_terms': '["meme"]' if n % 4 == 0 else '[]'} for n in range(source_count)]
    with tempfile.TemporaryDirectory(prefix='signal-dash-clock-probe-') as directory:
        with contextlib.closing(dashboard.open_cache(Path(directory) / 'fixture.sqlite3')) as connection:
            for n, source in enumerate(sources):
                dashboard.cache_items(connection, source['id'], [post(index, NOW - 172800)
                                      for index in range(n, count, source_count)], retain_days=30)
            dashboard.cache_items(connection, sources[0]['id'], [post(count, NOW - 86400 + 3600),
                                  post(count + 1, NOW - 3600)], retain_days=30)
            original = archive_digest(connection)
            with contextlib.closing(BodyStore(connection)) as bodies:
                with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
                    store.tick(NOW)
                    source, unread, today = store.rows(source_id=sources[0]['id']), store.rows(view='unread'), store.rows(view='today')
                    store.counts()
                    assert len(today) == 2 and len(unread) == count + 2
                    source[0], unread[0], today[0]

                    def clock_observation(now):
                        statements = []
                        before = store.cache_stats()
                        connection.set_trace_callback(statements.append)
                        started = time.perf_counter()
                        try:
                            store.tick(now)
                            store.counts()
                            source[0], unread[0], today[0]
                        finally:
                            connection.set_trace_callback(None)
                        elapsed = (time.perf_counter() - started) * 1000
                        after = store.cache_stats()
                        return {'elapsed_ms': round(elapsed, 3), 'sql_statements': len(statements),
                                'aggregate_queries': sum('GROUP BY' in sql for sql in statements),
                                'page_queries': after['page_queries'] - before['page_queries'],
                                'decoded_rows': after['decoded_rows'] - before['decoded_rows']}, statements

                    idle = [clock_observation(NOW + 60 * (index + 1))[0] for index in range(repetitions)]
                    boundary, statements = clock_observation(NOW + 3601)
                    assert len(today) == 1 and len(unread) == count + 2
                    plans = []
                    for sql in statements:
                        if 'SELECT 1 FROM eligible WHERE is_local = 0 AND queue_until >=' in sql:
                            with contextlib.closing(connection.execute('EXPLAIN QUERY PLAN ' + sql)) as cursor:
                                plans = [row[-1] for row in cursor]
                            break
                    assert bodies.cache_stats()['misses'] == 0
                    stats = store.cache_stats()
                    assert stats['entries'] <= stats['max_entries'] and stats['estimated_bytes'] <= stats['max_bytes']
            assert original == archive_digest(connection)
            dashboard.clear_content_caches()
            return {'records': count + 2, 'sources': source_count,
                    'idle_clock_median_ms': round(statistics.median(row['elapsed_ms'] for row in idle), 3),
                    'idle_observations': idle, 'boundary_observation': boundary, 'boundary_plan': plans,
                    'page_cache': stats, 'queue_body_reads': 0, 'archive_unchanged': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts', type=int, nargs='+', default=[1000, 5000, 15000])
    parser.add_argument('--sources', type=int, default=28)
    parser.add_argument('--repetitions', type=int, default=5)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not 1 <= args.sources <= 100 or not 1 <= args.repetitions <= 20 or any(not args.sources <= n <= 50000 for n in args.counts):
        parser.error('use 1-100 sources, 1-20 repetitions, and seed counts between the source count and 50,000')
    with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('clock probe must not access the network')):
        fixtures = [probe(count, args.sources, args.repetitions) for count in args.counts]
    report = {'python': sys.version.split()[0], 'sqlite': dashboard.sqlite3.sqlite_version,
              'scope': 'finite synthetic warm-file clock work; no user config, accounts, network, media, native latency or process RSS',
              'fixtures': fixtures}
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
