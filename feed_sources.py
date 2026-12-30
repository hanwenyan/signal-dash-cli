"""Small, read-only adapters for official publication indexes and Hub metadata.

No JavaScript execution, article scraping, login, or model-weight downloads.
Index formats are not public APIs. Recognized structural failures surface errors
and retain cached content; unknown publisher changes can still need adapter work.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
import html
from html.parser import HTMLParser
import json
import re
from urllib.error import HTTPError
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

import release_sources
import investor_sources
import lab_sources
import financial_reports
import modelstudio_sources
import product_sources
import company_sources

INDEX_URLS = {
    "anthropic-news": "https://www.anthropic.com/news",
    "anthropic-engineering": "https://www.anthropic.com/engineering",
    "meta-ai": "https://research.meta.ai/",
    **release_sources.RELEASE_URLS,
    **investor_sources.INVESTOR_URLS,
    **lab_sources.LAB_URLS,
    **financial_reports.RESULT_URLS,
    **modelstudio_sources.URLS,
    **product_sources.URLS,
    **company_sources.URLS,
}
MAX_INDEX_ITEMS = 100
MAX_INDEX_BYTES = 2 * 1024 * 1024
# Codex publishes its whole changelog in one feed, 4.6 MB in December 2026.
INDEX_BYTES = {'codex-updates': product_sources.MAX_PAGE_BYTES}
COHERE_PRODUCTS_URL = "https://cohere.com/blog/tag/product-launch"
CLAUDE_UPDATES_URL = 'https://claude.com/resources/product-updates'
COMPOSITE_INDEX_PROVIDERS = frozenset({'anthropic-news', 'cohere-blog', 'claude-product'})
COMPLETE_INDEX_PROVIDERS = (release_sources.COMPLETE_PROVIDERS | frozenset(modelstudio_sources.URLS)
                            | frozenset(product_sources.URLS) | frozenset(company_sources.URLS))
INDEX_ARCHIVE_VERSIONS = {**release_sources.ARCHIVE_VERSIONS,
                        'anthropic-news':'news-and-product-updates/2',
                        'anthropic-engineering':'calendar-days/1',
                        'cohere-blog':'products/1:' + COHERE_PRODUCTS_URL,
                        'modelstudio-models':modelstudio_sources.PARSER_VERSION,
                        'codex-updates':product_sources.PARSER_VERSION,
                        'claude-product':product_sources.claude_products.PARSER_VERSION,
                        'xai-news':company_sources.PARSER_VERSION}
PUBLICATION_PROVIDERS = frozenset({"anthropic-news", "anthropic-engineering", "meta-ai"})
PUBLICATION_PARSER_VERSION = "1"
_MONTH_DATE = re.compile(
    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\s+\d{1,2},\s+\d{4}\b"
)
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


def clean_text(value: str) -> str:
    return " ".join(value.split())


def index_url(provider: str) -> str:
    try:
        return INDEX_URLS[provider]
    except KeyError:
        raise ValueError(f"unknown index provider: {provider}; use {', '.join(INDEX_URLS)}") from None


def hub_url(author: str, limit: str = "20") -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", author):
        raise ValueError("Hugging Face author must be an organization/user name, not a URL")
    if not limit.isdecimal() or not 1 <= int(limit) <= 50:
        raise ValueError("Hugging Face limit must be an integer between 1 and 50")
    return "https://huggingface.co/api/models?" + urlencode(
        {"author": author, "sort": "createdAt", "direction": "-1", "limit": int(limit)}
    )


def date_value(value: str) -> str:
    """Normalize real publisher dates, never substitute the fetch time."""
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        timestamp = timestamp.replace(tzinfo=timezone.utc) if timestamp.tzinfo is None else timestamp
        return timestamp.astimezone(timezone.utc).isoformat()
    except ValueError:
        pass
    match = _MONTH_DATE.search(value)
    if match:
        text = match[0].replace("Sept ", "Sep ")
        for format_ in ("%b %d, %Y", "%B %d, %Y"):
            try:
                return datetime.strptime(text, format_).replace(tzinfo=timezone.utc).isoformat()
            except ValueError:
                pass
    return ""


def article_url(provider: str, value: str) -> str:
    base = CLAUDE_UPDATES_URL if provider == 'claude-resources' else index_url(provider)
    try:
        parsed, origin = urlsplit(urljoin(base, value)), urlsplit(base)
        hosts = {origin.hostname, "ai.meta.com"} if provider == "meta-ai" else {origin.hostname}
        if parsed.scheme != "https" or parsed.hostname not in hosts or parsed.username or parsed.password or parsed.port:
            return ""
    except ValueError:
        return ""
    prefix = {'anthropic-engineering': '/engineering/', 'meta-ai': '/blog/',
              'claude-resources': '/resources/articles/'}.get(provider, '/news/')
    path = parsed.path.rstrip("/")
    if not (path.startswith(prefix) or (provider == "anthropic-news" and path.startswith("/claude-"))):
        return ""
    if not re.fullmatch(r"/[A-Za-z0-9/-]+", path) or path == prefix.rstrip("/"):
        return ""
    return urlunsplit(("https", parsed.hostname if provider == "meta-ai" else origin.netloc, path, "", ""))


@dataclass
class _Frame:
    tag: str
    attrs: dict[str, str]
    texts: list[str] = field(default_factory=list)
    size: int = 0
    urls: set[str] = field(default_factory=set)
    fields: dict[str, str] = field(default_factory=dict)

    def add_text(self, text: str) -> None:
        if self.size < 4000:
            text = text[:4000 - self.size]
            self.texts.append(text)
            self.size += len(text)


class _IndexParser(HTMLParser):
    """Use semantic headings/times; associate out-of-anchor dates within one card."""

    def __init__(self, provider: str) -> None:
        super().__init__(convert_charrefs=True)
        self.provider = provider
        self.frames: list[_Frame] = []
        self.items: dict[str, dict[str, str]] = {}
        self.article_links: set[str] = set()
        self.category_links: set[str] = set()
        self.scripts: list[str] = []
        self.script_parts: list[str] = []
        self.hidden = ""

    def _date(self, value: str) -> str:
        normalized = date_value(value)
        # Calendar labels/time attributes supply no announcement hour. Keep
        # real timestamp precision when supplied, but do not invent midnight.
        return normalized[:10] if normalized and (
            _MONTH_DATE.search(value) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)
        ) else normalized

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.hidden:
            return
        if tag in {"script", "style"}:
            self.hidden = tag
            return
        if tag in _VOID_TAGS:
            return
        if len(self.frames) >= 128:
            raise ValueError("publication index exceeds supported HTML nesting")
        frame = _Frame(tag, {key: value or "" for key, value in attrs})
        classes = frame.attrs.get('class', '').split()
        if tag == 'a' and (url := article_url(self.provider, frame.attrs.get('href', ''))):
            if self.provider == 'anthropic-news' and any(cls.endswith('_category-link') for cls in classes):
                self.category_links.add(url)
            elif self.provider != 'claude-resources' or any(cls.startswith('ResourceCard-') and cls.endswith('__card') for cls in classes):
                frame.urls.add(url)
                self.article_links.add(url)
        if tag == "time" and (date := self._date(frame.attrs.get("datetime", ""))):
            frame.fields["published"] = date
        self.frames.append(frame)

    def handle_data(self, data: str) -> None:
        if self.hidden == "script":
            self.script_parts.append(data)
        elif not self.hidden and self.frames and (text := clean_text(data)):
            self.frames[-1].add_text(text)

    def handle_endtag(self, tag: str) -> None:
        if self.hidden:
            if tag == self.hidden:
                if tag == "script":
                    self.scripts.append("".join(self.script_parts))
                    self.script_parts.clear()
                self.hidden = ""
            return
        if not self.frames or tag in _VOID_TAGS:
            return
        index = next((i for i in range(len(self.frames) - 1, -1, -1) if self.frames[i].tag == tag), None)
        if index is None:
            return
        while len(self.frames) > index:
            self._finish(self.frames.pop())

    def _finish(self, frame: _Frame) -> None:
        text = clean_text(" ".join(frame.texts))
        cls = frame.attrs.get("class", "").lower()
        if frame.tag in {"h1", "h2", "h3", "h4", "h5"} or "__title" in cls or "__featuredtitle" in cls:
            frame.fields["title"] = text
        elif "__summary" in cls or "__body" in cls:
            frame.fields["summary"] = text
        elif "__subject" in cls:
            frame.fields["category"] = text
        elif self.provider == 'anthropic-news' and any(token.endswith('_category-link') for token in cls.split()):
            frame.fields['category'] = text
        is_claude_date = self.provider == 'claude-resources' and any(
            token.startswith('resourcecard-') and token.endswith('__meta') for token in cls.split())
        if (frame.tag == 'time' or is_claude_date) and (date := self._date(text)):
            frame.fields.setdefault("published", date)
        if self.provider == 'anthropic-news':
            frame.urls.difference_update(self.category_links)
        if len(frame.urls) == 1:
            url = next(iter(frame.urls))
            if frame.tag == "a":
                label = frame.attrs.get("aria-label", "").removeprefix("Read ")
                title = frame.fields.get("title") or label or text
                if title and title.casefold() not in {"featured", "read", "read more", "learn more"}:
                    item = self.items.setdefault(url, {"url": url})
                    # The same article can have title, image and description
                    # anchors. A description or an accessibility label cannot
                    # replace the title from its actual heading.
                    if frame.fields.get('title') or not item.get('title'):
                        item['title'] = title
                    item.update({key: value for key, value in frame.fields.items() if key != 'title' and value})
            if url in self.items and not self.items[url].get("published"):
                if date := frame.fields.get('published') or (self._date(text) if self.provider != 'claude-resources' else ''):
                    self.items[url]["published"] = date
        if self.frames:
            parent = self.frames[-1]
            parent.add_text(text)
            # Keep at most two URLs plus a sentinel: multi-article containers
            # must never donate another card's date or summary to an article.
            parent.urls.update(frame.urls)
            if len(parent.urls) > 3:
                parent.urls = set(sorted(parent.urls)[:2]) | {"multiple"}
            if len(parent.urls) <= 1:
                parent.fields.update({key: value for key, value in frame.fields.items() if value})


class _MetaResearchParser(_IndexParser):
    """Only publication cards in the current index's main, never model menus."""
    def __init__(self):
        super().__init__("meta-ai")
        self.seen_main = self.in_main = False
        self.ignored_depth = 0

    def handle_starttag(self, tag, attrs):
        if self.ignored_depth:
            self.ignored_depth += tag not in _VOID_TAGS
            return
        if tag == "main":
            if self.seen_main:
                raise ValueError("Meta research index has multiple main roots; keeping cached content")
            self.seen_main = self.in_main = True
        if self.in_main:
            if tag in {"header", "footer", "nav"}:
                self.ignored_depth = 1
            else:
                super().handle_starttag(tag, attrs)

    def handle_data(self, data):
        if self.in_main and not self.ignored_depth:
            super().handle_data(data)

    def handle_endtag(self, tag):
        if self.ignored_depth:
            self.ignored_depth -= tag not in _VOID_TAGS
            return
        if self.in_main:
            super().handle_endtag(tag)
            if tag == "main":
                self.in_main = False

    def close(self):
        super().close()
        if not self.seen_main or self.in_main:
            raise ValueError("Meta research index lacks a complete main root; keeping cached content")


