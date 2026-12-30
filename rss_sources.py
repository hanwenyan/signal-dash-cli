"""Complete, bounded RSS/Atom snapshots; no network, cache or media access.

Publisher order and original text are retained. Resource limits reject the
whole snapshot rather than silently certifying a truncated successful fetch.
"""

from __future__ import annotations

import hashlib
import html
from html.parser import HTMLParser
from io import StringIO
import json
import pyexpat
import re
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
import feed_urls
import feed_versions
import hn_metadata

PARSER_VERSION = "11"
MAX_FEED_BYTES = 8 * 1024 * 1024
MAX_FEED_ITEMS = 5000
MAX_ENTITY_CHARS = 16
XML_CHUNK_BYTES = 16384
_SERIALIZE_CHECK_NODES = 256
_PUBLISHER_CATEGORY_NODES = 64
_PUBLISHER_CATEGORIES = 32
_PUBLISHER_LABEL_CHARS = 256
_PUBLISHER_CATEGORY_BYTES = 4096
_PUBLISHER_DATE_CHARS = 128
ATOM = "{http://www.w3.org/2005/Atom}"
XHTML = "{http://www.w3.org/1999/xhtml}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
CREATOR = "{http://purl.org/dc/elements/1.1/}creator"
MEDIA = "{http://search.yahoo.com/mrss/}"


def _text(node: ET.Element, name: str) -> str:
    child = node.find(name)
    return "" if child is None or child.text is None else child.text.strip()


class _CheckedText(StringIO):
    """The standard XML writer with periodic worker cancellation/yield points."""
    def __init__(self, check):
        super().__init__()
        self.check, self.writes = check, 0

    def write(self, value):
        self.writes += 1
        if self.writes % 64 == 0:
            self.check()
        return super().write(value)


def _serialize(node, check):
    if check is None:
        return ET.tostring(node, encoding="unicode")
    check()
    with _CheckedText(check) as stream:
        ET.ElementTree(node).write(stream, encoding="unicode")
        check()
        return stream.getvalue()


def _atom_body(entry: ET.Element, name: str, check=None) -> str:
    """Read inline XHTML from this owned tree, never fetch external content.

    Atom's required div is a wrapper, not article content. Normalize only the
    XHTML namespace so existing HTML text/table/media extraction can read it;
    do not register process-global prefixes or flatten away links and images.
    """
    node = entry.find(ATOM + name)
    if node is None or node.get("type") != "xhtml":
        return _text(entry, ATOM + name)
    children = list(node)
    if (len(children) != 1 or children[0].tag != XHTML + "div"
            or (node.text or "").strip() or (children[0].tail or "").strip()):
        raise ValueError("Atom XHTML must contain one XHTML div; keeping cached content")
    wrapper = children[0]
    foreign = False
    for index, child in enumerate(wrapper.iter()):
        if check is not None and index % 64 == 0:
            check()
        if child.tag.startswith(XHTML):
            child.tag = child.tag.removeprefix(XHTML)
        else:
            foreign = True
            if not child.tag.startswith("{"):
                # An explicit xmlns="" is foreign markup, not an HTML image/link.
                child.tag = "atom-foreign-" + child.tag
        if child.attrib and any(key.startswith("{") for key in child.attrib):
            foreign = True
    # Small entries already reach chunk/entry checkpoints frequently. Only
    # large trees need a Python callback on each serializer write; doing that
    # for every small post adds CPU without improving its cancellation bound.
    serialization_check = check if index >= _SERIALIZE_CHECK_NODES else None
    try:
        if len(wrapper) and not foreign:
            # One serialization avoids per-paragraph/table writer allocation.
            # With no namespace bindings to preserve, discard only the known
            # wrapper shell. XML serialization escapes '>' inside attributes.
            wrapper.tail = None
            markup = _serialize(wrapper, serialization_check)
            return markup[markup.index(">") + 1:-len("</div>")].strip()
        return (html.escape(wrapper.text or "", quote=False)
                + "".join(_serialize(child, serialization_check) for child in wrapper)).strip()
    except RecursionError:
        raise ValueError("Atom XHTML exceeds serializer nesting limits; keeping cached content") from None


