"""Bounded official company-news cards; no scripts, articles, accounts or media.

This is a publisher HTML format, not a public API. Validate every recognized
card before returning a snapshot, so schema failures preserve cached content.
"""
from dataclasses import dataclass, field
from datetime import datetime
import html
from html.parser import HTMLParser
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from lab_sources import publication_date
import release_sources

URLS = {'xai-news': 'https://x.ai/news'}
PARSER_VERSION = 'company-cards/2'
MAX_BYTES = 2 * 1024 * 1024
MAX_ITEMS = 500
_VOID = frozenset({'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'})
_DATE = re.compile(r'(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|'
                   r'Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?) \d{1,2}, \d{4}')


def _invalid(message):
    return ValueError(message + '; keeping cached content')


def article_url(value):
    try:
        raw = urlsplit(value)
        if any(part in {'.','..'} for part in raw.path.split('/')):
            return ''
        parsed = urlsplit(urljoin(URLS['xai-news'], value))
        if (parsed.scheme!='https' or parsed.hostname!='x.ai' or parsed.username is not None
                or parsed.password is not None or parsed.port is not None
                or any(ord(char)<=32 or 127<=ord(char)<=159 for char in value)
                or not re.fullmatch(r'/news/[A-Za-z0-9][A-Za-z0-9._-]{0,199}/?', parsed.path)):
            return ''
    except (ValueError, TypeError):
        return ''
    return urlunsplit(('https','x.ai',parsed.path.rstrip('/'),'',''))


def _plain(value):
    return ' '.join(''.join(char for char in value if char.isspace()
                            or ord(char)>=32 and not 127<=ord(char)<=159).split())


def _calendar(value):
    text = _plain(value)
    if not _DATE.fullmatch(text):
        return ''
    for format_ in ('%b %d, %Y','%B %d, %Y'):
        try:
            return datetime.strptime(text.replace('Sept ', 'Sep '),format_).date().isoformat()
        except ValueError:
            pass
    raise _invalid('company news card has an invalid calendar day')


@dataclass
class _Frame:
    tag: str
    parts: list[str] = field(default_factory=list)
    size: int = 0

    def add(self, text):
        self.size += len(text)
        if self.size > 8000:
            raise _invalid('company news card exceeds its text limit')
        self.parts.append(text)


class _Cards(HTMLParser):
    def __init__(self, check):
        super().__init__(convert_charrefs=True)
        self.frames = []
        self.items = {}
        self.links = set()
        self.url = ''
        self.hidden = ''
        self.chrome = 0
        self.check, self.events = check, 0

    def _checkpoint(self):
        self.events += 1
        if self.check and self.events%64==0:
            self.check()

    def handle_starttag(self, tag, attrs):
        self._checkpoint()
        if self.hidden:
            return
        if tag in {'script','style'}:
            self.hidden = tag
            return
        if self.chrome:
            self.chrome += tag not in _VOID
            if self.chrome > 128:
                raise _invalid('company index navigation exceeds its nesting limit')
            return
        if not self.url and tag in {'header','footer','nav'}:
            self.chrome = 1
            return
        values = dict(attrs)
        if tag=='a':
            if self.url:
                raise _invalid('company news card has a nested link')
            url = article_url(values.get('href',''))
            if not url:
                if 'group/card' in values.get('class','').split():
                    raise _invalid('company news card has an unsupported article address')
                return
            self.links.add(url)
            if len(self.links)>MAX_ITEMS:
                raise _invalid('company news index exceeds its link limit')
            if 'group/card' not in values.get('class','').split():
                return
            self.url = url
            self.headings, self.summaries, self.dates, self.labels = [], [], [], set()
        if not self.url:
            return
        if tag=='time' and 'datetime' in values:
            raw = values['datetime'] or ''
            date = publication_date(raw)
            if not date:
                raise _invalid('company news card has an invalid time attribute')
            self.dates.append((date,raw[:10]))
        if tag in _VOID:
            if tag=='br' and self.frames:
                self.frames[-1].add('\n')
            return
        if len(self.frames)>=128:
            raise _invalid('company news card exceeds its nesting limit')
        self.frames.append(_Frame(tag))

    def handle_data(self, text):
        self._checkpoint()
        if self.url and self.frames and not self.hidden and not self.chrome:
            self.frames[-1].add(text)
            if date := _calendar(text):
                self.labels.add(date)

    def handle_endtag(self, tag):
        self._checkpoint()
        if self.hidden:
            if tag==self.hidden:
                self.hidden = ''
            return
        if self.chrome:
            self.chrome -= tag not in _VOID
            return
        if not self.url or tag in _VOID:
            return
        if not self.frames or self.frames[-1].tag!=tag:
            raise _invalid('company news card has incomplete or changed markup')
        frame = self.frames.pop()
        text = ''.join(frame.parts)
        plain = _plain(text)
        if date := _calendar(plain):
            self.labels.add(date)
        if tag in {'h1','h2','h3','h4'}:
            self.headings.append(plain)
        if tag=='p' and plain and not _calendar(plain) and plain.casefold() not in {'read more','learn more'}:
            self.summaries.append(plain)
        if self.frames:
            self.frames[-1].add(text)
        else:
            self._finish_card()

    def _finish_card(self):
        titles = set(self.headings)
        if len(titles)!=1 or not 1<=len(next(iter(titles)))<=2000:
            raise _invalid('company news card lacks one readable title')
        if self.dates:
            dates = {date for date,_ in self.dates}
            if len(dates)!=1 or not self.labels.issubset({day for _,day in self.dates}):
                raise _invalid('company news card has conflicting dates')
            published = next(iter(dates))
        else:
            if len(self.labels)!=1:
                raise _invalid('company news card lacks one publication day')
            published = next(iter(self.labels))
        summary = '\n\n'.join(self.summaries)
        if len(summary)>4000:
            raise _invalid('company news excerpt exceeds its text limit')
        row = _row(next(iter(titles)),self.url,published,summary)
        previous = self.items.get(self.url)
        if previous is not None and previous!=row:
            raise _invalid('company news cards disagree about an article')
        self.items[self.url] = row
        if len(self.items)>MAX_ITEMS:
            raise _invalid('company news index exceeds its record limit')
        self.url = ''

    def handle_comment(self, _):
        self._checkpoint()

    def handle_decl(self, _):
        self._checkpoint()

    def unknown_decl(self, _):
        self._checkpoint()

    def handle_pi(self, _):
        self._checkpoint()

    def close(self):
        super().close()
        if self.url or self.frames or self.hidden or self.chrome:
            raise _invalid('company news index has incomplete markup')
        if not self.items or self.links!=self.items.keys():
            raise _invalid('company news index has unrecognized or missing cards')


