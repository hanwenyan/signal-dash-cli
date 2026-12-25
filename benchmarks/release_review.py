#!/usr/bin/env python3
"""Offline warm-file import/read-receipt probe with generated 8 KiB excerpts.

No configuration, accounts, public requests, media or native terminal output.
Use --expect baseline only with the preceding public snapshot for comparison.
"""
import argparse
import contextlib
import copy
import gc
import hashlib
import html
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
import weakref


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--counts', type=int, nargs='+', default=[112, 500])
    parser.add_argument('--repetitions', type=int, default=5)
    parser.add_argument('--expect', choices=('fixed', 'baseline'), default='fixed')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not 1 <= args.repetitions <= 10 or any(not 3 <= count <= 500 for count in args.counts):
        parser.error('use 3..500 generated records and 1..10 repetitions')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be inside the system temporary directory')
    sys.path.insert(0, str(args.repo.resolve()))
    import dashboard
    from test_api_archives import archive

    def fingerprint(title, body):
        return hashlib.sha256(json.dumps([title, body], ensure_ascii=False).encode()).hexdigest()

    def originals(count, kind):
        items = dashboard.feed_sources.parse_index('gemini-api', archive('gemini-api', count))
        for index, row in enumerate(items):
            text = (f'OWN_{index}_END ' + 'Generated supplied context. ' * 350)
            row['body'] = html.escape(text[:7900] + '\nAPI excerpt shortened; open original for the complete update.')
            row['_note_digest'] = fingerprint(row['title'], text + ' ORIGINAL_UNDISPLAYED_TAIL')
            if kind == 'rss':
                row.update(_kind='feed', url=f'https://fixture.invalid/news/{index}')
                row.pop('_note_digest')
        return items

    def unchanged_other_digest(connection, selected):
        result = hashlib.sha256()
        with contextlib.closing(connection.execute('SELECT item_id,data,saved,hidden FROM items '
                                                  'WHERE item_id!=? ORDER BY item_id', (selected,))) as cursor:
            for row in cursor:
                result.update(repr(row).encode())
        return result.hexdigest()

    reports = []
    for count in args.counts:
        for kind in ('api', 'rss'):
            initial = originals(count, kind)
            changed = copy.deepcopy(initial)
            if kind == 'api':
                changed[0]['_note_digest'] = fingerprint(changed[0]['title'], 'NEW_UNDISPLAYED_MODEL_RELEASE')
                assert initial[0]['body'] == changed[0]['body']
            else:
                changed[0]['body'] += '\nUPDATED_RSS_BODY_END'
            prepare_start = time.perf_counter()
            old_prepared = dashboard.prepare_cache_items(kind, initial)
            prepared = dashboard.prepare_cache_items(kind, changed)
            prepare_ms = (time.perf_counter() - prepare_start) * 1000
            samples, stale_times, current_times = [], [], []
            item_id = dashboard.item_id(kind, initial[0])
            with tempfile.TemporaryDirectory(prefix='signal-dash-release-review-probe-') as directory, \
                    contextlib.closing(dashboard.open_cache(Path(directory) / 'fixture.sqlite3')) as connection:
                schema = connection.execute('SELECT name,sql FROM sqlite_master ORDER BY name').fetchall()
                for _ in range(args.repetitions):
                    dashboard.cache_items(connection, kind, old_prepared, 30)
                    with connection:
                        connection.execute('UPDATE items SET read=1')
                        connection.execute('UPDATE items SET saved=1 WHERE item_id=?',
                                           (dashboard.item_id(kind, initial[1]),))
                        connection.execute('UPDATE items SET hidden=1 WHERE item_id=?',
                                           (dashboard.item_id(kind, initial[2]),))
                    other = unchanged_other_digest(connection, item_id)
                    before_changes = connection.total_changes
                    start = time.perf_counter()
                    dashboard.cache_items(connection, kind, prepared, 30)
                    samples.append((time.perf_counter() - start) * 1000)
                    assert connection.total_changes - before_changes == count + 2
                    assert connection.execute('SELECT COUNT(*) FROM items').fetchone()[0] == count
                    assert unchanged_other_digest(connection, item_id) == other
                    assert connection.execute('SELECT name,sql FROM sqlite_master ORDER BY name').fetchall() == schema
                    current_data, read = connection.execute('SELECT data,read FROM items WHERE item_id=?', (item_id,)).fetchone()
                    assert json.loads(current_data) == changed[0]
                    expected_unread = kind == 'api' and args.expect == 'fixed'
                    assert read == int(not expected_unread), (kind, args.expect, read)
                    assert connection.execute('SELECT SUM(read=0) FROM items').fetchone()[0] == int(expected_unread)
                    stale = {**initial[0], '_source_id':kind, '_item_id':item_id, '_read':'0'}
                    start = time.perf_counter()
                    result = dashboard.set_item_flag(connection, kind, stale, 'read', True)
                    stale_times.append((time.perf_counter() - start) * 1000)
                    if expected_unread:
                        assert result is False and stale['_read'] == '0'
                        assert connection.execute('SELECT read FROM items WHERE item_id=?', (item_id,)).fetchone()[0] == 0
                    current = {**changed[0], '_source_id':kind, '_item_id':item_id, '_read':'0'}
                    start = time.perf_counter()
                    dashboard.set_item_flag(connection, kind, current, 'read', True)
                    current_times.append((time.perf_counter() - start) * 1000)
                    assert connection.execute('SELECT read FROM items WHERE item_id=?', (item_id,)).fetchone()[0] == 1
                reports.append({'records':count, 'kind':kind, 'samples':args.repetitions,
                    'two_snapshot_prepare_ms':prepare_ms, 'import_median_ms':statistics.median(samples),
                    'import_max_ms':max(samples), 'stale_receipt_median_ms':statistics.median(stale_times),
                    'current_receipt_median_ms':statistics.median(current_times),
                    'changed_note_unread':expected_unread, 'stable_ids_bodies_saved_hidden_schema':'passed',
                    'import_row_writes':count + 2, 'archive_rows':count})
            released = weakref.ref(prepared)
            del prepared, old_prepared
            dashboard.clear_content_caches()
            gc.collect()
            assert released() is None, 'consumed prepared snapshot retained'
    report = {'python':sys.version.split()[0], 'expected_policy':args.expect, 'fixtures':reports,
        'snapshot_release':'passed', 'scope':'Finite generated warm-file imports/read receipts with 8 KiB displayed excerpts. '
        'Timing is not native input/paint, cold disk, total RSS, all-day leak or actual publisher-page throughput evidence. '
        'Only synthetic cache rows are used; 500 large excerpts are a cache stress fixture, not a claim a publisher page fits the HTTP bound.'}
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
