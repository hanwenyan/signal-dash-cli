"""Finite WAL growth/recovery with a held reader; generated data, no user cache."""
import argparse
import contextlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import cache_backend
import dashboard

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--updates',type=int,default=64)
parser.add_argument('--body-kib',type=int,default=32)
args=parser.parse_args()
if not 1<=args.updates<=128 or not 1<=args.body_kib<=64:
    parser.error('use 1..128 updates and 1..64 KiB bodies')
if not cache_backend.wal_reset_fixed():
    print(json.dumps({'python':sys.version.split()[0],'sqlite':sqlite3.sqlite_version,
        'wal_supported':False,'reason':'WAL-reset fix missing; probe did not create a cache'}))
    raise SystemExit(0)

def post(label):
    return {'source':'Feed','title':'Article','url':'https://fixture.invalid/article','_kind':'feed',
            'body':label+' '+('complete supplied context '*((args.body_kib*1024)//26))}

with tempfile.TemporaryDirectory(prefix='signal-dash-checkpoint-') as directory:
    cache=Path(directory)/'fixture.sqlite3'
    wal=Path(str(cache)+'-wal')
    with contextlib.closing(dashboard.open_cache(cache)) as writer:
        dashboard.cache_items(writer,'feed',[post('OLD_END')],retain_days=30)
        dashboard.set_item_flag(writer,'feed',dashboard.cached_items(writer,'feed')[0],'saved',True)
        writer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
        peak=0
        with contextlib.closing(sqlite3.connect(cache.as_uri()+'?mode=ro',uri=True,timeout=.05)) as reader:
            reader.execute('PRAGMA query_only=ON')
            reader.execute('BEGIN')
            original=reader.execute('SELECT data FROM items').fetchone()[0]
            for index in range(args.updates):
                dashboard.cache_items(writer,'feed',[post(f'NEW_{index:03}_END')],retain_days=30)
                peak=max(peak,wal.stat().st_size)
            held=writer.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()
            assert reader.execute('SELECT data FROM items').fetchone()[0]==original
            assert held[1]>held[2],held
            reader.rollback()
        completed=writer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
        assert completed==(0,0,0),completed
        after=wal.stat().st_size if wal.exists() else 0
        assert after==0
        data,saved=writer.execute('SELECT data,saved FROM items').fetchone()
        assert json.loads(data)['body']==post(f'NEW_{args.updates-1:03}_END')['body'] and saved==1
        info=cache_backend.describe(writer)
    sidecars_after_close={suffix:Path(str(cache)+suffix).exists() for suffix in ('-wal','-shm')}
    assert not any(sidecars_after_close.values()),sidecars_after_close
dashboard.clear_content_caches()
print(json.dumps({'python':sys.version.split()[0],'sqlite':sqlite3.sqlite_version,'wal_supported':True,
    'updates':args.updates,'body_kib':args.body_kib,'wal_peak_bytes_with_held_reader':peak,
    'held_reader_checkpoint':held,'released_reader_checkpoint':completed,'wal_bytes_after_checkpoint':after,
    'sidecars_after_clean_close':sidecars_after_close,'complete_latest_body_and_saved_flag':True,
    'synchronous':info['synchronous'],'automatic_checkpoint_pages':info['automatic_checkpoint_pages'],
    'scope':'Finite generated writes and a controlled held reader. Manual truncate is used only by this probe, '
            'not the UI. Not a long-session disk/RAM cap, leak or native latency proof.'},indent=2))
