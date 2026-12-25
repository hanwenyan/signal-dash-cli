"""Finite generated flag-to-draw latency probe; no native terminal/private data."""
import argparse
import contextlib
import curses
from datetime import datetime, timezone
import hashlib
import inspect
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest import mock

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
parser.add_argument('--counts', type=int, nargs='+', default=[5000, 15000, 50000])
parser.add_argument('--output', type=Path)
args = parser.parse_args()
if any(not 29 <= count <= 50000 for count in args.counts):
    parser.error('use 29..50000 generated records')
sys.path.insert(0, str(args.repo.resolve()))
import dashboard
from item_store import BodyStore
from test_dashboard import GridWindow

NOW = 1791676800


def probe(count):
    sources = [{'id': f'fixture-{number}', 'title': f'Fixture {number}', 'type': 'rss'} for number in range(29)]
    with tempfile.TemporaryDirectory(prefix='signal-dash-flag-frame-') as directory, \
         contextlib.closing(dashboard.open_cache(Path(directory) / 'fixture.sqlite3')) as connection:
        for number, source in enumerate(sources):
            dashboard.cache_items(connection, source['id'], [
                {'title': f'Post {i}', 'url': f'https://fixture.invalid/{i // 5}', '_kind': 'feed',
                 'published': datetime.fromtimestamp(NOW - i % 3600, timezone.utc).isoformat(),
                 'body': f'OWN_{i}_COMPLETE_END'} for i in range(number, count, 29)], retain_days=30)
        with contextlib.closing(BodyStore(connection)) as bodies, \
             contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store, \
             mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True), \
             mock.patch.object(dashboard.time, 'time', return_value=NOW):
            store.tick(NOW)
            started = time.perf_counter()
            store.counts()
            cold_counts_ms = (time.perf_counter() - started) * 1000
            samples = []
            selective = 'flag' in inspect.signature(store.flags_changed).parameters
            for view in ('today', 'unread', 'source'):
                rows = store.rows(source_id=sources[0]['id']) if view == 'source' else store.rows(view=view)
                source = sources[0] if view == 'source' else {'id': '__' + view + '__', 'title': view.title(), 'type': 'combined', 'view': view}
                reader = dashboard.ReaderLayout()
                window = GridWindow(180, 40)
                def draw(index):
                    dashboard.draw(window, [source], 0, rows, index, 0, 'Generated flag frame.', 'items', 'post', [], reader_layout=reader)
                draw(0)
                for iteration in range(12):
                    index = iteration % len(rows)
                    selected = rows[index]
                    value = selected.get('_read') != '1'
                    before = store.cache_stats()
                    started = time.perf_counter()
                    snapshot = store.flag_snapshot(selected)
                    snapshot_ms = (time.perf_counter() - started) * 1000
                    started = time.perf_counter()
                    dashboard.set_item_flag(connection, source['id'], selected, 'read', value)
                    if selective:
                        store.flags_changed(snapshot, flag='read')
                    else:
                        store.flags_changed(snapshot)
                    flags_ms = (time.perf_counter() - started) * 1000
                    started = time.perf_counter()
                    draw(min(index, len(rows) - 1))
                    draw_ms = (time.perf_counter() - started) * 1000
                    after = store.cache_stats()
                    samples.append({'view': view, 'snapshot_ms': snapshot_ms, 'flags_ms': flags_ms, 'draw_ms': draw_ms,
                        'page_queries': after['page_queries'] - before['page_queries'],
                        'decoded_rows': after['decoded_rows'] - before['decoded_rows']})
                reader.clear()
            actual = store.counts()
            assert actual == store._count_values()
            summaries = {view: {'median_total_ms': statistics.median(row['snapshot_ms'] + row['flags_ms'] + row['draw_ms'] for row in samples if row['view'] == view),
                                'median_draw_ms': statistics.median(row['draw_ms'] for row in samples if row['view'] == view),
                                'page_queries': sum(row['page_queries'] for row in samples if row['view'] == view),
                                'decoded_rows': sum(row['decoded_rows'] for row in samples if row['view'] == view)}
                         for view in ('today', 'unread', 'source')}
            archive_hash = hashlib.sha256(repr(connection.execute('SELECT source_id,item_id,data,position,read,saved,hidden '
                'FROM items ORDER BY source_id,item_id').fetchall()).encode()).hexdigest()
            dashboard.clear_content_caches()
            return {'records': count, 'cold_counts_ms': cold_counts_ms, 'views': summaries, 'samples': samples,
                    'archive_and_flags_sha256': archive_hash, 'counts_sha256': hashlib.sha256(repr(actual).encode()).hexdigest(),
                    'full_recount_parity': 'passed'}


with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')):
    report = {'python': sys.version.split()[0], 'sqlite': dashboard.sqlite3.sqlite_version,
              'scope': 'Generated cache, synchronous flag-to-GridWindow draw work. Not native wheel/input latency or long-session proof.',
              'fixtures': [probe(count) for count in args.counts]}
if args.output:
    args.output.write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps({**{key: report[key] for key in ('python', 'sqlite', 'scope')},
    'fixtures': [{key: row[key] for key in ('records', 'cold_counts_ms', 'views', 'full_recount_parity')} for row in report['fixtures']]}, indent=2))

