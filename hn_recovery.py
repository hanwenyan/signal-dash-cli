"""Bounded recovery of canonical HNRSS frontpage windows via its public backend.

Pure URL/response handling. No accounts, I/O, cache or article/media requests.
Unknown feed options do not qualify: a fallback must not change feed scope.
"""
from dataclasses import dataclass
from datetime import datetime,timezone
from email.utils import format_datetime
import html
import json
import urllib.error
from urllib.parse import parse_qsl,urlencode,urlsplit
import feed_versions
import hn_metadata

VERSION='3'
MAX_BYTES=8*1024*1024
WEEK=7*86400
ENDPOINT='https://hn.algolia.com/api/v1/search_by_date'


@dataclass(frozen=True)
class Frontpage:
    points: int | None = None
    comments: int | None = None
    count: int = 20
    link: str = 'url'


def options(url):
    if not isinstance(url,str) or len(url)>8192 or any(ord(char)<33 for char in url):
        return None
    try:
        parsed=urlsplit(url)
        if (parsed.scheme!='https' or parsed.netloc!='hnrss.org' or parsed.path!='/frontpage'
                or parsed.fragment or '#' in url):
            return None
        pairs=parse_qsl(parsed.query,keep_blank_values=True,strict_parsing=True,max_num_fields=4)
    except ValueError:
        return None
    values=dict(pairs)
    if len(values)!=len(pairs) or set(values)-{'points','comments','count','link'}:
        return None
    numbers={}
    for key in ('points','comments','count'):
        if key not in values:
            continue
        value=values[key]
        if not value.isascii() or not value.isdecimal() or len(value)>9:
            return None
        numbers[key]=int(value)
    if not 1<=numbers.get('count',20)<=100 or values.get('link','url') not in {'url','comments'}:
        return None
    return Frontpage(**numbers,link=values.get('link','url'))


def recoverable(error):
    if isinstance(error,urllib.error.HTTPError):
        return error.code in {500,502,503,504}
    if isinstance(error,urllib.error.URLError):
        return isinstance(error.reason,TimeoutError)
    return isinstance(error,TimeoutError)


def api_url(spec,now):
    filters=[]
    if spec.points is not None:
        filters.append(f'points>={spec.points}')
    if spec.comments is not None:
        filters.append(f'num_comments>={spec.comments}')
    filters.append(f'created_at_i>={int(now)-WEEK}')
    return ENDPOINT+'?'+urlencode({'tags':'front_page','numericFilters':','.join(filters),'hitsPerPage':spec.count})


def _article_url(value):
    if value is None or value=='':
        return ''
    if not isinstance(value,str) or len(value)>8192 or any(ord(char)<33 for char in value):
        raise ValueError('invalid HN article URL; keeping cached content')
    try:
        parsed=urlsplit(value)
        valid=(parsed.scheme in {'http','https'} and parsed.hostname and parsed.username is None and parsed.password is None)
        parsed.port
    except ValueError:
        valid=False
    if not valid:
        raise ValueError('invalid HN article URL; keeping cached content')
    return value


def parse(payload,spec,now,base_url=''):
    if len(payload)>MAX_BYTES:
        raise ValueError('HN recovery exceeds 8 MiB; keeping cached content')
    data=json.loads(payload)
    if not isinstance(data,dict) or not isinstance(data.get('hits'),list):
        raise ValueError('invalid HN recovery response; keeping cached content')
    hits=data['hits']
    total=data.get('nbHits')
    if (type(data.get('page')) is not int or data['page']!=0
            or type(data.get('hitsPerPage')) is not int or data['hitsPerPage']!=spec.count
            or type(total) is not int or total<0 or len(hits)!=min(spec.count,total)):
        raise ValueError('incomplete HN recovery window; keeping cached content')
    cutoff=int(now)-WEEK
    seen=set()
    previous=None
    items=[]
    for hit in hits:
        if not isinstance(hit,dict):
            raise ValueError('invalid HN recovery story; keeping cached content')
        identity=hit.get('objectID')
        tags=hit.get('_tags')
        title=hit.get('title')
        author=hit.get('author')
        text=hit.get('story_text')
        author='' if author is None else author
        text='' if text is None else text
        points,comments=hit.get('points',0),hit.get('num_comments',0)
        points=0 if points is None else points
        comments=0 if comments is None else comments
        created=hit.get('created_at_i')
        if (not isinstance(identity,str) or not identity.isascii() or not identity.isdecimal()
                or not 1<=len(identity)<=20 or identity in seen
                or not isinstance(tags,list) or not all(isinstance(tag,str) for tag in tags) or 'front_page' not in tags
                or not isinstance(title,str) or not title.strip()
                or not isinstance(author,str) or not isinstance(text,str)
                or type(points) is not int or points<0 or type(comments) is not int or comments<0
                or type(created) is not int or created<cutoff
                or (previous is not None and created>previous)
                or (spec.points is not None and points<spec.points)
                or (spec.comments is not None and comments<spec.comments)):
            raise ValueError('HN recovery does not match configured scope; keeping cached content')
        try:
            published=datetime.fromisoformat(hit['created_at'].replace('Z','+00:00'))
            if published.utcoffset() is None or int(published.timestamp())!=created:
                raise ValueError('inconsistent publication date')
        except (KeyError,TypeError,ValueError,OverflowError,OSError,AttributeError):
            raise ValueError('invalid HN publication date; keeping cached content') from None
        article=_article_url(hit.get('url'))
        discussion='https://news.ycombinator.com/item?id='+identity
        def link(url,label):
            return '<a href="'+html.escape(url,quote=True)+'">'+html.escape(label)+'</a>'
        body=[]
        if text:
            body.append(html.unescape(text))
        if article:
            body.append('<p>Article: '+link(article,article)+'</p>')
        body.extend(('<p>Discussion: '+link(discussion,discussion)+'</p>',
                     f'<p>Points: {points} · Comments: {comments}</p>'))
        item={'title':html.unescape(title).strip(),'url':discussion if spec.link=='comments' else article or discussion,
              'body':'\n'.join(body),'published':format_datetime(published.astimezone(timezone.utc)),'_kind':'feed'}
        if author.strip():
            item['author']=author.strip()
        item.update(hn_metadata.fields(identity, author, points=hit.get('points'), comments=hit.get('num_comments')))
        # HNRSS uses the discussion address as each entry's ID. Supply the same
        # one, or a story seen through both paths is stored and listed twice.
        item.update(feed_versions.publisher_keys(base_url, item['url'], discussion))
        items.append(item)
        seen.add(identity)
        previous=created
    return items
