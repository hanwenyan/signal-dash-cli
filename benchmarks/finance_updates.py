#!/usr/bin/env python3
"""Finite offline Finance-queue costs and generated reader-cell evidence.

The diagnostic control disables only headline matching in the current build,
not a reconstruction of an older version. No user cache, source or network is
used. Timings/estimated cache bytes are not native input latency or process RSS.
"""
import argparse
import contextlib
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
import financial_signals
from item_store import BodyReference, BodyStore, item_body
import queue_store
import source_groups
from test_dashboard import GridWindow

NOW = 1791936000
HEADLINES = ('Lab raises $2 billion', 'Lab reports financial results', 'Lab to acquire Example',
             'Model launches today', 'Lessons and learnings', 'Data acquisition research',
             'Lab raises the bar', 'API pricing update')
GROUPS = ('AI labs & APIs', 'Business & finance', 'Workflows & ideas', 'Daily brief')


def timing(action, repetitions):
    wall, cpu = [], []
    result = None
    for _ in range(repetitions):
        start, processor = time.perf_counter(), time.process_time()
        result = action()
        cpu.append((time.process_time() - processor) * 1000)
        wall.append((time.perf_counter() - start) * 1000)
    return result, {'samples': repetitions, 'median_wall_ms': round(statistics.median(wall), 3),
                    'median_cpu_ms': round(statistics.median(cpu), 3), 'max_wall_ms': round(max(wall), 3)}


