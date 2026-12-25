"""Optional HN discussion claims, never article authorship or queue policy.

Only the configured HTTPS HNRSS frontpage and its existing typed recovery
response qualify. No network, HTML execution, link following or media work.
"""
import json
import re


FIELD = '_hn_discussion'
_ITEM = re.compile(r'https://news\.ycombinator\.com/item\?id=([0-9]{1,20})\Z')
_FRONTPAGE = re.compile(r'https://hnrss\.org/frontpage(?:\?[^\x00-\x20\x7f-\x9f#]*)?\Z')
_CONTROLS = re.compile(r'[\x00-\x1f\x7f-\x9f]')
_FOOTER = re.compile(
    r'<p>Comments URL: <a href="(?P<url>https://news\.ycombinator\.com/item\?id=[0-9]{1,20})">'
    r'(?P=url)</a></p>\s*<p>Points: (?P<points>[0-9]{1,9})</p>\s*'
    r'<p># Comments: (?P<comments>[0-9]{1,9})</p>\s*\Z')
_TAIL_CHARS = 512
_MAX_COUNT = 999999999
_CREATOR = '{http://purl.org/dc/elements/1.1/}creator'


def frontpage(url):
    return isinstance(url, str) and len(url) <= 8192 and _FRONTPAGE.fullmatch(url) is not None


def fields(identity, submitter='', *, points=None, comments=None):
    if (not isinstance(identity, str) or not 1 <= len(identity) <= 20
            or not identity.isascii() or not identity.isdecimal()):
        return {}
    record = {'platform': 'hacker-news', 'item_id': identity,
              'url': 'https://news.ycombinator.com/item?id=' + identity}
    if (isinstance(submitter, str) and len(submitter) <= 256
            and not _CONTROLS.search(submitter) and submitter.strip()):
        record['submitter'] = submitter.strip()
    for name, value in (('points', points), ('comments', comments)):
        if type(value) is int and 0 <= value <= _MAX_COUNT:
            record[name] = value
    return {FIELD: json.dumps(record, ensure_ascii=False, separators=(',', ':'))}


def _scalar(entry, name, limit):
    found = None
    for node in entry.iterfind(name):
        if found is not None or len(node) or not node.text or len(node.text) > limit:
            return ''
        found = node.text.strip()
    return found or ''


def rss_fields(entry, body):
    discussion = _scalar(entry, 'comments', 128)
    match = _ITEM.fullmatch(discussion)
    if match is None or _scalar(entry, 'guid', 128) != discussion:
        return {}
    # The upstream generator appends this exact footer after any self-post
    # text. Do not search an article for arbitrary "Points:" sentences or
    # parse a whole long body a second time. Unknown layouts keep only the
    # matching entry-local link; absent counts are not zero.
    footer = _FOOTER.search(body[-_TAIL_CHARS:])
    counts = ({name: int(footer[name]) for name in ('points', 'comments')}
              if footer is not None and footer['url'] == discussion else {})
    return fields(match[1], _scalar(entry, _CREATOR, 256), **counts)
