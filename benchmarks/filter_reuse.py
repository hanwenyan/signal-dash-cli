"""Finite warm-mode toggles after body refreshes; generated data, not native paint."""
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

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard
from benchmarks.queue_counts import NOW, archive_digest, seed
from item_store import BodyStore


def probe(records,sources,repetitions):
    with tempfile.TemporaryDirectory(prefix='signal-dash-filter-probe-') as directory, \
         contextlib.closing(dashboard.open_cache(Path(directory)/'fixture.sqlite3')) as connection, \
         contextlib.closing(BodyStore(connection)) as bodies:
        configured=seed(connection,records,sources,True)
        with connection:
            connection.execute('UPDATE items SET read=(position%4=0),saved=(position%7=0),hidden=(position%29=0)')
        original_flags=connection.execute('SELECT source_id,item_id,read,saved,hidden FROM items '
                                          'ORDER BY source_id,item_id').fetchall()
        identity=configured[0]['id']
        original=[json.loads(value[0]) for value in connection.execute(
            'SELECT data FROM items WHERE source_id=? ORDER BY position',(identity,))]
        with contextlib.closing(dashboard.make_queue_store(connection,configured,bodies)) as store:
            store.tick(NOW)
            expected={}
            for mode in (False,True,False):
                store.set_include_filtered(mode)
                expected[mode]=store.counts()
            count_values=store._count_values
            calls=[]
            def count(restriction='',arguments=()):
                calls.append(restriction)
                return count_values(restriction,arguments)
            samples=[]
            with mock.patch.object(store,'_count_values',count):
                for generation in range(repetitions):
                    prepared=dashboard.prepare_cache_items(identity,[
                        {**row,'body':f'OWN_FILTER_VERSION_{generation} '+row['body']} for row in original])
                    snapshot=store.source_snapshot(identity,prepared)
                    dashboard.cache_items(connection,identity,prepared,30)
                    store.source_changed(snapshot)
                    calls.clear()
                    started=time.perf_counter()
                    for mode in (True,False):
                        store.set_include_filtered(mode)
                        assert store.counts()==expected[mode]
                    elapsed=(time.perf_counter()-started)*1000
                    samples.append({'toggle_pair_ms':elapsed,'full_recounts':calls.count('')})
                    for mode in (True,False):
                        store.set_include_filtered(mode)
                        assert store.counts()==count_values()
                        assert len(store._filter_counts)<=1
            assert connection.execute('SELECT source_id,item_id,read,saved,hidden FROM items '
                                      'ORDER BY source_id,item_id').fetchall()==original_flags
            assert bodies.cache_stats()['misses']==0 and store.cache_stats()['decoded_rows']==0
            return {'records':records,'sources':sources,'refresh_records':len(original),
                'samples':samples,'median_toggle_pair_ms':statistics.median(row['toggle_pair_ms'] for row in samples),
                'median_full_recounts':statistics.median(row['full_recounts'] for row in samples),
                'count_signature':hashlib.sha256(json.dumps(expected,sort_keys=True).encode()).hexdigest(),
                'archive_signature':archive_digest(connection),'flags_unchanged':True,
                'full_count_parity':True,'measured_body_reads':0,'decoded_rows':0}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts',type=int,nargs='+',default=[5000,15000])
    parser.add_argument('--sources',type=int,default=8)
    parser.add_argument('--repetitions',type=int,default=5)
    parser.add_argument('--output',type=Path)
    options=parser.parse_args()
    if (not 3<=options.sources<=40 or not 1<=options.repetitions<=10 or
        any(not options.sources<=count<=15000 for count in options.counts)):
        parser.error('sources 3..40, repetitions 1..10, records source-count..15000')
    if options.output and not options.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be inside the system temporary directory')
    def forbidden(*args,**kwargs):
        raise AssertionError('network forbidden')
    with mock.patch.object(dashboard.time,'time',lambda:NOW),mock.patch.object(dashboard,'fetch_url',forbidden):
        report={'python':sys.version.split()[0],'sqlite':dashboard.sqlite3.sqlite_version,
            'queue_store_sha256':hashlib.sha256(Path(dashboard.queue_store.__file__).read_bytes()).hexdigest(),
            'scope':'Finite generated archives with two warmed filter modes, real body imports and partial flags. '
                    'Preparation/imports/independent parity checks outside toggle timings. No private data/network/native UI proof.',
            'fixtures':[probe(count,options.sources,options.repetitions) for count in options.counts]}
    if options.output:
        options.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({**{key:report[key] for key in ('python','sqlite','queue_store_sha256','scope')},
        'fixtures':[{key:row[key] for key in ('records','median_toggle_pair_ms','median_full_recounts','full_count_parity')}
                    for row in report['fixtures']]},indent=2))


if __name__=='__main__':
    main()
