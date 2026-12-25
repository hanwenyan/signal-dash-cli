#!/usr/bin/env python3
"""Finite, offline queue probe; never opens user configuration or the user cache.

Prints a JSON report. Timings use warm local files without allocation tracing;
separate memory measurements cover Python allocations, not process RSS or native
Ghostty latency. Fixtures and original article bodies are generated in a fresh
temporary directory and are removed on exit. No external runtime dependency.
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
import queue_search
from item_store import BodyStore, item_body


BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)
NOW = (BASE + timedelta(days=90)).timestamp()
FILLER = 'Synthetic supplied article text. ' * 128


def post(index, source=0):
    return {'title': f'Story {index:05}', 'url': f'https://fixture.invalid/story/{index}',
            'source': f'Fixture {source}', '_kind': 'feed',
            'published': (BASE + timedelta(minutes=index)).isoformat(),
            'body': f'<p>OWN_{index}_START {FILLER} OWN_{index}_END</p>'}


def archive_digest(connection):
    digest = hashlib.sha256()
    with contextlib.closing(connection.execute(
            'SELECT item_id, position, data, read, saved, hidden, updated_at, summary, summary_version '
            'FROM items WHERE updated_at<? ORDER BY source_id, item_id', (NOW,))) as cursor:
        for row in cursor:
            digest.update(repr(row).encode())
    return digest.hexdigest()


def timed(function):
    started = time.perf_counter()
    result = function()
    return result, (time.perf_counter() - started) * 1000


def median(function, repetitions):
    samples = []
    for _ in range(repetitions):
        result, elapsed = timed(function)
        samples.append(elapsed)
        del result
    return round(statistics.median(samples), 3)


def legacy_sources(connection, sources, bodies):
    loaded = [{**source, '_items': dashboard.cached_items(connection, source['id'], body_store=bodies)} for source in sources]
    for source in loaded:
        dashboard.apply_source_filters(source)
        source['_display_items'] = dashboard.deduplicate_items(dashboard.search_items(source['_items'], ''))
    return loaded


def legacy_views(sources):
    return [dashboard.view_items(view, sources, now=NOW) for view, _ in dashboard.VIRTUAL_VIEWS]


def legacy_probe(connection, sources, repetitions):
    with contextlib.closing(BodyStore(connection)) as bodies:
        metadata_ms = median(lambda: legacy_sources(connection, sources, bodies), repetitions)
        loaded = legacy_sources(connection, sources, bodies)
        views_ms = median(lambda: legacy_views(loaded), repetitions)
        assert bodies.cache_stats()['misses'] == 0
        del loaded
    dashboard.clear_content_caches()
    gc.collect()
    with contextlib.closing(BodyStore(connection)) as bodies:
        tracemalloc.start()
        loaded = legacy_sources(connection, sources, bodies)
        views = legacy_views(loaded)
        current, peak = tracemalloc.get_traced_memory()
        del loaded, views
        dashboard.clear_content_caches()
        gc.collect()
        released, _ = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    return {'metadata_ms': metadata_ms, 'six_view_rebuild_ms': views_ms,
            'traced_current_bytes': current, 'traced_peak_bytes': peak, 'traced_bytes_after_release': released}


def paged_probe(connection, sources, repetitions, total):
    with contextlib.closing(BodyStore(connection)) as bodies:
        store, startup_ms = timed(lambda: dashboard.make_queue_store(connection, [dict(s) for s in sources], bodies))
        with contextlib.closing(store):
            store.tick(NOW)

            def counts():
                store.invalidate()
                return store.counts()

            counts_ms = median(counts, repetitions)
            source, unread = store.rows(source_id=sources[0]['id']), store.rows(view='unread')
            assert len(unread) == total
            page_ms = {}
            for name, rows, index in [('source_first', source, 0), ('source_last', source, -1),
                                      ('unread_first', unread, 0), ('unread_last', unread, -1)]:
                samples = []
                for _ in range(repetitions):
                    store.invalidate()
                    store.counts()  # Measure counting separately, not twice in a page timing.
                    _, elapsed = timed(lambda: rows[index])
                    samples.append(elapsed)
                page_ms[name] = round(statistics.median(samples), 3)
            selected = source[-1]
            lookup_ms = median(lambda: dashboard.selected_item_index(source, selected), repetitions)
            read_ms, changed = [], []
            for _ in range(8):
                selected = unread[0]
                started = time.perf_counter()
                snapshot = store.flag_snapshot(selected)
                index = dashboard.mark_item_read_on_leave(connection, {'id': '__unread__', 'view': 'unread'}, selected, 0, 1)
                store.flags_changed(snapshot)
                unread[index]
                read_ms.append((time.perf_counter() - started) * 1000)
                changed.append(selected)
            assert len(unread) == total - len(changed)
            for selected in changed:
                snapshot = store.flag_snapshot(selected)
                dashboard.set_item_flag(connection, sources[0]['id'], selected, 'read', False)
                store.flags_changed(snapshot)
            assert len(unread) == total
            assert bodies.cache_stats()['misses'] == 0

            # Metadata-only query: the worker must match titles without reading
            # original article JSON; the UI retains row IDs, not all results.
            search = queue_search.QueueSearch(extract_text=dashboard.search_body_text,
                                              deduplicate=dashboard.deduplicate_items, worker_factory=dashboard.BackgroundWorker)
            try:
                pulses = []
                started = time.perf_counter()
                deadline = time.monotonic() + 60
                while True:
                    _, elapsed = timed(lambda: search.update(unread, 'story'))
                    pulses.append(elapsed)
                    if not search.pending:
                        break
                    if time.monotonic() >= deadline:
                        raise RuntimeError('finite metadata search exceeded 60 seconds')
                    time.sleep(0.005)
                search_ms = (time.perf_counter() - started) * 1000
                assert not search.error and len(search.items) == total
                search_bytes = len(search.items.identities) * search.items.identities.itemsize
            finally:
                search.close()
            source[0], unread[0]
            stats = store.cache_stats()
            # The first source gets all 300 new records. Its old first supplied
            # body is still complete at ordinal 300, even after 90 days.
            assert item_body(source[300]) == post(0)['body']
    dashboard.clear_content_caches()
    gc.collect()
    with contextlib.closing(BodyStore(connection)) as bodies:
        tracemalloc.start()
        store = dashboard.make_queue_store(connection, [dict(s) for s in sources], bodies)
        store.tick(NOW)
        store.counts()
        first, unread = store.rows(source_id=sources[0]['id']), store.rows(view='unread')
        first[0], first[-1], unread[0], unread[-1]
        current, peak = tracemalloc.get_traced_memory()
        assert bodies.cache_stats()['misses'] == 0
        store.close()
        del store, first, unread
        dashboard.clear_content_caches()
        gc.collect()
        released, _ = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    return {'warm_projection_check_ms': round(startup_ms, 3), 'counts_ms': counts_ms, 'page_ms': page_ms,
            'selection_lookup_ms': lookup_ms, 'read_next_median_ms': round(statistics.median(read_ms), 3),
            'read_next_max_ms': round(max(read_ms), 3), 'metadata_search_complete_ms': round(search_ms, 3),
            'search_controller_max_ms': round(max(pulses), 3), 'search_result_id_bytes': search_bytes,
            'page_cache': stats, 'traced_current_bytes': current, 'traced_peak_bytes': peak,
            'traced_bytes_after_release': released, 'queue_body_reads': 0, 'complete_old_body_verified': True}


def fixture_probe(count, source_count, repetitions):
    sources = [{'id': f'fixture-{n}', 'title': f'Fixture {n}', 'type': 'rss',
                'exclude_title_terms': '["meme"]' if n % 4 == 0 else '[]'} for n in range(source_count)]
    with tempfile.TemporaryDirectory(prefix='signal-dash-paging-probe-') as directory:
        path = Path(directory) / 'fixture.sqlite3'
        with contextlib.closing(dashboard.open_cache(path)) as connection:
            for n, source in enumerate(sources):
                items = [post(index, n) for index in range(n, count, source_count)]
                with mock.patch.object(dashboard.time, 'time', return_value=BASE.timestamp()):
                    dashboard.cache_items(connection, source['id'], items, retain_days=30)
                del items
            original = archive_digest(connection)
            refresh_times, writes = [], []
            for run in range(15):
                items = [post(count + run * 20 + offset) for offset in range(20)]
                before = connection.total_changes
                with mock.patch.object(dashboard.time, 'time', return_value=NOW), \
                     mock.patch.object(BodyStore, 'read', side_effect=AssertionError('refresh read an archived body')):
                    _, elapsed = timed(lambda: dashboard.cache_items(connection, sources[0]['id'], items, retain_days=30))
                writes.append(connection.total_changes - before)
                refresh_times.append(elapsed)
            del items
            # Each changed snapshot invalidates source publication provenance
            # once, then commits its replacement alongside the 20 new records.
            assert writes == [22] * 15 and original == archive_digest(connection)
            dashboard.clear_content_caches()
            report = {'seed_unread': count, 'retained_unread': count + 300, 'sources': source_count,
                      'small_refresh_median_ms': round(statistics.median(refresh_times), 3), 'refresh_writes': 22}
            report['legacy'] = legacy_probe(connection, sources, repetitions)
            report['paged'] = paged_probe(connection, sources, repetitions, count + 300)
            assert original == archive_digest(connection)
            assert connection.execute('SELECT COUNT(*) FROM items').fetchone()[0] == count + 300
            report.update(archive_unchanged=True, database_bytes=path.stat().st_size)
            try:
                report['queue_indexes_bytes'] = connection.execute(
                    "SELECT SUM(pgsize) FROM dbstat WHERE name LIKE 'items_queue_%' OR name = 'items_missing_projection'"
                ).fetchone()[0]
            except dashboard.sqlite3.OperationalError:
                report['queue_indexes_bytes'] = None  # SQLite may omit the optional dbstat module.
            return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts', type=int, nargs='+', default=[1000, 5000, 15000])
    parser.add_argument('--sources', type=int, default=1)
    parser.add_argument('--repetitions', type=int, default=5)
    parser.add_argument('--output', type=Path, help='Optional generated JSON report destination')
    args = parser.parse_args()
    if not 1 <= args.sources <= 100 or not 1 <= args.repetitions <= 20 or any(not args.sources <= n <= 50000 for n in args.counts):
        parser.error('use 1–100 sources, 1–20 repetitions, and seed counts between the source count and 50,000')
    reports = []
    with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('benchmark must not access the network')):
        for count in args.counts:
            result = fixture_probe(count, args.sources, args.repetitions)
            reports.append(result)
            print(json.dumps(result), flush=True)
    report = {'python': sys.version.split()[0], 'sqlite': dashboard.sqlite3.sqlite_version, 'fixtures': reports,
              'scope': 'finite synthetic fixtures; warm imports/local files; no accounts, user DB, network, media or native Ghostty; traced Python memory is not RSS'}
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + '\n')
    else:
        print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
