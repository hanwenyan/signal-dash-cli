"""Inert, bounded official Model Studio availability notes, grouped by day.

Availability in a listed deployment region is not an original worldwide model
release date. Read the supplied notes only; never scripts, media or model APIs.
"""
from collections import defaultdict
from datetime import date
import hashlib
import html
import json
import re

from release_sources import _clean, _Page


URLS = {'modelstudio-models':'https://www.alibabacloud.com/help/en/model-studio/newly-released-models'}
PARSER_VERSION = '2'
MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 2000
MAX_DAYS = 500
MAX_NOTE_CHARS = 8000
_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}')
_SCOPE = re.compile(r'(?:service )?deployment scopes?:\s*', re.IGNORECASE)
_CONTROLS = re.compile(r'[\x00-\x1f\x7f-\x9f]')


def _error():
    return ValueError('Model Studio availability notes have an unsupported or incomplete structure; keeping cached content')


def _plain(value):
    return _clean(_CONTROLS.sub(' ', value if isinstance(value, str) else _spaced(value)))


def _spaced(node):
    """Text with a space between blocks, so that paragraphs do not run together."""
    text = ''.join(child if isinstance(child, str) else _spaced(child) for child in node.children)
    return f' {text} ' if node.tag in {'p','div','li','ol','ul','pre','blockquote'} else text


def _has(node, name):
    return name in node.attrs.get('class', '').split()


def _updates(node, region=''):
    """(region, update) in page order. The heading before a list of updates names its region."""
    for child in node.children:
        if isinstance(child, str):
            continue
        if child.tag == 'h4':
            region = _plain(child)
        elif _has(child, 'rkb-update'):
            yield region, child
        else:
            yield from _updates(child, region)


def _record(region, update):
    days = [_plain(node) for node in update.nodes() if node.tag == 'h3']
    bodies = [node for node in update.nodes() if _has(node, 'rkb-update-body')]
    if not 1 <= len(region) <= 100 or len(days) != 1 or len(bodies) != 1:
        raise _error()
    try:
        if date.fromisoformat(days[0]).isoformat() != days[0]:
            raise ValueError
    except ValueError:
        raise _error() from None
    models = tuple(dict.fromkeys(_plain(node) for node in bodies[0].nodes() if node.tag == 'h4'))
    tags = [_plain(node) for node in bodies[0].nodes() if _has(node, 'rkb-update-tag')]
    scope = ', '.join(_SCOPE.sub('', tag) for tag in tags if _SCOPE.match(tag))
    kind = ', '.join(tag for tag in tags if not _SCOPE.match(tag) and tag != '—')
    description = _plain(' '.join(child if isinstance(child, str) else _spaced(child) for child in bodies[0].children
                                  if isinstance(child, str) or child.tag != 'h4' and not _has(child, 'rkb-update-tags')))
    description = description.removesuffix('Model details').rstrip()  # The label of a link.
    if (not 1 <= len(models) <= 16 or any(not _MODEL.fullmatch(model) for model in models)
            or len(scope) > 256 or len(kind) > 256 or not 1 <= len(description) <= 20000):
        raise _error()
    return days[0], (region, scope, models, kind, description)


def parse_updates(provider,payload):
    if provider not in URLS:
        raise ValueError('unknown Model Studio availability provider')
    if len(payload)>MAX_BYTES:
        raise ValueError('Model Studio availability index exceeds 2 MiB; keeping cached content')
    parser = _Page(provider)
    try:
        parser.feed(payload.decode('utf-8'))
        parser.close()
    except ValueError:
        raise _error() from None
    if parser.root is None or not parser.root_closed:
        raise _error()
    days, rows = defaultdict(set), 0
    for region, update in _updates(parser.root):
        day, record = _record(region, update)
        days[day].add(record)
        rows += 1
        if rows>MAX_ROWS or len(days)>MAX_DAYS:
            raise _error()
    if not rows:
        raise _error()
    items = []
    for day,records in sorted(days.items(),reverse=True):
        records = sorted(records)
        models = list(dict.fromkeys(model for record in records for model in record[2]))
        title = ', '.join(models[:2]) + (f' +{len(models)-2}' if len(models)>2 else '')
        parts = [f'Availability day: {day}',
                 'Official Alibaba Cloud Model Studio availability notes. Dates refer to the listed deployment '
                 'regions, not necessarily a model\'s first worldwide release. Partner models may also appear.']
        for region,scope,names,kind,description in records:
            parts.append(f'{region} · {scope or "service scope not supplied"}\n{", ".join(names)}\n'
                         f'Type: {kind or "not supplied"}\n{description}')
        full = '\n\n'.join(parts)
        digest = hashlib.sha256(json.dumps([day,records],ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
        note = 'Open original for the publisher\'s shared availability page. No linked pages, media or model APIs were requested.'
        if len(full)>MAX_NOTE_CHARS:
            full = full[:MAX_NOTE_CHARS].rsplit(' ',1)[0]+'…'
            note = 'Excerpt shortened; open original for the complete shared availability page. No model API was called.'
        items.append({'id':'modelstudio:'+day,'title':title[:180],'published':day,'url':URLS[provider],
                      'body':html.escape(full+'\n\n'+note),'_kind':'release-note',
                      '_date_basis':'publisher availability day','_note_digest':digest,
                      '_availability_rows':str(len(records))})
    return items