def _flight_objects(scripts: list[str]) -> Iterator[dict[str, object]]:
    """Read Next's JSON data, not JavaScript. Length-delimited text is skipped.

    Text records can contain newlines or adjacent records. Splitting the whole
    stream on newlines loses the publication archive (and can mix image data).
    """
    decoder = json.JSONDecoder()
    chunks: list[str] = []
    marker = "self.__next_f.push("
    for script in scripts:
        position = 0
        while (start := script.find(marker, position)) >= 0:
            try:
                value, position = decoder.raw_decode(script, start + len(marker))
            except ValueError:
                break
            if isinstance(value, list) and len(value) == 2 and value[0] == 1 and isinstance(value[1], str):
                chunks.append(value[1])
    payload = "".join(chunks).encode()
    position = 0
    while position < len(payload):
        if payload[position:position + 1] == b"\n":
            position += 1
            continue
        colon = payload.find(b":", position, position + 20)
        # Resource hints have no record ID (":HL...") and are skipped below.
        if colon < 0 or not re.fullmatch(rb"[0-9a-f]*", payload[position:colon]):
            break
        position = colon + 1
        if payload[position:position + 1] == b"T":
            comma = payload.find(b",", position, position + 20)
            if comma < 0 or not re.fullmatch(rb"[0-9a-f]+", payload[position + 1:comma]):
                break
            position = comma + 1 + int(payload[position + 1:comma], 16)
            continue
        end = payload.find(b"\n", position)
        end = len(payload) if end < 0 else end
        record = payload[position:end]
        position = end + 1
        if record[:1] not in {b"[", b"{", b'"'}:
            continue
        try:
            pending = [json.loads(record)]
        except (ValueError, RecursionError):
            continue
        while pending:
            node = pending.pop()
            if isinstance(node, dict):
                yield node
                pending.extend(node.values())
            elif isinstance(node, list):
                pending.extend(node)
            elif isinstance(node, str) and node.startswith(("{", "[")):
                # The publication collection is itself a serialized JSON prop.
                try:
                    pending.append(json.loads(node))
                except (ValueError, RecursionError):
                    pass


