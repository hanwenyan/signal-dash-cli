#!/usr/bin/env python3
"""Finite rule/queue latency on generated archives; no accounts or network."""
import argparse
import contextlib
import json
from pathlib import Path
import sys
import time
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard
import author_mutes
from author_panel import AuthorPanel
from item_store import BodyStore


def measure(count):
    source={'id':'reddit','title':'Generated Reddit','type':'rss','url':'https://www.reddit.com/r/fixture/.rss'}
    items=[{'title':f'Post {i:05}','body':f'OWN_COMPLETE_BODY_{i:05}', 'author':'/u/repeat' if i%2==0 else '/u/other',
            'published':'2026-10-13T12:00:00Z','url':f'https://www.reddit.com/r/fixture/comments/post{i}/','_kind':'feed'} for i in range(count)]
    with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
        dashboard.cache_items(connection,'reddit',items)
        with contextlib.closing(BodyStore(connection)) as bodies:
            store=dashboard.make_queue_store(connection,[source],bodies)
            try:
                store.counts()
                panel=AuthorPanel(source,'repeat',('items','post',0,-1))
                start=time.perf_counter()
                panel.refresh(connection,source)
                open_ms=(time.perf_counter()-start)*1000
                with mock.patch.object(bodies,'read',side_effect=AssertionError('body load')):
                    start=time.perf_counter()
                    snapshot=store.author_snapshot('reddit','repeat')
                    author_mutes.set_muted(connection,source,'repeat',True)
                    store.authors_changed(snapshot,dashboard.queue_store.policies([source],dashboard.filter_values))
                    del snapshot
                    store.counts()
                    rows=store.rows(source_id='reddit')
                    assert len(rows)==count//2 and rows[0]['author']=='/u/other'
                    panel.refresh(connection,source)
                    apply_ms=(time.perf_counter()-start)*1000
                    start=time.perf_counter()
                    for _ in range(100):
                        panel.move(1); panel.refresh(connection,source); panel.render(45,36)
                    warm_ms=(time.perf_counter()-start)*1000
                    snapshot=store.author_snapshot('reddit','repeat')
                    author_mutes.set_muted(connection,source,'repeat',False)
                    store.authors_changed(snapshot,dashboard.queue_store.policies([source],dashboard.filter_values))
                    del snapshot
                    assert len(store.rows(source_id='reddit'))==count
                result={'records':count,'open_ms':round(open_ms,3),'apply_with_counts_and_page_ms':round(apply_ms,3),
                        'warm_100_navigations_ms':round(warm_ms,3),'body_loads':0,'mute_undo_visibility':'passed',
                        'scope':'Finite generated in-memory metadata/queue samples, not native Ghostty, cold disk, RSS or long-session proof.'}
            finally:
                store.close()
    dashboard.clear_content_caches()
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts',type=int,nargs='+',default=[1000,10000])
    args=parser.parse_args()
    if any(not 2<=count<=20000 or count%2 for count in args.counts):
        parser.error('counts must be even integers from 2 to 20000')
    print(json.dumps([measure(count) for count in args.counts],indent=2))
