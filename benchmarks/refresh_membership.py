"""Finite body-only refresh timings; generated archives, not native latency."""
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
from benchmarks.queue_counts import NOW, seed
from item_store import BodyStore


def signature(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def probe(count, sources, repetitions):
    with tempfile.TemporaryDirectory(prefix='signal-dash-membership-probe-') as directory, \
         contextlib.closing(dashboard.open_cache(Path(directory)/'fixture.sqlite3')) as connection, \
         contextlib.closing(BodyStore(connection)) as bodies:
        configured = seed(connection, count, sources, True)
        with connection:
            connection.execute('UPDATE items SET read=(position%4=0),saved=(position%7=0),hidden=(position%29=0)')
        identity = configured[0]['id']
        original = [json.loads(value[0]) for value in connection.execute(
            'SELECT data FROM items WHERE source_id=? ORDER BY position', (identity,))]
        original_flags = connection.execute(
            'SELECT source_id,item_id,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall()
        with contextlib.closing(dashboard.make_queue_store(connection, configured, bodies)) as store:
            store.tick(NOW)
            result = []
            for include in (False,True):
                store.set_include_filtered(include)
                expected = store.counts()
                timings = []
                for generation in range(repetitions):
                    rows = [{**row,'body':f'OWN_BODY_VERSION_{include}_{generation}_{i} '+row['body']}
                            for i,row in enumerate(original)]
                    prepared = dashboard.prepare_cache_items(identity,rows)
                    started = time.perf_counter()
                    snapshot = store.source_snapshot(identity,prepared)
                    before = (time.perf_counter()-started)*1000
                    started = time.perf_counter()
                    dashboard.cache_items(connection,identity,prepared,30)
                    commit = (time.perf_counter()-started)*1000
                    started = time.perf_counter()
                    store.source_changed(snapshot)
                    actual = store.counts()
                    after = (time.perf_counter()-started)*1000
                    timings.append({'before_ms':before,'commit_ms':commit,'after_ms':after})
                    assert actual == expected == store._count_values(), 'badge parity failed'
                    assert connection.execute('SELECT source_id,item_id,read,saved,hidden FROM items '
                                              'ORDER BY source_id,item_id').fetchall() == original_flags
                    del snapshot
                result.append({'include_filtered':include,'samples':timings,
                    'badge_median_ms':statistics.median(row['before_ms']+row['after_ms'] for row in timings),
                    'commit_median_ms':statistics.median(row['commit_ms'] for row in timings),
                    'total_refresh_median_ms':statistics.median(sum(row.values()) for row in timings),
                    'badge_signature':signature(expected)})
            assert bodies.cache_stats()['misses'] == 0 and store.cache_stats()['decoded_rows'] == 0
            # Reader correctness is checked after timings, never warming bodies
            # for the work being measured. Include hidden rows in the assertion.
            current = dashboard.cached_items(connection,identity,body_store=bodies)
            assert all('OWN_BODY_VERSION_True_' in dashboard.item_body(row) for row in current)
            assert all('OWN_BODY_VERSION_True_' in json.loads(row[0])['body'] for row in connection.execute(
                'SELECT data FROM items WHERE source_id=?', (identity,)))
            archive = connection.execute('SELECT source_id,item_id,position,data,read,saved,hidden,summary '
                                         'FROM items ORDER BY source_id,item_id').fetchall()
            return {'records':count,'sources':sources,'refresh_records':len(original),'modes':result,
                    'archive_signature':signature(archive),'full_count_parity':True,
                    'flags_unchanged':True,'new_bodies_checked':True,
                    'count_body_reads':0,'count_decoded_rows':0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts',type=int,nargs='+',default=[5000,15000])
    parser.add_argument('--sources',type=int,default=8)
    parser.add_argument('--repetitions',type=int,default=5)
    parser.add_argument('--output',type=Path)
    options = parser.parse_args()
    if (not 3 <= options.sources <= 40 or not 1 <= options.repetitions <= 10 or
            any(not options.sources <= count <= 15000 for count in options.counts)):
        parser.error('sources 3..40, repetitions 1..10, counts source-count..15000')
    if options.output and not options.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be inside the system temporary directory')
    def forbidden(*args,**kwargs):
        raise AssertionError('network forbidden')
    with mock.patch.object(dashboard.time,'time',lambda:NOW), mock.patch.object(dashboard,'fetch_url',forbidden):
        report = {'python':sys.version.split()[0],'sqlite':dashboard.sqlite3.sqlite_version,
            'queue_store_sha256':hashlib.sha256(Path(dashboard.queue_store.__file__).read_bytes()).hexdigest(),
            'scope':'Finite generated source-body updates, partial read/save/hide flags and literal filters. '
                    'Preparation, independent recounts and reader checks are outside timings. '
                    'No private config/cache/accounts/network or native terminal/media measurements.',
            'fixtures':[probe(count,options.sources,options.repetitions) for count in options.counts]}
    if options.output:
        options.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({**{key:report[key] for key in ('python','sqlite','queue_store_sha256','scope')},
        'fixtures':[{**{key:row[key] for key in ('records','sources','refresh_records','full_count_parity','flags_unchanged')},
                     'modes':[{key:mode[key] for key in ('include_filtered','badge_median_ms','commit_median_ms',
                                                       'total_refresh_median_ms')} for mode in row['modes']]}
                    for row in report['fixtures']]},indent=2))


if __name__ == '__main__':
    main()