def _list_cards(root, check):
    """Read the late-2026 layout: one article or list item per dated post.

    The page also repeats some posts in a release timeline that shows only a
    short model name. Those entries have no title of their own, so they count
    as navigation, but every linked post still needs one complete card.
    """
    items, links = {}, set()
    for index, node in enumerate(root.nodes()):
        if check and index%64==0:
            check()
        if node.tag=='a' and (url := article_url(node.attrs.get('href',''))):
            links.add(url)
        if node.tag not in {'article','li'}:
            continue
        parts = list(node.nodes())
        anchors = [part for part in parts if part.tag=='a' and article_url(part.attrs.get('href',''))]
        days = {publication_date(part.attrs.get('datetime','')) for part in parts if part.tag=='time'}
        if len(anchors)!=1 or not days:
            continue
        titles = [_plain(part.text()) for part in parts if part.tag in {'h2','h3'}]
        if not titles:  # Archive rows put the title in the link, beside the date.
            titles = [_plain(child.text()) for child in anchors[0].children if not isinstance(child,str)
                      and not any(part.tag=='time' for part in child.nodes())]
        titles = [title for title in titles if title]
        if not titles:
            continue
        if len(titles)!=1 or len(titles[0])>2000 or len(days)!=1 or not min(days):
            raise _invalid('company news card lacks one readable title and date')
        url = article_url(anchors[0].attrs['href'])
        row = _row(titles[0],url,min(days),'')
        if items.setdefault(url,row)!=row:
            raise _invalid('company news cards disagree about an article')
    if not items or links!=items.keys() or len(items)>MAX_ITEMS:
        raise _invalid('company news index has unrecognized or missing cards')
    return items


def _row(title, url, published, summary):
    note = ('Official index excerpt; open original for the full article.' if summary else
            'The official index provides this headline but no article text. Open original to read it.')
    return {'title':title, 'url':url, 'published':published,
            'body':html.escape('\n\n'.join(filter(None,(summary,note)))),
            '_kind':'feed','_announcement_id':'xai-news:'+url.rsplit('/',1)[1]}


def parse_news(provider, payload, *, check=None):
    if provider not in URLS:
        raise ValueError('unknown company news provider')
    if len(payload)>MAX_BYTES:
        raise _invalid('company news index exceeds 2 MiB')
    try:
        text = payload.decode('utf-8')
    except UnicodeDecodeError:
        raise _invalid('company news index is not valid UTF-8') from None
    if check: check()
    if 'group/card' not in text and '<article' in text:
        page = release_sources._Page(provider)
        try:
            page.feed(text)
            page.close()
        except ValueError as error:
            raise _invalid(str(error)) from None
        if page.root is None or not page.root_closed:
            raise _invalid('company news index has incomplete markup')
        items = _list_cards(page.root,check)
        return sorted(items.values(),key=lambda row:row['published'],reverse=True)
    parser = _Cards(check)
    # Feed once: chunking a large image attribute/comment repeatedly reparses
    # HTMLParser's partial token. Event checkpoints cancel long tag streams.
    parser.feed(text)
    if check: check()
    parser.close()
    return sorted(parser.items.values(),key=lambda row:row['published'],reverse=True)
