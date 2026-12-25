#!/usr/bin/env python3
"""Finite offline queue attribution; profiling is separate from wall timings.

Generated archives only. Draw measurements use fake cells, not terminal output.
Optional SQLite allocator counters do not measure process RSS or prove no leaks.
"""
import argparse
import contextlib
import cProfile
import curses
import hashlib
import json
from pathlib import Path
import pstats
import statistics
import sys
import tempfile
import time
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import dashboard
from item_store import BodyStore
from queue_counts import seed, NOW, archive_digest, native_allocator
from test_dashboard import GridWindow


def attribution(action):
    profiler = cProfile.Profile()
    with profiler:
        action()
    stats = pstats.Stats(profiler)
    rows = []
    for (filename, line, function), (_, calls, self_time, cumulative, _) in sorted(
            stats.stats.items(), key=lambda pair: pair[1][2], reverse=True)[:12]:
        rows.append({'file': Path(filename).name, 'line': line, 'function': function, 'calls': calls,
                     'self_ms': round(self_time*1000, 3), 'cumulative_ms': round(cumulative*1000, 3)})
    return {'profile_total_ms': round(stats.total_tt*1000, 3), 'profile_top_self': rows}


def selector_memory(connection, query, allocator):
    if not allocator or allocator.sqlite3_memory_used() <= 0:
        return {'measured': False}
    sql, parameters = query.key_page(64)
    def select():
        with contextlib.closing(connection.execute(sql, parameters)) as cursor:
            return cursor.fetchall()
    expected = select()  # Warm statement preparation before measuring retention.
    floor = allocator.sqlite3_memory_used()
    allocator.sqlite3_memory_highwater(1)
    for _ in range(10):
        assert select() == expected
    return {'measured': True, 'repetitions': 10,
            'temporary_peak_bytes': allocator.sqlite3_memory_highwater(0)-floor,
            'retained_delta_bytes': allocator.sqlite3_memory_used()-floor,
            'keys_signature': hashlib.sha256(repr(expected).encode()).hexdigest()}