def index_bytes(provider: str) -> int:
    return INDEX_BYTES.get(provider, MAX_INDEX_BYTES)


def parse_index(provider: str, payload: bytes, *, check=None) -> list[dict[str, str]]:
    if provider in financial_reports.RESULT_URLS:
        return financial_reports.parse_results(provider, payload)
    index_url(provider)
    if provider not in INDEX_BYTES and len(payload) > MAX_INDEX_BYTES:  # The others check their own limit.
        raise ValueError("publication index exceeds 2 MiB limit; keeping cached content")
    if provider in company_sources.URLS:
        return company_sources.parse_news(provider,payload,check=check)
    if provider in product_sources.URLS:
        return product_sources.parse_updates(provider,payload,check=check)
    if provider in release_sources.RELEASE_URLS:
        return release_sources.parse_notes(provider, payload)
    if provider in modelstudio_sources.URLS:
        return modelstudio_sources.parse_updates(provider,payload)
    if provider in investor_sources.INVESTOR_URLS:
        return investor_sources.parse_announcements(provider, payload)
    if provider == "minimax-news":
        return lab_sources.parse_minimax(payload, MAX_INDEX_ITEMS)
    if provider == "minimax-research":
        return lab_sources.parse_minimax_research(payload, MAX_INDEX_ITEMS)
    if provider in lab_sources.LAB_URLS:
        return lab_sources.parse_publications(provider, _flight_objects(lab_sources.publication_scripts(payload)), MAX_INDEX_ITEMS)
    parser = _MetaResearchParser() if provider == "meta-ai" else _IndexParser(provider)
    parser.feed(payload.decode("utf-8"))
    parser.close()
    items = parser.items
    if provider.startswith("anthropic-"):
        expected = "post" if provider == "anthropic-news" else "engineeringArticle"
        prefix = "/news/" if expected == "post" else "/engineering/"
        visible_titles = {item.get("title"): url for url, item in items.items()}
        for node in _flight_objects(parser.scripts):
            slug = node.get("slug")
            title, published = node.get("title"), node.get("publishedOn")
            if node.get("_type") != expected or not isinstance(slug, dict) or not isinstance(title, str) or not isinstance(published, str):
                continue
            path = slug.get("current")
            if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9-]+", path):
                continue
            url = visible_titles.get(clean_text(title)) or article_url(provider, prefix + path)
            if not url:
                continue
            item = items.setdefault(url, {"url": url, "title": clean_text(title)})
            if date := parser._date(published):
                item["published"] = date
            if isinstance(node.get("summary"), str) and node["summary"]:
                item.setdefault("summary", clean_text(node["summary"]))
    return _index_items(parser)


