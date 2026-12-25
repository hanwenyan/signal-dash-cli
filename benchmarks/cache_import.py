#!/usr/bin/env python3
"""Finite import preparation/commit probe; generated content, disposable cache.

Supports the previous unprepared build for comparison. Timings and Python traced
allocations are separate; this does not measure native Ghostty latency or RSS.
"""
import argparse
import contextlib
from datetime import datetime, timezone
import gc
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
import tracemalloc
from unittest import mock

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo',type=Path,default=Path(__file__).resolve().parents[1])
parser.add_argument('--counts',nargs='+',type=int,default=[120,1287,5000])
parser.add_argument('--repetitions',type=int,default=5)
parser.add_argument('--reader-checkpoints',action='store_true',help='use the live reader background-checkpoint policy when available')
args = parser.parse_args()
if not 1 <= args.repetitions <= 10 or any(not 2 <= count <= 5000 for count in args.counts):
    parser.error('counts must be 2..5000 and repetitions 1..10')
sys.path.insert(0,str(args.repo.resolve()))
import dashboard

def fixture(count,rich):
    return ('<rss><channel>' + ''.join(
        f'<item><title>Release {i:04}</title><link>https://fixture.invalid/release/{i}</link>'
        f'<pubDate>{datetime.fromtimestamp(1791676800+i*60,timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")}</pubDate>'
        '<description><![CDATA[' + (f'<p>OWN_BODY_{i:04}_COMPLETE_END</p>'+
        '<p>Full supplied release context: <strong>capacity and price</strong>; details stay in the reader.</p>'*8+
        f'<img src="https://fixture.invalid/image/{i}.png"/><a href="https://fixture.invalid/source/{i}">Source</a>'
        if rich else f'OWN_BODY_{i:04}_COMPLETE_END') + ']]></description></item>' for i in range(count)
    ) + '</channel></rss>').encode()

def row_hash(connection):
    digest = hashlib.sha256()
    for row in connection.execute('SELECT source_id,item_id,position,data,read,saved,hidden,summary,summary_version,'
                                  + ','.join(dashboard.queue_store.PROJECTION_NAMES)+' FROM items ORDER BY item_id'):
        digest.update(repr(row).encode())
    return digest.hexdigest()

prepared_path = hasattr(dashboard,'refresh_prepared_source')
refresh = dashboard.refresh_prepared_source if prepared_path else dashboard.refresh_source
reports = []
for count in args.counts:
    for rich in (False,True):
        payload = fixture(count,rich)
        source = {'id':'feed','title':'Releases','type':'rss','url':'https://fixture.invalid/feed'}
        prepare_times,commit_times,prepared_bytes,hashes,changes = [],[],[],[],[]
        with mock.patch.object(dashboard,'fetch_url',return_value=payload), \
                mock.patch.object(dashboard.time,'time',return_value=1000), \
                mock.patch.object(dashboard,'materialize_image',side_effect=AssertionError('media download')):
            for _ in range(args.repetitions):
                dashboard.clear_content_caches()
                with tempfile.TemporaryDirectory(prefix='signal-dash-import-bench-') as directory, \
                        contextlib.closing(dashboard.open_cache(Path(directory)/'fixture.sqlite3')) as connection, \
                        (contextlib.closing(dashboard.cache_backend.Checkpoints(connection))
                         if args.reader_checkpoints and hasattr(dashboard,'cache_backend') else contextlib.nullcontext()) as checkpoints:
                    start = time.perf_counter()
                    update = refresh(source,force=True)
                    prepare_times.append((time.perf_counter()-start)*1000)
                    assert len(update.items)==count
                    if prepared_path:
                        prepared_bytes.append(sum(len(row.data.encode())+len(row.summary.encode()) for row in update.items.rows))
                    start = time.perf_counter()
                    dashboard.cache_items(connection,'feed',update.items,retain_days=30,http_state=update)
                    commit_times.append((time.perf_counter()-start)*1000)
                    hashes.append(row_hash(connection))
                    changes.append(connection.total_changes)
                    assert connection.execute('SELECT COUNT(*) FROM items').fetchone()[0]==count
                    first,last = update.items[0],update.items[-1]
                    for original in (first,last):
                        data = connection.execute('SELECT data FROM items WHERE source_id=? AND item_id=?',
                            ('feed',dashboard.item_id('feed',original))).fetchone()[0]
                        assert json.loads(data)['body']==original['body']
                    dashboard.set_item_flag(connection,'feed',first,'saved',True)
                    if prepared_path:
                        assert json.loads(connection.execute('SELECT data FROM items WHERE saved=1').fetchone()[0])['body']==first['body']
                    del update,first,last,original
            assert len(set(hashes))==1 and len(set(changes))==1
            dashboard.clear_content_caches()
            gc.collect()
            tracemalloc.start()
            update = refresh(source,force=True)
            current,peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            report = {'entries':count,'rich_html':rich,'payload_bytes':len(payload),'samples':args.repetitions,
                      'fetch_parse_prepare_median_ms':statistics.median(prepare_times),
                      'ui_import_median_ms':statistics.median(commit_times),
                      'original_rows_digest':hashes[0],'first_and_last_complete_bodies':'passed',
                      'prepared_path':prepared_path,'serialized_prepared_bytes':prepared_bytes[0] if prepared_bytes else None,
                      'row_changes':changes[0],'traced_prepared_current_bytes':current,'traced_prepared_peak_bytes':peak}
            del update
            dashboard.clear_content_caches()
            reports.append(report)
print(json.dumps({'python':sys.version.split()[0],
    'reader_checkpoint_policy':args.reader_checkpoints,
    'scope':'Finite warm generated snapshots with cold bounded derived caches per sample. Background preparation and '
            'synchronous UI commits separated. Traced allocation is not process RSS, native latency or long-session leak proof. '
            'No network, private config/cache, accounts or media access.', 'fixtures':reports},indent=2))