def seed(connection, count):
    sources = [{'id': f'source-{index}', 'title': f'Fixture lab {index}', 'type': 'rss',
                'group': GROUPS[index % len(GROUPS)], 'exclude_title_terms': '["pricing"]'}
               for index in range(28)]
    for number, source in enumerate(sources):
        items = [{'title': HEADLINES[(index // 28) % len(HEADLINES)] + f' {index}',
                  'body': f'<p>OWN_{index}_START ' + 'Complete supplied context. ' * 25 + f' OWN_{index}_END</p>',
                  'url': f'https://fixture.invalid/story/{index // 2}' if index % 8 < 4 else f'https://fixture.invalid/unique/{index}',
                  'published': '' if index % 13 == 0 else '2026-10-14T00:00:00Z', '_kind': 'feed'}
                 for index in range(number, count, len(sources))]
        dashboard.cache_items(connection, source['id'], items, retain_days=60)
    with connection:
        connection.execute('UPDATE items SET read=(position%4=1), saved=(position%11=1), hidden=(position%19=1)')
    return sources


def fingerprint(connection):
    digest = hashlib.sha256()
    with contextlib.closing(connection.execute('SELECT * FROM items ORDER BY source_id,item_id')) as cursor:
        for row in cursor:
            digest.update(repr(row).encode())
    return digest.hexdigest()


def probe(count, repetitions):
    with tempfile.TemporaryDirectory(prefix='signal-dash-finance-cost-') as directory, \
         contextlib.closing(dashboard.open_cache(Path(directory) / 'cache.sqlite3')) as connection, \
         contextlib.closing(BodyStore(connection)) as bodies:
        with mock.patch.object(dashboard.time, 'time', return_value=NOW):
            sources = seed(connection, count)
        original = fingerprint(connection)
        with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
            store.tick(NOW)
            original_classifier = financial_signals.sql_match
            counts, observations = {}, []
            for policy in ('rules-disabled-control', 'cross-feed-rules'):
                classifier = original_classifier if policy == 'cross-feed-rules' else lambda _: "''"
                def recount():
                    store.invalidate()
                    return store.counts()
                with mock.patch.object(financial_signals, 'sql_match', side_effect=classifier), \
                     mock.patch.object(BodyReference, 'load', side_effect=AssertionError('count loaded a body')):
                    expected = recount()
                    counts[policy] = expected
                    actual, cold = timing(recount, repetitions)
                    assert actual == expected
                    statements = []
                    connection.set_trace_callback(statements.append)
                    try:
                        _, warm = timing(lambda: len(store.rows(view='finance-updates')), 100)
                    finally:
                        connection.set_trace_callback(None)
                    assert not statements
                    observations.append({'policy': policy, 'counts': cold, 'warm_badges': warm,
                                         'finance_rows': expected[1]['finance-updates'][0],
                                         'warm_badge_statements': len(statements)})
            # Strict topics and all existing views must have identical counts.
            old, new = counts.values()
            assert old[0] == new[0]
            assert {k:v for k,v in old[1].items() if k != 'finance-updates'} == {
                    k:v for k,v in new[1].items() if k != 'finance-updates'}
            assert store.cache_stats()['decoded_rows'] == 0 and bodies.cache_stats()['misses'] == 0
            rows = store.rows(view='finance-updates')
            def page():
                store.invalidate()
                store.counts()  # Separate first-page cost from the cold badge pass.
                started, cpu = time.perf_counter(), time.process_time()
                result = rows[:min(len(rows), queue_store.PAGE_SIZE)]
                return result, (time.perf_counter()-started)*1000, (time.process_time()-cpu)*1000
            pages = [page() for _ in range(repetitions)]
            sample = pages[-1][0]
            assert sample and any(row.get('_finance_match') for row in sample)
            assert bodies.cache_stats()['misses'] == 0
            # One full ordered enumeration, checked against independent list
            # membership/dedup, is outside the timing. No supplied body parsed.
            physical = [{**source, '_items': dashboard.cached_items(connection, source['id'], body_store=bodies)}
                        for source in sources]
            for source in physical:
                dashboard.apply_source_filters(source)
            expected = dashboard.view_items('finance-updates', physical, now=NOW)
            actual = list(rows)
            assert [(row['_source_id'],row['_item_id']) for row in actual] == [
                    (row['_source_id'],row['_item_id']) for row in expected]
            assert len(rows) == len(expected) and bodies.cache_stats()['misses'] == 0
            item = next(row for row in actual if row.get('_finance_match'))
            # Targeted flag costs use a reversible state change on this owned
            # fixture. Warm badge counts must agree with a full SQL recount.
            def flag_cycle():
                started, cpu = time.perf_counter(), time.process_time()
                snapshot = store.flag_snapshot(item)
                dashboard.set_item_flag(connection, 'fixture', item, 'read', True)
                store.flags_changed(snapshot, flag='read')
                elapsed = (time.perf_counter()-started)*1000, (time.process_time()-cpu)*1000
                assert store.counts() == store._count_values()
                snapshot = store.flag_snapshot(item)
                dashboard.set_item_flag(connection, 'fixture', item, 'read', False)
                store.flags_changed(snapshot, flag='read')
                return elapsed
            flags = [flag_cycle() for _ in range(repetitions)]
            assert store.counts() == store._count_values()
            # Repeat browsing without growing the configured metadata budget.
            for _ in range(2):
                for start in range(0, len(rows), queue_store.PAGE_SIZE):
                    rows[start:start+queue_store.PAGE_SIZE]
            cache = store.cache_stats()
            assert cache['entries'] <= cache['max_entries'] and cache['estimated_bytes'] <= cache['max_bytes']
            assert bodies.cache_stats()['misses'] == 0
            for row in sample:
                body = item_body(row)
                index = int(row['title'].rsplit(' ', 1)[-1])
                assert body == (f'<p>OWN_{index}_START ' + 'Complete supplied context. ' * 25 + f' OWN_{index}_END</p>')
            assert fingerprint(connection) == original
            return {'records': count, 'sources': len(sources), 'observations': observations,
                    'finance_oracle_rows': len(expected), 'complete_membership_matches': True,
                    'page_median_wall_ms': round(statistics.median(p[1] for p in pages), 3),
                    'page_median_cpu_ms': round(statistics.median(p[2] for p in pages), 3),
                    'targeted_flag_median_wall_ms': round(statistics.median(p[0] for p in flags), 3),
                    'targeted_flag_median_cpu_ms': round(statistics.median(p[1] for p in flags), 3),
                    'metadata_body_reads': 0, 'archive_unchanged_after_flag_roundtrips': True,
                    'page_cache': cache}


def reader_frames():
    frames = []
    for state in ('matched', 'deduplicated', 'empty'):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection, \
             contextlib.closing(BodyStore(connection)) as bodies:
            sources = [{'id': 'lab', 'title': 'AI lab', 'type': 'rss', 'group': 'AI labs & APIs'},
                       {'id': 'other', 'title': 'Other AI lab', 'type': 'rss', 'group': 'AI labs & APIs'},
                       {'id': 'business', 'title': 'Business', 'type': 'rss', 'group': 'Business & finance'}]
            for source in sources:
                data = [] if state == 'empty' else [{'title': 'Lab announces new funding for its next stage',
                    'body': '<p>OWN_FINANCE_CONTEXT_END</p>', 'url': 'https://fixture.invalid/funding',
                    'source': source['title'], 'published': '2026-10-14', '_kind': 'feed'}]
                if source['id'] == 'business' or (source['id'] == 'other' and state != 'deduplicated'):
                    data = []
                dashboard.cache_items(connection, source['id'], data)
            with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
                dashboard.add_combined_views(sources, store)
                sidebar = source_groups.Sidebar(sources)
                selected = sidebar.views['finance-updates']
                rows = sources[selected]['_items']
                for height in (20, 40):
                    for width in (96, 180):
                        grid = GridWindow(width, height)
                        with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True), \
                             mock.patch.object(dashboard.time, 'time', return_value=NOW):
                            dashboard.draw(grid, sources, selected, rows, 0, 0, 'Owned fixture', 'items', 'post', [], sidebar=sidebar)
                        left = dashboard.pane_layout(width)[1]+2
                        text = '\n'.join(grid.line(row)[left:] for row in range(height))
                        if state != 'empty':
                            assert 'Headline match: funding' in text and 'OWN_FINANCE_CONTEXT_END' in text
                        else:
                            assert 'No unread cached updates' in text and 'local rules' in text
                        frames.append({'state':state, 'width':width, 'height':height, 'cells':grid.cells})
    return frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts', type=int, nargs='+', default=[5000, 15000])
    parser.add_argument('--repetitions', type=int, default=3)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.repetitions <= 5 or any(not 1000 <= count <= 20000 for count in args.counts):
        parser.error('use 1-5 repetitions and 1,000-20,000 records')
    with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('offline fixture')):
        results = [probe(count, args.repetitions) for count in args.counts]
        frames = reader_frames()
    dashboard.clear_content_caches()
    report = {'python':sys.version.split()[0], 'sqlite':sqlite_version(), 'results':results, 'frames':frames,
              'scope':'Finite generated offline fixtures and reader cells; not native Ghostty, live financial coverage, '
                      'process RSS or sustained memory-leak proof. The control disables rules only in the current build.'}
    args.output.write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps({key:value for key,value in report.items() if key != 'frames'}, indent=2))


def sqlite_version():
    return dashboard.sqlite3.sqlite_version


if __name__ == '__main__':
    main()
