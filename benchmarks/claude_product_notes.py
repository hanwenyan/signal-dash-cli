#!/usr/bin/env python3
"""Opt-in official product-note check: one GET, or two with --revalidate.

No private configuration/cache, accounts, linked documentation, scripts or media.
Independent publisher-day and readable-text inventories are compared with the
adapter, then a disposable cache round trip and unchanged-write check are run.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
import claude_products
from source_transport import SourceTransport

_VOID = {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}
_HIDDEN = {'script','style','noscript','template','nav','aside','footer','button','form','iframe','video','audio','svg'}


class Inventory(HTMLParser):
    """Read date headings/data directly; no production tree or section walker."""
    def __init__(self):
        super().__init__()
        self.stack, self.rows = [], []
        self.scope, self.heading, self.current = None, None, None
        self.roots = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        hidden = bool(self.stack and self.stack[-1][1]) or tag in _HIDDEN or 'hidden' in attrs or attrs.get('aria-hidden') == 'true'
        if not hidden and tag == 'div' and attrs.get('data-hc-section') == 'body':
            assert self.scope is None
            self.scope = len(self.stack)
            self.roots += 1
        if self.scope is not None and not hidden and tag in {'h2','h3'}:
            self.current = None
            self.heading = [tag, attrs.get('id',''), []]
        if tag not in _VOID:
            self.stack.append((tag, hidden))

    def handle_endtag(self, tag):
        if self.heading is not None and tag == self.heading[0]:
            kind,anchor,parts = self.heading
            if kind == 'h3':
                label = ' '.join(''.join(parts).split())
                day = datetime.strptime(label,'%B %d, %Y').date().isoformat()
                self.current = {'day':day,'anchor':anchor,'parts':[]}
                self.rows.append(self.current)
            self.heading = None
        index = next((index for index in range(len(self.stack)-1,-1,-1) if self.stack[index][0] == tag),None)
        if index is not None:
            if index == self.scope:
                self.scope = self.current = None
            del self.stack[index:]

    def handle_data(self, data):
        if self.scope is None or not self.stack or self.stack[-1][1]:
            return
        if self.heading is not None:
            self.heading[2].append(data)
        elif self.current is not None:
            self.current['parts'].append(data)


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts=[]
    def handle_data(self, data):
        self.parts.append(data)


def inventory(payload, items):
    parser=Inventory()
    parser.feed(payload.decode('utf-8'))
    parser.close()
    assert parser.roots == 1 and parser.scope is None
    assert len(parser.rows) == len(items)
    assert [(row['day'],row['anchor']) for row in parser.rows] == [
        (row['published'],row['url'].rsplit('#',1)[-1]) for row in items]
    # Ignore whitespace inserted between HTML blocks; literal example/newline
    # fidelity is covered by unit tests. All visible characters/order remain.
    for original,item in zip(parser.rows,items):
        text=Text()
        text.feed(item['body'])
        text.close()
        assert ''.join(''.join(original['parts']).split()) == ''.join(''.join(text.parts).split()), 'publisher text lost or mixed'
    return len(parser.rows)


def probe(revalidate=False):
    source={'id':'claude-product','title':'Claude · Product Updates','type':'index',
            'provider':'claude-product','group':'Workflows & ideas','refresh_minutes':'60'}
    requests,payloads=[],[]
    original=dashboard.fetch_source_metadata
    def fetch(row,url,headers=None,response_metadata=None):
        assert url == claude_products.URL and row['id'] == source['id']
        assert len(requests) < (2 if revalidate else 1), 'request budget exhausted'
        record={'conditional':bool(headers),'decoded_bytes':0,'not_modified':False}
        requests.append(record)
        try:
            payload=original(row,url,headers,response_metadata)
        except dashboard.SourceNotModified:
            record['not_modified']=True
            raise
        record['decoded_bytes']=len(payload)
        payloads.append(payload)
        return payload
    started=time.monotonic()
    try:
        with closing(SourceTransport()) as owner, owner.activate(), \
                closing(dashboard.open_cache(':memory:')) as connection, \
                mock.patch.object(dashboard,'fetch_source_metadata',side_effect=fetch):
            first=dashboard.refresh_source(source)
            assert first.items is not None
            rows=list(first.items)
            days=inventory(payloads[0],rows)
            assert all(not dashboard.item_images(row) and not row.get('video') for row in rows)
            assert len({row['id'] for row in rows}) == len(rows)
            dashboard.commit_source_refresh(connection,source,first)
            cached=dashboard.cached_items(connection,source['id'])
            fields=('id','title','url','body','published','_note_digest','_release_scope','_date_basis')
            assert [tuple(row.get(field,'') for field in fields) for row in cached] == [
                tuple(row.get(field,'') for field in fields) for row in rows]
            validation,item_writes='not requested',None
            if revalidate:
                dashboard.load_source_state(connection,source)
                state={field:source.get('_'+field,'') for field in dashboard.HTTP_STATE_FIELDS}
                second=dashboard.refresh_source(source,state)
                assert second.items is None, 'changed publisher content; re-run once it is stable'
                statements=[]
                connection.set_trace_callback(statements.append)
                try:
                    dashboard.record_source_unchanged(connection,source['id'],second)
                finally:
                    connection.set_trace_callback(None)
                item_writes=sum(bool(re.match(r'\s*(?:INSERT INTO|UPDATE|DELETE FROM) items\b',sql,re.I)) for sql in statements)
                assert item_writes == 0
                validation='HTTP 304' if requests[-1]['not_modified'] else 'identical validated content'
            return {'status':'ok','updates':len(rows),'publisher_days':days,
                    'full_readable_text_inventory':'passed','cache_round_trip':'passed',
                    'newest_day':max(row['published'] for row in rows),
                    'oldest_day':min(row['published'] for row in rows),
                    'response_sha256':hashlib.sha256(payloads[0]).hexdigest(),
                    'requests':requests,'revalidation':validation,'unchanged_item_writes':item_writes,
                    'seconds':round(time.monotonic()-started,3)}
    except Exception as error:
        return {'status':'failed','error_type':type(error).__name__,
                'http_status':getattr(error,'code',None),'requests':requests,
                'seconds':round(time.monotonic()-started,3)}
    finally:
        dashboard.clear_content_caches()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--revalidate',action='store_true')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if not args.live:
        parser.error('--live is required; this check makes public metadata requests')
    temporary_roots = (Path(tempfile.gettempdir()).resolve(), Path('/tmp').resolve())
    if args.output and (not any(args.output.resolve().is_relative_to(root) for root in temporary_roots) or args.output.exists()):
        parser.error('--output must be a new file in the system temporary directory or /tmp')
    result={'checked_at':datetime.now(timezone.utc).isoformat(),'source':probe(args.revalidate),
            'scope':'Finite public HTTP, independent article inventory and disposable cache checks. '
                    'No private config/cache, auth, paid calls, linked pages, scripts or media. '
                    'Not complete topic coverage, continued availability, native latency or long-session resource proof.'}
    output=json.dumps(result,indent=2)+'\n'
    if args.output:
        args.output.write_text(output)
    print(output,end='')
    return 0 if result['source']['status']=='ok' else 1


if __name__ == '__main__':
    raise SystemExit(main())
