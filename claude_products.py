"""The public Claude changelog: short posts, using supplied dates rather than fetch time.

The page has a summary for each of the newest posts but no stable contract. If
it changes shape, the official feed still supplies the headlines.
"""
from datetime import datetime, timezone
import hashlib
import html
import re
from urllib.parse import urljoin, urlsplit

import date_rules
from release_sources import _date, _Node, _Page
import rss_sources

URL = 'https://claude.com/changelog'
FEED_URL = URL + '/rss.xml'
PARSER_VERSION = '2'
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_NOTES = 500
_MONTHS = {name: index for index, name in enumerate(
    'January February March April May June July August September October November December'.split(), 1)}
_MONTH = re.compile(r'([A-Za-z]+) (\d{4})')
_DAY = re.compile(r'([A-Za-z]+) (\d{1,2}), (\d{4})')
_DAY = re.compile(r'([A-Z][a-z]{2}) (\d{1,2}), (\d{4})')
_SLUG = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,199}')
_BLOCKS = {'p', 'pre', 'ul', 'ol', 'table', 'blockquote', 'h4', 'h5', 'h6'}
_FORMATTING = _BLOCKS | {'li', 'b', 'strong', 'i', 'em', 'code', 'tr', 'td', 'th'}
_OMIT = {'script', 'style', 'noscript', 'template', 'nav', 'aside', 'footer',
         'button', 'form', 'iframe', 'video', 'audio', 'svg'}


def _clean(value):
    return ' '.join(value.split())


def _text(node):
    if isinstance(node, str):
        return node
    return '' if node.tag in _OMIT else ''.join(_text(child) for child in node.children)


def _link(value):
    if not isinstance(value, str) or len(value) > 4096 or any(ord(char) <= 32 or 127 <= ord(char) <= 159 for char in value):
        return ''
    url = urljoin(URL, value)
    try:
        parts = urlsplit(url)
        if parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username is not None or parts.password is not None:
            return ''
        parts.port  # Reject a malformed port without following the link.
    except ValueError:
        return ''
    return url


def _render(node):
    if isinstance(node, str):
        return html.escape(node)
    if node.tag in _OMIT:
        return ''
    content = ''.join(_render(child) for child in node.children)
    if node.tag == 'a' and (url := _link(node.attrs.get('href'))):
        return '<a href="' + html.escape(url, quote=True) + '">' + content + '</a>'
    if node.tag in _FORMATTING:
        return '<' + node.tag + '>' + content + '</' + node.tag + '>'
    return content


def _blocks(node):
    """Unwrap layout, not paragraphs/lists/examples containing their own text."""
    if isinstance(node, str):
        if node.strip():
            yield node
    elif node.tag not in _OMIT:
        if node.tag in _BLOCKS | {'h2', 'h3'}:
            yield node
        else:
            for child in node.children:
                yield from _blocks(child)


def _item(url, title, published, body, basis):
    slug = url.removeprefix(URL + '/')
    if url == slug or not _SLUG.fullmatch(slug):
        raise ValueError('Claude changelog post lacks its official link; keeping cached content')
    if not title or len(title) > 2000:
        raise ValueError('Claude changelog post lacks a readable title; keeping cached content')
    # The title alone decides whether a post is new to the reader. Otherwise a
    # switch between the page and its feed would mark every post unread again.
    return {'id': 'claude-product:' + slug, 'title': title[:180], 'published': published, 'url': url,
            'body': body or '<p>The changelog gives only this headline here. Open original to read the post.</p>',
            '_kind': 'release-note', '_release_scope': 'product', '_date_basis': basis,
            '_note_digest': hashlib.sha256(title.encode()).hexdigest()}


def _collection(items):
    if not items or len(items) > MAX_NOTES or len({item['id'] for item in items}) != len(items):
        raise ValueError('Claude changelog lacks a supported collection of separate posts; keeping cached content')
    return items


def _post(post):
    links = [_link(node.attrs.get('href')) for heading in post.nodes() if heading.tag == 'h2'
             for node in heading.nodes() if node.tag == 'a']
    titles = [_clean(_text(node)) for node in post.nodes() if node.tag == 'h2']
    days = {match[0]: match for node in post.nodes() if node.tag == 'span' and (match := _DAY.fullmatch(_clean(_text(node))))}
    if len(links) != 1 or len(titles) != 1 or len(days) != 1:
        raise ValueError('Claude changelog post lacks one title, link and day; keeping cached content')
    try:
        published = _date(*days.values())
    except ValueError:
        raise ValueError('Claude changelog post has an invalid day; keeping cached content') from None
    summary = [node for node in _blocks(post) if isinstance(node, _Node) and node.tag in _BLOCKS and _clean(_text(node))]
    return _item(links[0], titles[0], published, '\n'.join(map(_render, summary)), 'publisher calendar day')


def parse_updates(payload, *, check=None):
    """The newest posts with their summaries, from the changelog page."""
    if len(payload) > MAX_PAGE_BYTES:
        raise ValueError('Claude changelog exceeds 2 MiB; keeping cached content')
    parser = _Page('claude-product')
    try:
        text = payload.decode('utf-8')
        for offset in range(0, len(text), 16 * 1024):
            if check is not None:
                check()
            parser.feed(text[offset:offset + 16 * 1024])
        parser.close()
    except ValueError:
        raise ValueError('Claude changelog HTML is invalid or exceeds its format limits; keeping cached content') from None
    if parser.root is None or not parser.root_closed:
        raise ValueError('Claude changelog lacks one complete page body; keeping cached content')
    items = []
    for node in parser.root.nodes():
        if node.tag == 'article' and 'data-post' in node.attrs:
            if check is not None:
                check()
            items.append(_post(node))
    return _collection(items)


def parse_headlines(payload, *, check=None):
    """The same posts from the official feed, which has no summaries."""
    items = []
    for record in rss_sources.parse_feed(payload, check=check):
        stamp = date_rules.seconds(record['published'])
        if stamp is None:
            raise ValueError('Claude changelog feed has a post without a valid date; keeping cached content')
        day = datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()
        items.append(_item(record['url'], _clean(record['title']), day, '', 'publisher RSS date'))
    return _collection(items)
