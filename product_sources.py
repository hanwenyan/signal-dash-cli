"""Complete, text-only product changelogs from fixed official feed endpoints.

Section links are independent, revision-aware updates, not ordinary article
fragments. No linked documentation, scripts, media or release binaries are read.
"""
import hashlib
import html
import json
import re
from urllib.parse import urlsplit

import date_rules
from item_content import html_to_text
import rss_sources
import claude_products


URLS={'codex-updates':'https://learn.chatgpt.com/codex/changelog/rss.xml',
      'claude-product':claude_products.URL}
RSS_PROVIDERS=frozenset({'codex-updates'})
PARSER_VERSION='1'
MAX_PAGE_BYTES=8*1024*1024
MAX_NOTES=500
_ANCHOR=re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,255}')
_MARKUP=re.compile(r'\s*<(?:h[1-6]|p|ul|ol|div|pre|table|blockquote)[\s>]')
_CONTROLS=re.compile(r'[\x00-\x20\x7f-\x9f]')


def _anchor(url):
    try:
        parts=urlsplit(url)
        if (parts.scheme!='https' or parts.hostname not in {'developers.openai.com','learn.chatgpt.com'}
                or parts.username is not None or parts.password is not None or parts.port is not None
                or parts.path.rstrip('/') not in {'/codex/changelog','/docs/changelog'}
                or not _ANCHOR.fullmatch(parts.fragment) or _CONTROLS.search(url)):
            raise ValueError
    except ValueError:
        raise ValueError('Product update lacks a safe official section link; keeping cached content') from None
    return parts.fragment


def _newest(payload):
    """The complete entries at the start of a feed that outgrew the limit."""
    end=payload[:MAX_PAGE_BYTES].rfind(b'</item>')
    if end<0:
        raise ValueError('Product changelog has no complete update within its size limit; keeping cached content')
    return payload[:end]+b'</item></channel></rss>'


def parse_updates(provider, payload, *, check=None):
    if provider not in URLS:
        raise ValueError('Unknown product changelog provider; keeping cached content')
    if provider == 'claude-product':
        return claude_products.parse_updates(payload, check=check)
    if cut:=len(payload)>=MAX_PAGE_BYTES:  # A longer response arrives cut to exactly the limit.
        payload=_newest(payload)
    records=rss_sources.parse_feed(payload,check=check)
    if not records or len(records)>MAX_NOTES:
        raise ValueError('Product changelog lacks a supported complete update collection; keeping cached content')
    # Only old entries may be lost; an oldest-first feed would lose the news.
    if cut and (date_rules.seconds(records[0]['published']) or 0)<(date_rules.seconds(records[-1]['published']) or 0):
        raise ValueError('Oversized product changelog is not newest first; keeping cached content')
    result,seen=[],set()
    for record in records:
        if check is not None:check()
        title,body,published=record['title'],record['body'],record['published']
        if (not title.strip() or title=='Untitled' or not body.strip()
                or body.strip() in {title.strip(), '# '+title.strip()}
                or date_rules.seconds(published) is None):
            raise ValueError('Product update lacks a title, text or valid date; keeping cached content')
        anchor=_anchor(record['url'])
        if anchor in seen:
            raise ValueError('Product changelog has duplicate section identities; keeping cached content')
        seen.add(anchor)
        # The feed supplies Markdown, except for CLI releases, which are GitHub's
        # HTML at several times the size of their text. Keep text in both cases,
        # escaped once so literal examples survive reading.
        if _MARKUP.match(body):
            body=html_to_text(body)
            if not body.strip():
                raise ValueError('Product update has no readable text; keeping cached content')
        digest=hashlib.sha256(json.dumps([title,body],ensure_ascii=False).encode()).hexdigest()
        result.append({'id':provider+':'+anchor,'title':title,'url':record['url'],
                       'published':published,'body':html.escape(body),'_kind':'release-note',
                       '_release_scope':'product','_note_digest':digest,'_date_basis':'publisher RSS date'})
    return result
