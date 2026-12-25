#!/usr/bin/env python3
"""Offline warm-file prepared-import check, including reordered body fields.

Generated content and temporary caches only. No publisher/account/media access.
--expect baseline compares the preceding implementation's known queue omission.
"""
import argparse
import contextlib
import gc
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest import mock
import weakref


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--counts', type=int, nargs='+', default=[120, 1287])
    parser.add_argument('--repetitions', type=int, default=5)
    parser.add_argument('--expect', choices=('fixed','baseline'), default='fixed')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if any(not 3 <= count <= 5000 for count in args.counts) or not 1 <= args.repetitions <= 10:
        parser.error('use 3..5000 records and 1..10 repetitions')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be inside the system temporary directory')
    sys.path.insert(0, str(args.repo.resolve()))
    import dashboard
    from item_store import BodyStore, item_body

    def items(count):
        return [{'source':'Generated','title':f'Release {index}',
            'body':f'OWN_{index}_END ' + 'Generated supplied context. ' * 50,
            'published':'2026-10-13T12:00:00Z','url':f'https://fixture.invalid/{index}','_kind':'feed'}
            for index in range(count)]

    reports = []
    for count in args.counts:
        for mode in ('healthy','body-order'):
            initial = items(count)
            changed = ([{**row,'body':row['body']+' UPDATED_END'} for row in initial] if mode == 'healthy' else
                       [{**{key:value for key,value in row.items() if key != 'body'},'body':row['body']} for row in initial])
            first = dashboard.prepare_cache_items('feed', initial)
            prepared = dashboard.prepare_cache_items('feed', changed)
            samples, writes, signatures = [], [], []
            for _ in range(args.repetitions):
                with tempfile.TemporaryDirectory(prefix='signal-dash-metadata-probe-') as directory, \
                        contextlib.closing(dashboard.open_cache(Path(directory)/'cache.sqlite3')) as connection, \
                        mock.patch.object(dashboard.time,'time',return_value=1791936000):
                    dashboard.cache_items(connection,'feed',first,30)
                    with connection:
                        connection.execute('UPDATE items SET saved=(position%3=0),hidden=(position%7=0),read=(position%5=0)')
                    flags = connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall()
                    before = connection.total_changes
                    start = time.perf_counter()
                    dashboard.cache_items(connection,'feed',prepared,30)
                    samples.append((time.perf_counter()-start)*1000)
                    writes.append(connection.total_changes-before)
                    assert connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall() == flags
                    with contextlib.closing(connection.execute('SELECT item_id,data,summary,summary_version,queue_version '
                                                              'FROM items ORDER BY item_id')) as cursor:
                        actual = cursor.fetchall()
                    expected = sorted((row.identity,row.data,row.summary,prepared.summary_version,prepared.projection_version)
                                      for row in prepared.rows)
                    omitted = mode == 'body-order' and args.expect == 'baseline'
                    if omitted:
                        assert all(row[2:] == (None,0,0) for row in actual)
                        assert [(row[0],row[1]) for row in actual] == [(row[0],row[1]) for row in expected]
                    else:
                        assert actual == expected
                    signatures.append(hashlib.sha256(repr(actual).encode()).hexdigest())
                    with contextlib.closing(BodyStore(connection)) as bodies, \
                            contextlib.closing(dashboard.queue_store.QueueStore(connection,
                                [{'id':'feed','title':'Generated','type':'rss'}], bodies,
                                settings=dashboard.queue_store.policies([{'id':'feed','type':'rss'}],dashboard.filter_values),
                                deduplicate=dashboard.deduplicate_items)) as store:
                        # Construct the queue directly: no post-import summary
                        # repair may conceal the preceding build's omission.
                        visible = store.rows(source_id='feed')
                        expected_visible = 0 if omitted else sum(index%7 != 0 for index in range(count))
                        assert len(visible) == expected_visible
                        if len(visible):
                            for index in (0,len(visible)-1):
                                row = visible[index]
                                assert 'OWN_' in item_body(row) and '_END' in item_body(row)
            assert len(set(signatures)) == len(set(writes)) == 1
            reports.append({'records':count,'mode':mode,'samples':args.repetitions,
                'import_median_ms':statistics.median(samples),'import_max_ms':max(samples),
                'rows_ready':not omitted,'visible_rows':expected_visible,'row_changes':writes[0],
                'state_sha256':signatures[0],'flags_and_original_worker_bytes':'passed'})
            reference = weakref.ref(prepared)
            del prepared, first
            dashboard.clear_content_caches()
            gc.collect()
            assert reference() is None, 'consumed snapshot retained'
    report = {'python':sys.version.split()[0],'expected_policy':args.expect,'fixtures':reports,
        'snapshot_release':'passed','scope':'Finite generated warm-file imports. No publisher/account/media/private-cache access. '
        'Not native latency, cold disk, total RSS or all-day memory proof.'}
    if args.output:
        args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))


if __name__ == '__main__':
    main()
