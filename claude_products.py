"""Text-only Claude product notes, using supplied dates rather than fetch time.

This is a dated help article, not a stable RSS contract. A changed/partial
structure fails the whole snapshot so the last good cache stays readable.
"""
from datetime import datetime
import hashlib
import html
import json
import re
from urllib.parse import urljoin, urlsplit

from release_sources import _Node, _Page

URL = 'https://support.claude.com/en/articles/12138966-release-notes'
PARSER_VERSION = '1'
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_NOTES = 500
_MONTHS = {name: index for index, name in enumerate(
    'January February March April May June July August September October November December'.split(), 1)}
_MONTH = re.compile(r'([A-Za-z]+) (\d{4})')
_DAY = re.compile(r'([A-Za-z]+) (\d{1,2}), (\d{4})')
_ANCHOR = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,255}')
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


def parse_updates(payload, *, check=None):
    if len(payload) > MAX_PAGE_BYTES:
        raise ValueError('Claude product notes exceed 2 MiB; keeping cached content')
    parser = _Page('claude-product')
    try:
        text = payload.decode('utf-8')
        for offset in range(0, len(text), 16 * 1024):
            if check is not None:
                check()
            parser.feed(text[offset:offset + 16 * 1024])
        parser.close()
    except ValueError:
        raise ValueError('Claude product HTML is invalid or exceeds its format limits; keeping cached content') from None
    root = parser.root
    if root is None or not parser.root_closed or sum(node.tag == 'article' for node in root.nodes()) != 1:
        raise ValueError('Claude product notes lack one complete article body; keeping cached content')
    result, seen_days, seen_anchors = [], set(), set()
    month = heading = None
    published = ''
    blocks = []
    recognized_headings = 0

    def finish():
        if heading is None:
            return
        readable = [text for node in blocks if (text := _clean(_text(node)))]
        if not readable:
            raise ValueError('Claude product update lacks readable text; keeping cached content')
        title = readable[0][:180]
        body = '\n'.join(_render(node) for node in blocks).strip()
        digest = hashlib.sha256(json.dumps([title, body], ensure_ascii=False).encode()).hexdigest()
        result.append({'id': 'claude-product:' + published, 'title': title, 'published': published,
                       'url': URL + '#' + heading.attrs['id'], 'body': body,
                       '_kind': 'release-note', '_release_scope': 'product',
                       '_date_basis': 'publisher calendar day', '_note_digest': digest})
        if len(result) > MAX_NOTES:
            raise ValueError('Claude product notes exceed 500 updates; keeping cached content')

    for number, node in enumerate(_blocks(root)):
        if check is not None and number % 16 == 0:
            check()
        tag = node.tag if isinstance(node, _Node) else ''
        if tag in {'h2', 'h3'}:
            recognized_headings += 1
            finish()
            heading, blocks = None, []
            label = _clean(_text(node))
            if tag == 'h2':
                match = _MONTH.fullmatch(label)
                if match is None or match[1] not in _MONTHS:
                    raise ValueError('Claude product month is not recognized; keeping cached content')
                month = int(match[2]), _MONTHS[match[1]]
                continue
            match = _DAY.fullmatch(label)
            anchor = node.attrs.get('id', '')
            if match is None or match[1] not in _MONTHS or not _ANCHOR.fullmatch(anchor):
                raise ValueError('Claude product update lacks a dated section link; keeping cached content')
            year, month_number, day = int(match[3]), _MONTHS[match[1]], int(match[2])
            if month != (year, month_number):
                raise ValueError('Claude product day disagrees with its month; keeping cached content')
            try:
                published = datetime(year, month_number, day).date().isoformat()
            except ValueError:
                raise ValueError('Claude product day is invalid; keeping cached content') from None
            if published in seen_days or anchor in seen_anchors:
                raise ValueError('Claude product notes repeat a day or section link; keeping cached content')
            seen_days.add(published)
            seen_anchors.add(anchor)
            heading = node
        elif heading is not None:
            blocks.append(node)
        elif _clean(_text(node)):
            raise ValueError('Claude product notes have undated text; keeping cached content')
    finish()
    if not result or recognized_headings != sum(node.tag in {'h2', 'h3'} for node in root.nodes()):
        raise ValueError('Claude product notes have unrecognized sections; keeping cached content')
    if check is not None:
        check()
    return result