class _TitleText(HTMLParser):
    """Plain headline text only; attributes never become media requests."""
    BLOCKS = {"article", "blockquote", "br", "div", "h1", "h2", "h3", "li", "p", "section", "table", "td", "th", "tr"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        elif not self.hidden and tag in self.BLOCKS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)
        elif not self.hidden and tag in self.BLOCKS:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _atom_title(entry: ET.Element, check=None) -> str:
    node = entry.find(ATOM + "title")
    if node is None or node.get("type") not in {"html", "xhtml"}:
        return _text(entry, ATOM + "title")
    markup = _atom_body(entry, "title", check)
    parser = _TitleText()
    parser.feed(markup)
    parser.close()
    return " ".join("".join(parser.parts).split())


_URL_CONTROLS = re.compile(r'[\x00-\x20\x7f-\x9f]')


def image_url(value: str) -> str:
    """Remote media needs an absolute HTTP(S) URL; no local-file authority.

    This is structural admission only. The existing HTTP worker still checks
    TLS, redirects, public DNS/IP addresses and response/decode limits.
    """
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if len(value) > 8192 or _URL_CONTROLS.search(value):
        return ""
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None):
            return ""
        parsed.port  # Reject malformed ports without resolving or fetching.
    except ValueError:
        return ""
    return value


def _tiny_image(node: ET.Element) -> bool:
    dimensions = (node.get(name, "").strip() for name in ("width", "height"))
    return all(value.isdecimal() and len(value) <= 5 and int(value) <= 16 for value in dimensions)


def _preview_image(entry: ET.Element) -> str:
    """One entry-local image, not channel artwork or alternative-size galleries.

    Explicit image attachments precede representative thumbnails. Network/TLS,
    public-address and decoded-image limits remain in the existing image worker.
    """
    for path in ("enclosure", ATOM + "link", MEDIA + "content", MEDIA + "group/" + MEDIA + "content"):
        for node in entry.iterfind(path):
            if _tiny_image(node):
                continue
            kind = node.get("type", "").split(";", 1)[0].strip().casefold()
            image = kind.startswith("image/") and len(kind) > len("image/")
            if node.tag == ATOM + "link" and node.get("rel") != "enclosure":
                continue
            if node.tag == MEDIA + "content" and not kind:
                image = node.get("medium", "").casefold() == "image"
            if image and (url := image_url(node.get("href" if node.tag == ATOM + "link" else "url", ""))):
                return url
    for path in (MEDIA + "thumbnail", MEDIA + "content/" + MEDIA + "thumbnail",
                 MEDIA + "group/" + MEDIA + "thumbnail",
                 MEDIA + "group/" + MEDIA + "content/" + MEDIA + "thumbnail"):
        for node in entry.iterfind(path):
            if not _tiny_image(node) and (url := image_url(node.get("url", ""))):
                return url
    return ""


def snapshot_digest(request_key: str, items: list[dict[str, str]]) -> str:
    """Bind complete parsed content/order to its source and parser identity.

    Channel clocks and XML formatting are not reader content. Hash one record
    at a time rather than allocating a second serialized whole-feed copy.
    """
    digest = hashlib.sha256(b"SignalDashRSSSnapshot/1\0" + request_key.encode("utf-8"))
    for item in items:
        data = json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def refuse_entity_expansion(payload: bytes) -> None:
    """Refuse XML whose own declarations could turn a small download into gigabytes.

    Declarations can only come before the first element, so this stops there. A
    short entity that stands for a character stays allowed. A default attribute
    value does not: the parser would copy it into every matching element.
    """
    parser, started = pyexpat.ParserCreate(), []

    def declared(_name, _parameter, value, *_):
        if value is not None and (len(value) > MAX_ENTITY_CHARS or re.search("&(?!#)|%", value)):
            raise ValueError("Feed declares expanding XML entities; keeping cached content")

    def attribute(_element, _name, _type, default, _required):
        if default is not None:
            raise ValueError("Feed declares default XML attributes; keeping cached content")
    parser.EntityDeclHandler, parser.AttlistDeclHandler = declared, attribute
    parser.StartElementHandler = lambda *_: started.append(True)
    try:
        for start in range(0, len(payload), XML_CHUNK_BYTES):
            parser.Parse(payload[start:start + XML_CHUNK_BYTES], False)
            if started:
                return
        parser.Parse(b"", True)  # Expat postpones a large token until the input ends.
    except pyexpat.ExpatError:
        return  # The real parser reports malformed XML.