def _index_items(parser, *, dated=False):
    # A surviving old card must not certify a partial layout as a healthy
    # refresh. Section links are navigation; only cards count as publications.
    expected = parser.article_links - parser.category_links
    if any(not parser.items.get(url, {}).get('title') for url in expected):
        raise ValueError("official index has article links without readable titles; keeping cached content")
    result: list[dict[str, str]] = []
    for url, record in parser.items.items():
        if url in parser.category_links or not record.get('title'):
            continue
        if dated and not record.get('published'):
            raise ValueError('official product update lacks a readable date; keeping cached content')
        summary = record.get("summary", "")
        note = "Official index excerpt; open original for the full article." if summary else "The official index provides this headline but no article text. Open original to read it."
        body = "\n\n".join(filter(None, (summary, note)))
        item = {"title": record["title"], "url": record["url"], "published": record.get("published", ""), "body": html.escape(body), "_kind": "feed"}
        if category := record.get("category"):
            item["categories"] = json.dumps([category])
        result.append(item)
    if not result:
        raise ValueError("official index returned no recognizable articles; keeping cached content")
    return sorted(result, key=lambda item: date_value(item["published"]), reverse=True)[:MAX_INDEX_ITEMS]


def load_index(provider: str, fetch: Callable[[str], bytes], *, check=None) -> list[dict[str, str]]:
    try:
        primary = parse_index(provider, fetch(index_url(provider)),check=check)
    except (ValueError, HTTPError):
        if provider != 'claude-product':
            raise
        # The page has summaries but no stable contract. Its feed has headlines only.
        return product_sources.claude_products.parse_headlines(fetch(product_sources.claude_products.FEED_URL), check=check)
    if provider == 'anthropic-news':
        payload = fetch(CLAUDE_UPDATES_URL)
        if len(payload) > MAX_INDEX_BYTES:
            raise ValueError('official product index exceeds 2 MiB limit; keeping cached content')
        parser = _IndexParser('claude-resources')
        parser.feed(payload.decode('utf-8'))
        parser.close()
        combined = {item['url']: item for item in (*primary, *_index_items(parser, dated=True))}
        return sorted(combined.values(), key=lambda item: date_value(item['published']), reverse=True)[:MAX_INDEX_ITEMS]
    if provider == "cohere-blog":
        # The root's product carousel has legacy link-only references. The
        # fixed official category index supplies their real publisher metadata
        # without guessing titles/dates or following articles/media.
        payload = fetch(COHERE_PRODUCTS_URL)
        if len(payload) > MAX_INDEX_BYTES:
            raise ValueError("publication index exceeds 2 MiB limit; keeping cached content")
        products = lab_sources.parse_publications(provider,
            _flight_objects(lab_sources.publication_scripts(payload)), MAX_INDEX_ITEMS,
            cohere_region="blog-category-browse")
        return lab_sources.merge_publications((primary, products), MAX_INDEX_ITEMS)
    return primary


