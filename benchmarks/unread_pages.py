#!/usr/bin/env python3
"""Offline Unread key-page probe with independent full-window result checks.

Uses generated archives and reports key lookup, not native terminal latency.
No private config/cache, accounts, network or media are accessed. A bad SQL
candidate cannot exceed the five-second statement budget unnoticed.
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

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo',type=Path,default=Path(__file__).resolve().parents[1])
parser.add_argument('--counts',type=int,nargs='+',default=[5000,15000,50000])
parser.add_argument('--repetitions',type=int,default=5)
parser.add_argument('--output',type=Path)
args = parser.parse_args()
if any(not 29 <= count <= 50000 for count in args.counts) or not 1 <= args.repetitions <= 10:
    parser.error('use 29..50000 records and 1..10 repetitions')
repo = args.repo.resolve()
sys.path[:0] = [str(repo),str(repo/'benchmarks')]
import dashboard
from item_store import BodyStore
from queue_counts import seed, NOW, archive_digest


def fixture(count,rich):
    with tempfile.TemporaryDirectory(prefix='signal-dash-unread-pages-') as directory, \
         contextlib.closing(dashboard.open_cache(Path(directory)/'fixture.sqlite3')) as connection, \
         contextlib.closing(BodyStore(connection)) as bodies:
        sources = seed(connection,count,29,rich)
        original,changes = archive_digest(connection),connection.total_changes
        with contextlib.closing(dashboard.make_queue_store(connection,sources,bodies)) as store:
            store.tick(NOW)
            query = store.query_plan(view='unread')
            with contextlib.closing(connection.execute(query.winners +
                    ' SELECT ident,group_key,COALESCE(queue_time,0),source_rank,position '
                    'FROM winners ORDER BY '+query.order,query.arguments)) as cursor:
                expected = cursor.fetchall()
            size = min(64,len(expected))
            cases = [('first',{},expected[:size])]
            if len(expected)>size:
                cases += [('forward',{'after':expected[size-1]},expected[size:size*2]),
                          ('reverse',{'before':expected[size]},expected[:size][::-1])]
            middle = len(expected)//2
            cases.append(('deep-offset',{'offset':middle},expected[middle:middle+size]))
            observations = []
            for name,options,selected in cases:
                sql,parameters = query.key_page(64,**options)
                samples = []
                try:
                    for iteration in range(args.repetitions+1):
                        deadline = time.monotonic()+5
                        connection.set_progress_handler(lambda:int(time.monotonic()>=deadline),10000)
                        started = time.perf_counter()
                        with contextlib.closing(connection.execute(sql,parameters)) as cursor:
                            actual = cursor.fetchall()
                        elapsed = (time.perf_counter()-started)*1000
                        assert actual==selected,(name,actual,selected)
                        if iteration:
                            samples.append(elapsed)
                finally:
                    connection.set_progress_handler(None,0)
                with contextlib.closing(connection.execute('EXPLAIN QUERY PLAN '+sql,parameters)) as cursor:
                    details = [row[-1] for row in cursor]
                observations.append({'page':name,'median_ms':statistics.median(samples),'max_ms':max(samples),
                    'selected_keys_sha256':hashlib.sha256(repr(selected).encode()).hexdigest(),'plan':details})
            assert connection.total_changes==changes and archive_digest(connection)==original
            assert bodies.cache_stats()['misses']==store.cache_stats()['decoded_rows']==0
            try:
                with contextlib.closing(connection.execute("SELECT SUM(pgsize) FROM dbstat WHERE name='items_unread_order'")) as cursor:
                    index_bytes = cursor.fetchone()[0] or 0
            except dashboard.sqlite3.OperationalError:
                index_bytes = None
            return {'records':count,'rich_filters':rich,'unread_groups':len(expected),'observations':observations,
                'new_index_bytes':index_bytes,'archive_sha256':original,'archive_and_flags_unchanged':True,
                'original_body_reads':0,'decoded_members':0,'oracle':'complete independent window ranking'}


with mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('network forbidden')):
    report = {'python':sys.version.split()[0],'sqlite':dashboard.sqlite3.sqlite_version,
        'scope':'Generated warm key queries; progress-handler budget applies to measured statements. '
                'Not cold counts, native Ghostty latency, process RSS or sustained media.',
        'fixtures':[fixture(count,rich) for count in args.counts for rich in (False,True)]}
if args.output:
    args.output.write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps({'python':report['python'],'scope':report['scope'],
    'fixtures':[{'records':row['records'],'rich_filters':row['rich_filters'],'new_index_bytes':row['new_index_bytes'],
                 'page_medians_ms':{case['page']:case['median_ms'] for case in row['observations']}}
                for row in report['fixtures']]},indent=2))