def _entries(payload, check, base_url='', budget=None):
    if check is not None:
        check()
    parser = ET.XMLPullParser(events=("start", "end"))
    stack = []
    root_tag, expected, active = "", "", None
    channels, count, misplaced = 0, 0, False
    feed_base=active_base=''
    for start in range(0, len(payload) + XML_CHUNK_BYTES, XML_CHUNK_BYTES):
        if check is not None:
            check()
        if start < len(payload):
            parser.feed(payload[start:start + XML_CHUNK_BYTES])
        else:
            # Expat may defer a large token until close(). Drain those events
            # too, without disabling its normal reparsing protection.
            parser.close()
        for event, element in parser.read_events():
            if event == "start":
                stack.append(element)
                if len(stack) == 1:
                    root_tag = element.tag
                    if root_tag not in {"rss", ATOM + "feed"}:
                        raise ValueError("URL did not return an RSS/Atom feed; keeping cached content")
                    expected = "item" if root_tag == "rss" else ATOM + "entry"
                    if root_tag==ATOM+'feed':
                        feed_base=feed_urls.base_uri(base_url,element.get(feed_urls.XML_BASE),budget)
                elif root_tag == "rss" and len(stack) == 2 and element.tag == "channel":
                    channels += 1
                if element.tag == expected:
                    direct = ((root_tag == "rss" and len(stack) == 3 and stack[-2].tag == "channel")
                              or (root_tag == ATOM + "feed" and len(stack) == 2))
                    if direct:
                        active = element
                        # Descendant bases are resolved once by prepare_atom.
                        # Do not retain an expanded base string at every XML
                        # depth while the streaming parser builds this entry.
                        active_base=feed_urls.base_uri(feed_base,element.get(feed_urls.XML_BASE),budget) if root_tag==ATOM+'feed' else ''
                        count += 1
                        if count > MAX_FEED_ITEMS:
                            raise ValueError(f"RSS/Atom feed exceeds the {MAX_FEED_ITEMS}-entry resource limit; keeping cached content")
                    else:
                        misplaced = True
            else:
                if element is active:
                    yield element,active_base
                    active = None
                if active is None:
                    # Clearing alone leaves one empty shell per publication.
                    # Remove completed nodes; preserve whole active entries
                    # until their text, namespaces, tails and media are read.
                    element.clear()
                    if len(stack) > 1:
                        stack[-2].remove(element)
                stack.pop()
        if check is not None:
            check()
    if root_tag == "rss" and channels != 1:
        raise ValueError("RSS feed must contain one channel; keeping cached content")
    if misplaced:
        raise ValueError("Feed entries are outside the supported RSS/Atom structure; keeping cached content")
    if check is not None:
        check()


def parse_feed(payload: bytes, *, check=None, base_url='') -> list[dict[str, str]]:
    if len(payload) > MAX_FEED_BYTES:
        raise ValueError("RSS/Atom feed exceeds the 8 MiB resource limit; keeping cached content")
    if pyexpat.version_info < (2, 6, 0):
        raise ValueError("RSS/Atom requires Expat 2.6.0 or newer; update Python's XML library; keeping cached content")
    refuse_entity_expansion(payload)
    items: list[dict[str, str]] = []
    # A publisher can point independent updates at one reusable history page.
    # Keep URL-only article deduplication unless this snapshot supplies positive
    # evidence of distinct entry IDs for the same destination page.
    page_entries: dict[str, set[str]] = {}
    first_records, conflicts = {}, set()
    budget=feed_urls.RewriteBudget()
    hn_frontpage = hn_metadata.frontpage(base_url)
    entries = _entries(payload, check, base_url, budget)
    try:
        for entry,entry_base in entries:
            if check is not None:
                check()
            item = _feed_item(entry, check, entry_base, budget, hn_frontpage=hn_frontpage)
            identity = _text(entry, ATOM + 'id' if entry.tag == ATOM + 'entry' else 'guid')
            if identity:
                page = item['url'].split('#', 1)[0]
                # Fixed-size identity evidence survives narrow feed windows.
                item.update(feed_versions.publisher_keys(base_url, item['url'], identity))
                key = item['_feed_origin_key']
                publisher = item['_feed_id_key']
                first = first_records.setdefault(publisher, item)
                if feed_versions.evidence(first) != feed_versions.evidence(item):
                    conflicts.add(publisher)
            if identity and item['url']:
                item['_feed_entry_key'] = key
                known = page_entries.setdefault(page, set())
                if len(known) < 2:
                    known.add(key)
            items.append(item)
            if check is not None:
                check()
    finally:
        entries.close()
    for index, item in enumerate(items):
        if check is not None and index % 64 == 0:
            check()
        if item.get('_feed_id_key') in conflicts:
            feed_versions.mark(item)
        elif len(page_entries.get(item['url'].split('#', 1)[0], ())) < 2:
            item.pop('_feed_entry_key', None)
    return items


