"""Finite verified-position probe; selection plus render-ready metadata, not native paint."""
import argparse
import contextlib
import hashlib
import inspect
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard
from benchmarks.queue_counts import NOW, archive_digest, seed
from item_store import BodyStore


def probe(count,sources,repetitions,strategy):
    supported = 'hint' in inspect.signature(dashboard.selected_item_index).parameters
    with tempfile.TemporaryDirectory(prefix='signal-dash-hint-probe-') as directory, \
         contextlib.closing(dashboard.open_cache(Path(directory)/'fixture.sqlite3')) as connection, \
         contextlib.closing(BodyStore(connection)) as bodies:
        configured = seed(connection,count,sources,True)
        original,revision = archive_digest(connection),connection.total_changes
        original_flags = connection.execute('SELECT source_id,item_id,read,saved,hidden FROM items '
                                            'ORDER BY source_id,item_id').fetchall()
        source_id = configured[0]['id']
        source_rows = [json.loads(value[0]) for value in connection.execute(
            'SELECT data FROM items WHERE source_id=? ORDER BY position',(source_id,))]
        serial = 0
        results = []
        with contextlib.closing(dashboard.make_queue_store(connection,configured,bodies)) as store:
            store.tick(NOW)
            for include in (False,True):
                store.set_include_filtered(include)
                for scope,rows in (('source',store.rows(source_id=configured[0]['id'])),
                                   ('today',store.rows(view='today')),('unread',store.rows(view='unread'))):
                    query = rows.query_plan
                    with contextlib.closing(connection.execute(query.winners+
                        f' SELECT source_id,item_id,queue_story FROM winners ORDER BY {query.order}',query.arguments)) as cursor:
                        ordered = cursor.fetchall()
                    assert ordered
                    targets = [('first',0,0),('middle',len(ordered)//2,len(ordered)//2),
                               ('last',len(ordered)-1,len(ordered)-1),
                               ('wrong_middle',len(ordered)//2,(len(ordered)//2+1)%len(ordered))]
                    for label,expected,hint in targets:
                        previous = {'_source_id':ordered[expected][0],'_item_id':ordered[expected][1],
                                    '_story_url':ordered[expected][2]}
                        for cache in ('cold','warm'):
                            ticket = rows.selection_ticket(expected) if hasattr(rows,'selection_ticket') else None
                            serial += 1
                            prepared = dashboard.prepare_cache_items(source_id,[
                                {**value,'body':f'OWN_REFRESH_{serial} '+value['body']} for value in source_rows])
                            snapshot = store.source_snapshot(source_id,prepared)
                            dashboard.cache_items(connection,source_id,prepared,30)
                            store.source_changed(snapshot)
                            if ticket is not None:
                                assert rows.order_token==ticket.version
                            samples,metadata = [],[]
                            for _ in range(repetitions):
                                # Simulate page eviction outside timings, without
                                # pretending that queue ordering changed.
                                store._pages.clear()
                                store._page_edges.clear()
                                store._bytes = 0
                                if cache=='warm':
                                    rows[hint]  # Only page warming is outside warm timings.
                                before = store.cache_stats()
                                with mock.patch.object(BodyStore,'_load',side_effect=AssertionError('selection loaded a body')):
                                    started = time.perf_counter()
                                    restored = dashboard.selected_item_index(rows,previous,
                                        **({'hint':hint,'ticket':ticket} if supported and strategy=='hint' else {}))
                                    selected_at = time.perf_counter()
                                    assert restored==expected
                                    current = rows[restored]
                                    render_ready_at = time.perf_counter()
                                after = store.cache_stats()
                                samples.append({'selection_ms':(selected_at-started)*1000,
                                    'selection_and_page_ms':(render_ready_at-started)*1000,
                                    'page_queries':after['page_queries']-before['page_queries'],
                                    'decoded_rows':after['decoded_rows']-before['decoded_rows']})
                                metadata.append((current['_source_id'],current['_item_id'],current['title'],
                                                 current['_body_ref'].story_url,current['_body_ref'].digest))
                            assert len(set(metadata))==1
                            # A real complete body read happens only after timings.
                            assert dashboard.item_body(current).startswith('OWN_')
                            assert after['entries']<=after['max_entries'] and after['estimated_bytes']<=after['max_bytes']
                            results.append({'scope':scope,'include_filtered':include,'target':label,'cache':cache,
                                'expected_index':expected,'hint':hint,'samples':samples,
                                'metadata_signature':hashlib.sha256(repr(metadata[0]).encode()).hexdigest(),
                                'median_selection_ms':statistics.median(sample['selection_ms'] for sample in samples),
                                'median_selection_and_page_ms':statistics.median(sample['selection_and_page_ms'] for sample in samples)})
        assert connection.total_changes>revision
        assert connection.execute('SELECT source_id,item_id,read,saved,hidden FROM items '
                                  'ORDER BY source_id,item_id').fetchall()==original_flags
        return {'records':count,'sources':sources,'hint_supported':supported,'strategy':strategy,'observations':results,
                'initial_archive_signature':original,'archive_signature':archive_digest(connection),
                'source_refreshes':serial,'flags_unchanged':True,'independent_ordinal_parity':True,
                'measured_body_reads':0,'complete_current_body_checks':True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts',type=int,nargs='+',default=[5000,15000])
    parser.add_argument('--sources',type=int,default=8)
    parser.add_argument('--repetitions',type=int,default=5)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--strategy',choices=('ordinal','hint'),default='hint',
                        help='ordinal is the unchanged rank-lookup control; hint uses verified tickets/warm rows')
    options = parser.parse_args()
    if (not 3<=options.sources<=40 or not 1<=options.repetitions<=10 or
        any(not 1000<=count<=15000 for count in options.counts)):
        parser.error('sources 3..40, repetitions 1..10, records 1000..15000')
    if options.output and not options.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be inside the system temporary directory')
    def forbidden(*args,**kwargs):
        raise AssertionError('network forbidden')
    with mock.patch.object(dashboard.time,'time',lambda:NOW),mock.patch.object(dashboard,'fetch_url',forbidden):
        report = {'python':sys.version.split()[0],'sqlite':dashboard.sqlite3.sqlite_version,
            'source_sha256':{name:hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
                             for name,module in (('dashboard.py',dashboard),('queue_store.py',dashboard.queue_store))},
            'strategy':options.strategy,
            'scope':'Finite generated archives, real body refreshes before cases, full-window ordinal oracle, no measured body reads. '
                    'Imports, cache eviction and warm priming are outside selection timings. '
                    'Ordinal control and hints share final source code and identical generated transformations. '
                    'No private config/cache/accounts/network/native input or media performance proof.',
            'fixtures':[probe(count,options.sources,options.repetitions,options.strategy) for count in options.counts]}
    if options.output:
        options.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({**{key:report[key] for key in ('python','sqlite','source_sha256','strategy','scope')},
        'fixtures':[{'records':row['records'],'hint_supported':row['hint_supported'],
                     'cases':len(row['observations']),'source_refreshes':row['source_refreshes'],
                     'flags_unchanged':row['flags_unchanged'],
                     'independent_ordinal_parity':row['independent_ordinal_parity']}
                    for row in report['fixtures']]},indent=2))


if __name__ == '__main__':
    main()