def parse_models(author: str, limit: str, payload: bytes) -> list[dict[str, str]]:
    hub_url(author, limit)
    records = json.loads(payload)
    if not isinstance(records, list):
        raise ValueError("Hugging Face returned an unexpected model list; keeping cached content")
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for record in records[:int(limit)]:
        if not isinstance(record, dict):
            raise ValueError("Hugging Face returned invalid model metadata; keeping cached content")
        identity, created = record.get("id"), record.get("createdAt")
        if not isinstance(identity, str) or not identity.startswith(author + "/") or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", identity) or len(identity) > 256 or identity.split("/", 1)[1] in {".", ".."}:
            raise ValueError("Hugging Face returned a model outside the configured owner; keeping cached content")
        if "private" in record and not isinstance(record["private"], bool):
            raise ValueError("Hugging Face returned invalid visibility metadata; keeping cached content")
        if record.get("private") or identity in seen:
            continue
        try:
            timestamp = datetime.fromisoformat(created.replace("Z", "+00:00")) if isinstance(created, str) else None
            if timestamp is None or timestamp.tzinfo is None:
                raise ValueError
        except ValueError:
            raise ValueError("Hugging Face model lacks a valid repository creation date; keeping cached content") from None
        date = timestamp.astimezone(timezone.utc).isoformat()
        seen.add(identity)
        lines = ["Public model repository metadata, not an official release announcement.", f"Repository created: {created}"]
        for label, key in (("Task", "pipeline_tag"), ("Library", "library_name")):
            if isinstance(record.get(key), str) and record[key]:
                lines.append(f"{label}: {clean_text(record[key])}")
        tags = record.get("tags", [])
        if isinstance(tags, list):
            licenses = [tag.removeprefix("license:") for tag in tags if isinstance(tag, str) and tag.startswith("license:")]
            if licenses:
                lines.append("License tags: " + ", ".join(licenses[:3]))
        lines.extend(["", "Only metadata is fetched. Open original for the model card, availability, weights, and usage instructions."])
        items.append({"id": identity, "title": identity.split("/", 1)[1], "author": author, "published": date, "body": html.escape("\n".join(lines)), "url": "https://huggingface.co/" + identity, "_kind": "model"})
    return sorted(items, key=lambda item: item["published"], reverse=True)


def load_models(author: str, limit: str, fetch: Callable[[str], bytes]) -> list[dict[str, str]]:
    return parse_models(author, limit, fetch(hub_url(author, limit)))
