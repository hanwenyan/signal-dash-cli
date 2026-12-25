#!/usr/bin/env python3
"""Finite offline traversal probe on generated archives; no user data/network.

Measures ordinary cached-page navigation and the actual background search
controller. Timings exclude tracing; cache counters are not process RSS.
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
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import dashboard
import queue_search
from item_store import BodyStore, item_body
from queue_counts import seed, NOW, archive_digest


def navigation(store, rows):
    pages = (len(rows)+store.page_size-1)//store.page_size
    start = pages//2
    visits = list(range(start, min(pages, start+16)))
    visits += visits[::-1]
    samples, digest, checkpoints = [], hashlib.sha256(), []
    for page in visits:
        started = time.perf_counter()
        row = rows[page*store.page_size]
        samples.append((time.perf_counter()-started)*1000)
        members = row.get('_group_items', [row])
        digest.update(repr([(member['_source_id'], member['_item_id'], member['title'], member['_body_ref'].digest)
                            for member in members]).encode())
        stats = store.cache_stats()
        assert stats['entries'] <= stats['max_entries'] and stats['estimated_bytes'] <= stats['max_bytes']
        assert stats.get('anchors', 0) <= stats['entries']
        checkpoints.append(stats['estimated_bytes'])
    return {'moves': len(samples), 'total_ms': sum(samples), 'max_move_ms': max(samples, default=0),
            'signature': digest.hexdigest(), 'peak_cache_estimated_bytes': max(checkpoints, default=0)}


def search_probe(store, rows):
    search = queue_search.QueueSearch(extract_text=dashboard.search_body_text, deduplicate=dashboard.deduplicate_items,
                                     worker_factory=dashboard.BackgroundWorker)
    pulses = []
    started, deadline = time.perf_counter(), time.monotonic()+60
    try:
        with mock.patch.object(BodyStore, '_load', side_effect=AssertionError('metadata match loaded a supplied body')):
            while True:
                pulse = time.perf_counter()
                search.update(rows, 'needle')
                pulses.append((time.perf_counter()-pulse)*1000)
                if not search.pending:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError('finite search exceeded 60 seconds')
                time.sleep(0.002)
        elapsed = (time.perf_counter()-started)*1000
        assert not search.error and len(search.items) == len(rows)
        result = {'ms': elapsed, 'controller_max_ms': max(pulses), 'input_pulses': len(pulses),
                  'matches': len(search.items), 'id_bytes': len(search.items.identities)*search.items.identities.itemsize,
                  'signature': hashlib.sha256(search.items.identities.tobytes()).hexdigest()}
    finally:
        search.close()
        deadline = time.monotonic()+2
        while search._worker and any(thread.is_alive() for thread in search._worker.threads):
            if time.monotonic() >= deadline:
                raise RuntimeError('finished search worker did not release its handle')
            time.sleep(0.002)
    return result


def fixture(count, source_count, repetitions):
    with tempfile.TemporaryDirectory(prefix='signal-dash-traversal-probe-') as directory, \
            contextlib.closing(dashboard.open_cache(Path(directory)/'fixture.sqlite3')) as connection, \
            contextlib.closing(BodyStore(connection)) as bodies:
        original_cache = dashboard.cache_items
        def metadata(connection, identity, items, **options):
            return original_cache(connection, identity, [{**row, 'title': 'Needle '+row['title'], 'source': 'Fixture '+identity}
                                                        for row in items], **options)
        with mock.patch.object(dashboard, 'cache_items', side_effect=metadata):  # seed() calls it by this name.
            sources = seed(connection, count, source_count, False)
        original, changes = archive_digest(connection), connection.total_changes
        observations = []
        with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
            store.tick(NOW)
            for scope in ('source', 'unread'):
                rows = store.rows(source_id=sources[0]['id']) if scope == 'source' else store.rows(view='unread')
                navigations, searches = [], []
                body_misses_before = bodies.cache_stats()['misses']
                for _ in range(repetitions):
                    store.invalidate()
                    store.counts()  # Counting is not included in navigation/search timing.
                    navigations.append(navigation(store, rows))
                    searches.append(search_probe(store, rows))
                assert len({row['signature'] for row in navigations}) == len({row['signature'] for row in searches}) == 1
                assert bodies.cache_stats()['misses'] == body_misses_before
                selected = rows[-1]
                complete = item_body(selected)
                assert complete.startswith('OWN_') and complete.endswith('_END') and 'Supplied fixture text.' in complete
                observations.append({'scope': scope, 'rows': len(rows), 'moves': navigations[0]['moves'],
                    'navigation_median_ms': round(statistics.median(row['total_ms'] for row in navigations), 3),
                    'navigation_max_move_ms': round(max(row['max_move_ms'] for row in navigations), 3),
                    'navigation_signature': navigations[0]['signature'],
                    'peak_cache_estimated_bytes': max(row['peak_cache_estimated_bytes'] for row in navigations),
                    'metadata_search_median_ms': round(statistics.median(row['ms'] for row in searches), 3),
                    'search_controller_max_ms': round(max(row['controller_max_ms'] for row in searches), 3),
                    'search_result_id_bytes': searches[0]['id_bytes'], 'search_signature': searches[0]['signature'],
                    'complete_selected_body': True})
        assert connection.total_changes == changes and archive_digest(connection) == original
        return {'configured_records': count, 'sources': source_count, 'observations': observations,
                'archive_signature': original, 'archive_unchanged': True, 'measurement_body_reads': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts', type=int, nargs='+', default=[1000, 5000, 15000])
    parser.add_argument('--sources', type=int, default=28)
    parser.add_argument('--repetitions', type=int, default=3)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not 2 <= args.sources <= 100 or not 1 <= args.repetitions <= 10 or any(not args.sources <= count <= 50000 for count in args.counts):
        parser.error('use 2-100 sources, 1-10 repetitions and seed counts from the source count to 50,000')
    reports = []
    with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('traversal probe must stay offline')):
        for count in args.counts:
            reports.append(fixture(count, args.sources, args.repetitions))
    report = {'python': sys.version.split()[0], 'sqlite': dashboard.sqlite3.sqlite_version, 'fixtures': reports,
              'scope': 'finite warm generated fixtures, page cache counters; not native Ghostty, cold disk, process RSS or sustained media'}
    if args.output:
        args.output.write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