def fixture(count, source_count, repetitions, profile):
    with tempfile.TemporaryDirectory(prefix='signal-dash-operation-probe-') as directory, \
            contextlib.closing(dashboard.open_cache(Path(directory)/'fixture.sqlite3')) as connection, \
            contextlib.closing(BodyStore(connection)) as bodies:
        sources = seed(connection, count, source_count, False)
        original, changes = archive_digest(connection), connection.total_changes
        reports, memory = [], {}
        with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
            store.tick(NOW)
            store.counts()
            source, unread = store.rows(source_id=sources[0]['id']), store.rows(view='unread')
            sizes = {'source': len(source), 'unread': len(unread)}
            source_middle, unread_middle = sizes['source']//2, sizes['unread']//2
            previous_source, previous_unread = source[source_middle], unread[unread_middle]
            missing = {'_source_id': 'missing', '_item_id': 'absent', '_story_url': 'https://fixture.invalid/absent'}
            page = unread_middle//store.page_size*store.page_size
            def prepare():
                store.invalidate()
                store.counts()
            def adjacent_prepare():
                prepare()
                unread[page]
            def signature(row):
                return row['_source_id'], row['_item_id'], row['title'], row['_body_ref'].digest
            rendered_sources = [{**row, '_items': store.rows(source_id=row['id'], raw=True)} for row in sources]
            rendered_sources[:0] = [{'id': '__unread__', 'title': 'Unread', 'type': 'combined',
                                    'view': 'unread', '_items': unread}]
            window, reader = GridWindow(180, 36), dashboard.ReaderLayout()
            def redraw():
                dashboard.draw(window, rendered_sources, 0, unread, unread_middle, 0, 'Operation fixture',
                               'items', 'post', [], reader_layout=reader)
                return hashlib.sha256(repr(window.cells).encode()).hexdigest()
            def warm_draw_prepare():
                prepare()
                redraw()
            def full_recount():
                store.invalidate()
                return store.counts()
            cases = [
                ('full_recount', full_recount, None),
                ('source_first_page', lambda: signature(source[0]), prepare),
                ('unread_first_page', lambda: signature(unread[0]), prepare),
                ('unread_adjacent_page', lambda: signature(unread[page+store.page_size]), adjacent_prepare),
                ('source_restore_middle', lambda: source.find_index(previous_source), prepare),
                ('unread_restore_middle', lambda: unread.find_index(previous_unread), prepare),
                ('source_restore_absent', lambda: source.find_index(missing), prepare),
                ('unread_restore_absent', lambda: unread.find_index(missing), prepare),
                ('warm_draw_cells_including_digest', redraw, warm_draw_prepare),
            ]
            with mock.patch.object(curses, 'ACS_HLINE', 0, create=True), \
                    mock.patch.object(curses, 'ACS_VLINE', 0, create=True), \
                    mock.patch.object(dashboard.time, 'time', return_value=NOW):
                for name, action, setup in cases:
                    guard = (contextlib.nullcontext() if name.startswith('warm_draw') else
                             mock.patch.object(BodyStore, '_load', side_effect=AssertionError('metadata operation loaded a body')))
                    with guard:
                        if setup:
                            setup()
                        expected = action()
                        wall, cpu = [], []
                        for _ in range(repetitions):
                            if setup:
                                setup()
                            started, processor = time.perf_counter(), time.process_time()
                            actual = action()
                            cpu.append((time.process_time()-processor)*1000)
                            wall.append((time.perf_counter()-started)*1000)
                            assert actual == expected
                        record = {'operation': name, 'samples': repetitions,
                                  'median_wall_ms': round(statistics.median(wall), 3),
                                  'median_cpu_ms': round(statistics.median(cpu), 3),
                                  'max_wall_ms': round(max(wall), 3),
                                  'result_signature': hashlib.sha256(repr(expected).encode()).hexdigest()}
                        if profile:
                            if setup:
                                setup()
                            record.update(attribution(action))
                        reports.append(record)
            allocator = native_allocator()
            for name, query in [('source', source.query_plan), ('unread', unread.query_plan),
                                ('saved', store.query_plan(view='saved')), ('today', store.query_plan(view='today'))]:
                memory[name] = selector_memory(connection, query, allocator)
            reader.clear()
            stats = store.cache_stats()
            assert stats['entries'] <= stats['max_entries'] and stats['estimated_bytes'] <= stats['max_bytes']
            assert stats['anchors'] <= stats['entries']
        assert connection.total_changes == changes and archive_digest(connection) == original
        return {'configured_records': count, 'sources': source_count, 'rows': sizes, 'operations': reports,
                'selector_memory': memory, 'page_cache': stats, 'archive_signature': original, 'archive_unchanged': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts', type=int, nargs='+', default=[1000, 5000, 15000])
    parser.add_argument('--sources', type=int, default=28)
    parser.add_argument('--repetitions', type=int, default=3)
    parser.add_argument('--profile', action='store_true', help='additional cProfile run; never included in timing samples')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not 2 <= args.sources <= 100 or not 1 <= args.repetitions <= 10 or any(not 1000 <= count <= 50000 for count in args.counts):
        parser.error('use 2-100 sources, 1-10 repetitions and 1,000-50,000 generated records')
    with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('operation probe must stay offline')):
        reports = [fixture(count, args.sources, args.repetitions, args.profile) for count in args.counts]
    dashboard.clear_content_caches()
    report = {'python': sys.version.split()[0], 'sqlite': dashboard.sqlite3.sqlite_version, 'fixtures': reports,
              'scope': 'warm generated files; unprofiled timings; fake draw cells including digest; SQLite counters not RSS; '
                       'no user data/provider requests/native input/media or long-session leak evidence'}
    if args.output:
        args.output.write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
