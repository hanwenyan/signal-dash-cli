#!/usr/bin/env python3
"""Opt-in official company-news HTTP/inventory/cache check, two GETs at most.

Only the shared xai-news source is read. No private config/cache, X login, API
token, paid endpoint, linked article, media or installed service is accessed.
"""
import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard
import source_transport

URL='https://x.ai/news'


class _Tree(HTMLParser):
    """Independent flat DOM inventory, without the production card selectors."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root={'tag':'root','attrs':{},'children':[]}
        self.stack=[self.root]
    def handle_starttag(self,tag,attrs):
        node={'tag':tag,'attrs':dict(attrs),'children':[]}
        self.stack[-1]['children'].append(node)
        if tag not in {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}:
            self.stack.append(node)
    def handle_data(self,text):self.stack[-1]['children'].append(text)
    def handle_endtag(self,tag):
        index=next((index for index in range(len(self.stack)-1,0,-1) if self.stack[index]['tag']==tag),None)
        if index is not None:del self.stack[index:]


def _text(node):
    if isinstance(node,str):return node
    if node['tag'] in {'script','style'}:return ''
    return ''.join(_text(child) for child in node['children'])


def _walk(node):
    if isinstance(node,str):return
    yield node
    if node['tag'] not in {'script','style','header','footer','nav'}:
        for child in node['children']:yield from _walk(child)


def inventory(payload):
    parser=_Tree()
    parser.feed(payload.decode('utf-8'))
    parser.close()
    records={}
    for node in _walk(parser.root):
        href=node['attrs'].get('href','')
        if node['tag']!='a' or not re.fullmatch(r'/news/[A-Za-z0-9._-]+/?',href):continue
        descendants=list(_walk(node))
        titles=[' '.join(_text(child).split()) for child in descendants if child['tag'] in {'h1','h2','h3','h4'}]
        if len(titles)!=1:raise AssertionError('independent news inventory lacks one title')
        supplied=[child['attrs']['datetime'] for child in descendants if child['tag']=='time' and 'datetime' in child['attrs']]
        if supplied:
            dates=[]
            for value in supplied:
                parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
                dates.append(parsed.astimezone(timezone.utc).isoformat() if parsed.tzinfo else parsed.date().isoformat())
        else:
            dates=[]
            # Direct text leaves, not a substring anywhere in a headline/body.
            for child in descendants:
                for value in child['children']:
                    if not isinstance(value,str):continue
                    for format_ in ('%b %d, %Y','%B %d, %Y'):
                        try:dates.append(datetime.strptime(' '.join(value.split()),format_).date().isoformat())
                        except ValueError:continue
        if len(set(dates))!=1:raise AssertionError('independent news inventory lacks one date')
        excerpts=[]
        for child in descendants:
            if child['tag']!='p':continue
            text=' '.join(_text(child).split())
            if text and text.casefold() not in {'read more','learn more'} and not re.fullmatch(r'[A-Za-z]+ \d{1,2}, \d{4}',text):
                excerpts.append(text)
        record=(titles[0],URL+'/'+href.split('/')[-1],dates[0],'\n\n'.join(excerpts))
        if href in records and records[href]!=record:raise AssertionError('independent duplicate conflict')
        records[href]=record
    if not records:raise AssertionError('independent company inventory is empty')
    return sorted(records.values(),key=lambda row:row[2],reverse=True)


def assert_inventory(payload,items):
    expected=inventory(payload)
    if len(items)!=len(expected):raise AssertionError('company news inventory count mismatch')
    for item,(title,url,published,excerpt) in zip(items,expected):
        if (item['title'],item['url'],item['published'])!=(title,url,published):
            raise AssertionError('company news title/link/date inventory mismatch')
        note=('Official index excerpt; open original for the full article.' if excerpt else
              'The official index provides this headline but no article text. Open original to read it.')
        if item['body']!=html.escape('\n\n'.join(filter(None,(excerpt,note)))):
            raise AssertionError('company news own excerpt inventory mismatch')
    return len(expected)


def probe(revalidate=False):
    source=next(row for row in dashboard.load_sources(Path(dashboard.__file__).resolve().with_name('dashboard.toml'))
                if row['id']=='xai-news')
    assert source['url']==URL and source['provider']=='xai-news'
    requests,payloads=[],[]
    with contextlib.closing(source_transport.SourceTransport()) as owner,owner.activate(), \
            contextlib.closing(dashboard.open_cache(':memory:')) as cache:
        original=owner.fetch
        def capture(url,**options):
            assert url==URL and len(requests)<2,'public diagnostic request scope exceeded'
            request={'bytes':0,'not_modified':False}
            requests.append(request)
            try:payload=original(url,**options)
            except dashboard.SourceNotModified:
                request['not_modified']=True
                raise
            request['bytes']=len(payload)
            payloads.append(payload)
            return payload
        owner.fetch=capture
        try:
            first=dashboard.refresh_source(source)
            count=assert_inventory(payloads[0],first.items)
            dashboard.commit_source_refresh(cache,source,first)
            rows=dashboard.cached_items(cache,source['id'])
            assert all({key:row[key] for key in item}==item for row,item in zip(rows,first.items))
            dashboard.set_item_flag(cache,source['id'],rows[0],'read',True)
            dashboard.set_item_flag(cache,source['id'],rows[0],'saved',True)
            before=cache.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            outcome='not requested'
            if revalidate:
                dashboard.load_source_state(cache,source)
                state={field:source.get('_'+field,'') for field in dashboard.HTTP_STATE_FIELDS}
                second=dashboard.refresh_source(source,state)
                if second.items is None:
                    if not requests[-1]['not_modified']:assert_inventory(payloads[-1],first.items)
                    def authorize(action,table,*_):
                        return dashboard.sqlite3.SQLITE_DENY if table=='items' and action in (
                            dashboard.sqlite3.SQLITE_INSERT,dashboard.sqlite3.SQLITE_UPDATE,dashboard.sqlite3.SQLITE_DELETE) else dashboard.sqlite3.SQLITE_OK
                    cache.set_authorizer(authorize)
                    try:dashboard.commit_source_refresh(cache,source,second)
                    finally:cache.set_authorizer(None)
                    assert cache.execute('SELECT * FROM items ORDER BY item_id').fetchall()==before
                    outcome='HTTP 304' if requests[-1]['not_modified'] else 'identical parsed inventory; no item writes'
                else:
                    assert_inventory(payloads[-1],second.items)
                    outcome='publisher changed; second complete inventory verified'
            return {'items':count,'independent_fields_and_cache_round_trip':'passed',
                    'published_window':[first.items[-1]['published'],first.items[0]['published']],
                    'first_payload_sha256':hashlib.sha256(payloads[0]).hexdigest(),
                    'requests':requests,'revalidation':outcome}
        finally:
            del owner.fetch
            dashboard.clear_content_caches()


def output_path(value):
    path=value.resolve()
    roots={Path(tempfile.gettempdir()).resolve(),Path('/tmp').resolve()}
    repository=Path(dashboard.__file__).resolve().parent
    if value.exists() or path.is_relative_to(repository) or not any(path.is_relative_to(root) for root in roots):
        raise ValueError('output must be a new file inside a temporary directory')
    return value


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--revalidate',action='store_true')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if not args.live:parser.error('--live is required; public metadata requests are opt-in')
    if args.output:
        try:output_path(args.output)
        except ValueError as error:parser.error(str(error))
    started=time.monotonic()
    report={'checked_at':datetime.now(timezone.utc).isoformat(),'python':sys.version.split()[0],
            'source':probe(args.revalidate),'seconds':time.monotonic()-started,
            'scope':'Finite public metadata/in-memory cache check. No private config/cache, account, paid X/API, '
                    'article or media. Supplied index coverage, not future continuity, all financial-event coverage '
                    'or native responsiveness/memory proof.'}
    encoded=json.dumps(report,indent=2)+'\n'
    if args.output:args.output.write_text(encoded)
    print(encoded,end='')


if __name__=='__main__':main()
