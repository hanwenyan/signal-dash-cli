#!/usr/bin/env python3
"""Opt-in official availability metadata check; no accounts, model calls or media."""
from collections import Counter
import contextlib
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
import tracemalloc
from unittest import mock
import argparse

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard
import modelstudio_sources
from source_transport import SourceTransport


class Inventory(HTMLParser):
    """Independent count of publisher table-row days, not adapter metadata."""
    def __init__(self):
        super().__init__()
        self.active,self.root_count,self.row,self.cell = False,0,None,None
        self.days = Counter()
    def handle_starttag(self,tag,attrs):
        attrs = dict(attrs)
        if tag=='article' and 'markdown-body' in attrs.get('class','').split():
            self.active = True
            self.root_count += 1
        if self.active and tag=='tr':
            self.row = []
        if self.row is not None and tag=='td':
            self.cell = []
    def handle_data(self,value):
        if self.cell is not None:
            self.cell.append(value)
    def handle_endtag(self,tag):
        if tag=='td' and self.cell is not None:
            self.row.append(''.join(self.cell).strip())
            self.cell = None
        if tag=='tr' and self.row is not None:
            if self.row:
                assert len(self.row) in {4,5}
                self.days[self.row[1]] += 1
            self.row = None
        if tag=='article':
            self.active = False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--revalidate',action='store_true')
    parser.add_argument('--output',type=Path)
    args = parser.parse_args()
    if not args.live:
        parser.error('--live is required; this makes a public metadata request')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('--output must be inside the system temporary directory')
    provider = 'modelstudio-models'
    source = next(row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml')) if row['id']==provider)
    original,requests,payloads = dashboard.fetch_source_metadata,[],[]
    def fetch(row,url,headers=None,response_metadata=None):
        assert row['id']==provider and url==modelstudio_sources.URLS[provider]
        receipt = {'conditional':bool(headers),'decoded_bytes':0,'not_modified':False}
        requests.append(receipt)
        try:
            data = original(row,url,headers,response_metadata)
        except dashboard.SourceNotModified:
            receipt['not_modified'] = True
            raise
        receipt['decoded_bytes'] = len(data)
        payloads.append(data)
        return data
    started = time.monotonic()
    with contextlib.closing(SourceTransport()) as transport,transport.activate(), \
         contextlib.closing(dashboard.open_cache(':memory:')) as connection, \
         mock.patch.object(dashboard,'fetch_source_metadata',side_effect=fetch):
        first = dashboard.refresh_source(source)
        assert first.items and first.feed_digest
        inventory = Inventory()
        inventory.feed(payloads[0].decode())
        inventory.close()
        assert inventory.root_count==1 and not inventory.active
        assert inventory.days==Counter({row['published']:int(row['_availability_rows']) for row in first.items})
        assert len(first.items)==len(inventory.days)
        assert len({row['id'] for row in first.items})==len(first.items)
        assert all(not dashboard.item_images(row) and not row.get('video') for row in first.items)
        dashboard.commit_source_refresh(connection,source,first)
        cached = dashboard.cached_items(connection,provider)
        fields = ('id','title','body','published','url','_date_basis','_note_digest','_availability_rows')
        assert [tuple(row.get(key,'') for key in fields) for row in cached]==[
            tuple(row.get(key,'') for key in fields) for row in first.items]
        assert len(dashboard.deduplicate_items(cached))==len(cached)
        revalidation,item_writes = 'not requested',None
        if args.revalidate:
            dashboard.load_source_state(connection,source)
            state = {key:source.get('_'+key,'') for key in dashboard.HTTP_STATE_FIELDS}
            second = dashboard.refresh_source(source,state)
            assert second.items is None,'unchanged document did not reuse its parsed snapshot'
            revalidation = 'HTTP 304' if requests[-1]['not_modified'] else 'identical validated snapshot; no HTTP 304'
            statements = []
            connection.set_trace_callback(statements.append)
            try:
                dashboard.record_source_unchanged(connection,provider,second)
            finally:
                connection.set_trace_callback(None)
            item_writes = sum(sql.lstrip().upper().startswith(('INSERT INTO ITEMS ','UPDATE ITEMS ','DELETE FROM ITEMS ')) for sql in statements)
            assert item_writes==0
    samples = []
    for _ in range(5):
        before = time.perf_counter()
        modelstudio_sources.parse_updates(provider,payloads[0])
        samples.append((time.perf_counter()-before)*1000)
    tracemalloc.start()
    measured = modelstudio_sources.parse_updates(provider,payloads[0])
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert len(measured)==len(cached)
    dashboard.clear_content_caches()
    report = {'checked_at':datetime.now(timezone.utc).isoformat(),'provider':provider,'status':'ok',
              'publisher_rows':sum(inventory.days.values()),'availability_days':len(cached),
              'newest_publisher_day':max(inventory.days),'oldest_publisher_day':min(inventory.days),
              'requests':requests,'cache_round_trip':'passed','independent_days_preserved':True,
              'revalidation':revalidation,'unchanged_item_writes':item_writes,
              'parse_median_ms':round(statistics.median(samples),3),'parse_peak_python_bytes':peak,
              'seconds':round(time.monotonic()-started,3),
              'scope':'Finite official public availability-table metadata, parsing and disposable in-memory cache checks. '
                      'No private config/cache, account, model API, linked pages or media. Dates are regional availability, '
                      'not worldwide first release. Not continued availability, full upstream coverage, native latency or leak proof.'}
    rendered = json.dumps(report,indent=2)+'\n'
    if args.output:
        args.output.write_text(rendered)
    print(rendered,end='')


if __name__=='__main__':
    main()