def _entry_link(entry):
    return _text(entry,'link') or next((node.attrib['href'] for node in entry.findall(ATOM+'link')
        if node.attrib.get('rel','alternate')=='alternate' and node.attrib.get('href')),'')


def _publisher_fields(entry, check=None):
    """Bounded optional claims, never publication time or identity evidence.

    Atom updated and the unqualified modDate/categories extension are kept
    separately from existing dates/filters. Oversized or structured values are
    omitted, not shortened or used to reject an otherwise complete article.
    """
    fields = {}
    modified = entry.find(ATOM + 'updated')
    if modified is None:
        modified = entry.find('modDate')
    if (modified is not None and not len(modified) and modified.text
            and len(modified.text) <= _PUBLISHER_DATE_CHARS):
        value = modified.text.strip()
        if value:
            fields['_publisher_updated'] = value
    labels, seen = [], set()
    for index, node in enumerate(entry.iterfind('categories/category')):
        if check is not None and index % 16 == 0:
            check()
        value = node.text or ''
        if index >= _PUBLISHER_CATEGORY_NODES or len(node) or len(value) > _PUBLISHER_LABEL_CHARS:
            return fields  # No partial category list masquerades as complete.
        value = value.strip()
        if value and value not in seen:
            labels.append(value)
            seen.add(value)
            if len(labels) > _PUBLISHER_CATEGORIES:
                return fields
    if labels:
        encoded = json.dumps(labels, ensure_ascii=False)
        if len(encoded.encode('utf-8')) <= _PUBLISHER_CATEGORY_BYTES:
            fields['_publisher_categories'] = encoded
    return fields


def _feed_item(entry, check, entry_base='', budget=None, *, hn_frontpage=False):
    plain_title = _text(entry, "title")
    previous_title = plain_title or _text(entry, ATOM + "title") or "Untitled"
    previous_link=_entry_link(entry)
    old_videos=feed_urls.prepare_atom(entry,entry_base,image_url,check,budget) if entry.tag==ATOM+'entry' else {}
    title = plain_title or _atom_title(entry, check) or "Untitled"
    body=_text(entry,CONTENT) or _text(entry,'description')
    field=''
    if not body:
        body=_atom_body(entry,'content',check);field='content'
        if not body:body=_atom_body(entry,'summary',check);field='summary'
    published = (_text(entry, "pubDate") or _text(entry, ATOM + "published")
                 or _text(entry, ATOM + "updated"))
    link = _entry_link(entry)
    item = {"title": title, "body": body, "url": link,
            "published": published, "_kind": "feed"}
    node=entry.find(ATOM+field) if field else None
    if body and node is not None and node.get('type')=='xhtml' and not (node.text or '').strip():
        # Old text-only Atom parsing could cache an empty body here. Retain
        # narrow recovery evidence; ordinary changed/empty posts do not qualify.
        item['_feed_empty_body_repair']='1'
    if link!=previous_link:item['_feed_url_key']=previous_link
    if field in old_videos:item['_feed_video_key']=old_videos[field]
    if title != previous_title:
        # Correct the headline without changing the pre-upgrade identity.
        # This is not a second display title or a new publisher GUID policy.
        item["_feed_title_key"] = previous_title
    if image := _preview_image(entry):
        item["_feed_image"] = image
        # Enrichment consumes the transient preview URL. Retain only fixed-size
        # evidence so image-only differences still address distinct records.
        item['_feed_image_key'] = hashlib.sha256(image.encode()).hexdigest()
    author = (_text(entry, "author") or _text(entry, CREATOR)
              or _text(entry, ATOM + "author/" + ATOM + "name"))
    if author:
        item["author"] = author
    categories = [node.text.strip() for node in entry.findall("category") if node.text and node.text.strip()]
    categories.extend(node.attrib.get("label") or node.attrib.get("term", "")
                      for node in entry.findall(ATOM + "category"))
    if any(categories):
        item["categories"] = json.dumps(list(dict.fromkeys(category for category in categories if category)))
    item.update(_publisher_fields(entry, check))
    if hn_frontpage and entry.tag == 'item':
        item.update(hn_metadata.rss_fields(entry, body))
    return item
