#!/usr/bin/env python3
"""Finite offline selection-restoration probe with an independent window oracle.

Generated archives only. Timings exclude setup/body checks; optional native
SQLite counters are not process RSS or evidence against long-session leaks.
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
from item_store import BodyStore, item_body
from queue_counts import seed, NOW, archive_digest, native_allocator


def allocation(action, allocator):
    if not allocator or allocator.sqlite3_memory_used() <= 0:
        return {'measured': False}
    for _ in range(2):
        expected = action()
    floor = allocator.sqlite3_memory_used()
    allocator.sqlite3_memory_highwater(1)
    for _ in range(10):
        assert action() == expected
    return {'measured': True, 'repetitions': 10,
            'temporary_peak_bytes': allocator.sqlite3_memory_highwater(0)-floor,
            'retained_delta_bytes': allocator.sqlite3_memory_used()-floor}


def fixture(count, source_count, repetitions):
    with tempfile.TemporaryDirectory(prefix='signal-dash-selection-probe-') as directory, \
            contextlib.closing(dashboard.open_cache(Path(directory)/'fixture.sqlite3')) as connection, \
            contextlib.closing(BodyStore(connection)) as bodies:
        sources = seed(connection, count, source_count, False)
        original, revision = archive_digest(connection), connection.total_changes
        observations, allocator = [], native_allocator()
        with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
            store.tick(NOW)
            for include in (False, True):
                store.set_include_filtered(include)
                scopes = [('source', store.rows(source_id=sources[0]['id'])),
                          ('source_raw', store.rows(source_id=sources[0]['id'], raw=True)),
                          ('unread_raw_sql', store.rows(view='unread', raw=True)),
                          *((view, store.rows(view=view)) for view in ('unread','saved','today','media','mail'))]
                for scope, rows in scopes:
                    query = rows.query_plan
                    with contextlib.closing(connection.execute(query.winners +
                            f' SELECT ident,group_key,source_id,item_id,queue_story FROM winners ORDER BY {query.order}', query.arguments)) as cursor:
                        ordered = cursor.fetchall()
                    if not ordered:
                        continue
                    targets = [(label, index, {'_source_id': ordered[index][2], '_item_id': ordered[index][3],
                                               '_story_url': ordered[index][4]})
                               for label, index in [('first',0),('middle',len(ordered)//2),('last',len(ordered)-1)]]
                    targets.append(('absent', None, {'_source_id':'absent','_item_id':'absent',
                                                    '_story_url':'https://fixture.invalid/absent'}))
                    for label, expected, previous in targets:
                        action = lambda: rows.find_index(previous)
                        with mock.patch.object(BodyStore, '_load', side_effect=AssertionError('selection loaded a body')), \
                                mock.patch.object(store, 'decode', side_effect=AssertionError('selection decoded metadata')):
                            assert action() == expected
                            wall, cpu = [], []
                            for _ in range(repetitions):
                                started, processor = time.perf_counter(), time.process_time()
                                actual = action()
                                cpu.append((time.process_time()-processor)*1000)
                                wall.append((time.perf_counter()-started)*1000)
                                assert actual == expected
                            memory = allocation(action,allocator) if label=='middle' else {}
                        signature = hashlib.sha256(repr((scope,include,label,previous,expected)).encode()).hexdigest()
                        observations.append({'scope':scope,'include_filtered':include,'target':label,'rows':len(ordered),
                                             'expected_index':expected,'result_signature':signature,'samples':repetitions,
                                             'median_wall_ms':round(statistics.median(wall),3),
                                             'median_cpu_ms':round(statistics.median(cpu),3),'max_wall_ms':round(max(wall),3),
                                             'sqlite_memory':memory})
                    # Separate from timings: renderable current metadata must
                    # still resolve its complete supplied body, including raw SQL scopes.
                    chosen = ordered[len(ordered)//2]
                    current = store.load_keys(query, [chosen[:2]])[0]
                    index = int(current['title'].split()[-1])
                    assert item_body(current).startswith(f'OWN_{index}_START ')
                    assert item_body(current).endswith(f' OWN_{index}_END')
                    observations[-3]['complete_current_body'] = True
            body_cache = bodies.cache_stats()
            assert body_cache['entries'] <= body_cache['max_entries']
            assert body_cache['estimated_bytes'] <= body_cache['max_bytes']
            cache = store.cache_stats()
            assert cache['entries'] <= cache['max_entries'] and cache['estimated_bytes'] <= cache['max_bytes']
        assert connection.total_changes == revision and archive_digest(connection) == original
        return {'configured_records':count,'sources':source_count,'observations':observations,
                'archive_unchanged':True,'archive_signature':original,'measured_body_reads':0,
                'measured_decoded_rows':0,'page_cache':cache}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts', type=int, nargs='+', default=[1000,5000,15000])
    parser.add_argument('--sources', type=int, default=28)
    parser.add_argument('--repetitions', type=int, default=5)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not 2 <= args.sources <= 100 or not 1 <= args.repetitions <= 10 or any(not 1000 <= count <= 50000 for count in args.counts):
        parser.error('use 2-100 sources, 1-10 repetitions and 1,000-50,000 generated records')
    with mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('selection probe must stay offline')):
        reports = [fixture(count,args.sources,args.repetitions) for count in args.counts]
    dashboard.clear_content_caches()
    report = {'python':sys.version.split()[0],'sqlite':dashboard.sqlite3.sqlite_version,'fixtures':reports,
              'scope':'finite warm generated archives; independent full-window oracle; separate complete-body checks; '
                      'SQLite counters not process RSS; no user data/network/native input/media or long-session leak proof'}
    if args.output:
        args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))


if __name__ == '__main__':
    main()
