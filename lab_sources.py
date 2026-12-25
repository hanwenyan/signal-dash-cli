"""Publisher announcement metadata, without article/media downloads or JS.

These are page/widget formats, not stable public APIs. Validate the whole
recognized collection before returning a snapshot; failures retain the cache.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import html
from html.parser import HTMLParser
import json
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

LAB_URLS = {
    "kimi-research": "https://www.kimi.com/en/blog/",
    "cohere-blog": "https://cohere.com/blog",
    "minimax-news": "https://www.minimax.io/api/news?page=1&locale=en",
    "minimax-research": "https://www.minimax.io/blog",
}
_MAX_RECORDS = 200
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_SLUG = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}"
_HEADLINE_ONLY = "The official index provides this headline but no article text. Open original to read it."


def _invalid(message: str) -> ValueError:
    return ValueError(f"{message}; keeping cached content")


class _ScriptData(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts: list[str] = []
        self.parts: list[str] = []
        self.inside = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self.inside = True

    def handle_data(self, data: str) -> None:
        if self.inside:
            self.parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self.inside:
            self.scripts.append("".join(self.parts))
            self.parts.clear()
            self.inside = False


def publication_scripts(payload: bytes) -> list[str]:
    """Collect data for the existing Flight JSON reader; never execute scripts."""
    parser = _ScriptData()
    try:
        parser.feed(payload.decode("utf-8"))
    except UnicodeDecodeError:
        raise _invalid("lab publication index is not valid UTF-8") from None
    parser.close()
    return parser.scripts


def _plain(value: str) -> str:
    value = html.unescape(value)
    return " ".join("".join(char for char in value if char.isspace()
                            or (ord(char) >= 32 and not 127 <= ord(char) <= 159)).split())


def publication_date(value: object) -> str:
    """Retain day precision; timestamps need a publisher-supplied time zone."""
    if not isinstance(value, str) or len(value) > 64:
        return ""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return parsed.date().isoformat()
        if parsed.tzinfo is not None:
            return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        pass
    return ""


def publication_url(provider: str, value: str) -> str:
    if provider not in LAB_URLS or not 1 <= len(value) <= 2048:
        return ""
    if any(ord(char) <= 32 or 127 <= ord(char) <= 159 for char in value):
        return ""
    try:
        raw = urlsplit(value)
        if any(part in {".", ".."} for part in raw.path.split("/")):
            return ""
        base = "https://www.minimax.io" if provider.startswith("minimax-") else LAB_URLS[provider]
        parsed = urlsplit(urljoin(base, value))
        if (parsed.scheme != "https" or parsed.username is not None
                or parsed.password is not None or parsed.port is not None):
            return ""
    except ValueError:
        return ""
    path, host = parsed.path.rstrip("/"), parsed.hostname
    if provider == "kimi-research":
        valid = (host == "www.kimi.com" and bool(re.fullmatch(r"/en/blog/" + _SLUG, path)))
        # The research index deliberately links some releases to these owners.
        valid |= (host == "huggingface.co" and bool(re.fullmatch(r"/moonshotai/" + _SLUG, path)))
        valid |= (host == "github.com" and bool(re.fullmatch(r"/(?:MoonshotAI|kvcache-ai)/" + _SLUG, path)))
        valid |= (host == "moonshotai.github.io" and bool(re.fullmatch(r"/" + _SLUG, path)))
    else:
        expected = "cohere.com" if provider == "cohere-blog" else "www.minimax.io"
        prefix = "/news/" if provider == "minimax-news" else "/blog/"
        valid = host == expected and bool(re.fullmatch(re.escape(prefix) + _SLUG, path))
    return urlunsplit(("https", host, path, "", "")) if valid else ""


def _item(provider: str, identity: object, title: object, date: object,
          link: object, summary: object, categories: object) -> dict[str, str]:
    if (not isinstance(identity, str) or not _ID.fullmatch(identity)
            or not isinstance(title, str) or not 1 <= len(title) <= 2000
            or not isinstance(link, str) or not isinstance(summary, str) or len(summary) > 4000
            or not isinstance(categories, list) or len(categories) > 32
            or any(not isinstance(tag, str) or len(tag) > 256 for tag in categories)):
        raise _invalid("invalid lab publication metadata")
    title, published, url = _plain(title), publication_date(date), publication_url(provider, link)
    if not title or not published or not url:
        raise _invalid("lab publication has an invalid title, date, or link")
    summary = _plain(summary)
    note = "Official index excerpt; open original for the full article." if summary else _HEADLINE_ONLY
    item = {"title": title, "url": url, "published": published,
            "body": html.escape("\n\n".join(filter(None, (summary, note)))),
            "_kind": "feed", "_announcement_id": provider + ":" + identity}
    tags = list(dict.fromkeys(filter(None, (_plain(tag) for tag in categories))))
    if tags:
        item["categories"] = json.dumps(tags)
    return item


def _store(items: dict[str, dict[str, str]], item: dict[str, str]) -> None:
    identity = item["_announcement_id"]
    previous = items.get(identity)
    if previous is not None and previous != item:
        # Cohere lists one post twice, with its excerpt in only one of the lists.
        if ({**previous, "body": ""} != {**item, "body": ""}
                or _HEADLINE_ONLY not in (previous["body"], item["body"])):
            raise _invalid("conflicting lab publication identities")
        if item["body"] == _HEADLINE_ONLY:
            item = previous
    if any(row["url"] == item["url"] and key != identity for key, row in items.items()):
        raise _invalid("conflicting lab publication links")
    items[identity] = item
    if len(items) > _MAX_RECORDS:
        raise _invalid("lab publication index exceeds supported record count")


def _records(value: object) -> list[dict[str, object]]:
    if (not isinstance(value, list) or not 1 <= len(value) <= _MAX_RECORDS
            or any(not isinstance(row, dict) for row in value)):
        raise _invalid("lab publication collection has an empty or changed schema")
    return value


def _optional_text(record: dict[str, object], key: str) -> str:
    value = record.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _invalid("invalid Cohere publication excerpt")
    return value


def _cohere_item(record: dict[str, object]) -> dict[str, str]:
    if "_id" in record:
        slug, tags = record.get("slug"), record.get("tagReferences", [])
        if (not isinstance(slug, dict) or not isinstance(slug.get("current"), str)
                or not isinstance(tags, list) or len(tags) > 32
                or any(not isinstance(tag, dict) or not isinstance(tag.get("tag"), list)
                       or not 1 <= len(tag["tag"]) <= 32 for tag in tags)):
            raise _invalid("invalid Cohere publication schema")
        link = "/" + slug["current"]
        categories = [name for tag in tags for name in tag["tag"]]
        return _item("cohere-blog", record["_id"], record.get("title"), record.get("date"),
                     link, _optional_text(record, "subtitle"), categories)
    # Legacy Ghost records can still appear inside the current browse list.
    slug, tags = record.get("slug"), record.get("tags", [])
    if (not isinstance(slug, str) or not re.fullmatch(_SLUG, slug)
            or not isinstance(tags, list) or len(tags) > 32
            or any(not isinstance(tag, dict) or not isinstance(tag.get("name"), str) for tag in tags)):
        raise _invalid("invalid Cohere legacy publication schema")
    return _item("cohere-blog", record.get("id"), record.get("title"), record.get("published_at"),
                 "/blog/" + slug, _optional_text(record, "custom_excerpt") or _optional_text(record, "excerpt"),
                 [tag["name"] for tag in tags])


def _validate_pagination(node: dict[str, object], count: int) -> None:
    page = node.get("pagination")
    if not isinstance(page, dict) or any(type(page.get(key)) is not int for key in ("page", "limit", "pages", "total")):
        raise _invalid("invalid Cohere browse pagination")
    limit, total, pages = page["limit"], page["total"], page["pages"]
    if (page["page"] != 1 or not 1 <= limit <= _MAX_RECORDS or total < 1
            or count != min(limit, total) or pages != (total + limit - 1) // limit
            or page.get("prev") is not None or page.get("next") != (2 if pages > 1 else None)):
        raise _invalid("incomplete or changed Cohere browse pagination")


def _sorted(items: dict[str, dict[str, str]], limit: int) -> list[dict[str, str]]:
    def key(item: dict[str, str]) -> datetime:
        date = datetime.fromisoformat(item["published"])
        return date.replace(tzinfo=timezone.utc) if date.tzinfo is None else date
    return sorted(items.values(), key=key, reverse=True)[:limit]


def merge_publications(collections: Iterable[list[dict[str, str]]], limit: int) -> list[dict[str, str]]:
    items: dict[str, dict[str, str]] = {}
    for collection in collections:
        for item in collection:
            _store(items, item)
    return _sorted(items, limit)


def parse_publications(provider: str, nodes: Iterable[dict[str, object]], limit: int,
                       *, cohere_region: str = "blog-browse-all") -> list[dict[str, str]]:
    items: dict[str, dict[str, str]] = {}
    recognized = False
    for node in nodes:
        if provider == "kimi-research" and "articleList" in node:
            collection = node["articleList"]
            if node.get("langPrefix") != "/en" or not isinstance(collection, dict):
                raise _invalid("invalid Kimi research collection")
            for record in _records(collection.get("items")):
                _store(items, _item(provider, record.get("id"), record.get("title"), record.get("date"),
                                    record.get("href"), record.get("description", ""), ["Research"]))
            recognized = True
        elif provider == "cohere-blog":
            if node.get("regionId") == cohere_region:
                records = _records(node.get("posts"))
                _validate_pagination(node, len(records))
                for record in records:
                    _store(items, _cohere_item(record))
                recognized = True
            elif "post" in node and "imageSize" in node:
                if not isinstance(node["post"], dict):
                    raise _invalid("invalid Cohere featured publication")
                _store(items, _cohere_item(node["post"]))
            elif node.get("_type") == "web3BlogPostsCarouselSection":
                for record in _records(node.get("blogPosts")):
                    if record.get("_type") == "ghostBlogPost":
                        # These are link-only references, not hydrated metadata.
                        if not isinstance(record.get("blogUrl"), str) or not publication_url(provider, record["blogUrl"]):
                            raise _invalid("invalid Cohere legacy publication reference")
                        continue
                    _store(items, _cohere_item(record))
    if not recognized or not items:
        raise _invalid("official lab index returned no recognizable publication collection")
    return _sorted(items, limit)


def parse_minimax(payload: bytes, limit: int) -> list[dict[str, str]]:
    try:
        response = json.loads(payload)
    except (ValueError, RecursionError):
        raise _invalid("MiniMax news response is not valid JSON") from None
    if (not isinstance(response, dict) or type(response.get("page")) is not int or response["page"] != 1
            or type(response.get("hasMore")) is not bool or type(response.get("total")) is not int):
        raise _invalid("invalid MiniMax news page schema")
    records = _records(response.get("data"))
    # This widget reports the returned page count, not the complete archive.
    if response["total"] != len(records):
        raise _invalid("incomplete MiniMax news page")
    items: dict[str, dict[str, str]] = {}
    for record in records:
        date = record.get("publishDate")
        if type(date) is int:
            if not 10 ** 12 <= date < 10 ** 13:
                raise _invalid("invalid MiniMax publication milliseconds")
            date = datetime.fromtimestamp(date / 1000, timezone.utc).isoformat()
        slug = record.get("slug")
        if not isinstance(slug, str) or not re.fullmatch(_SLUG, slug):
            raise _invalid("invalid MiniMax publication slug")
        _store(items, _item("minimax-news", record.get("newsId"), record.get("title"), date,
                            "/news/" + slug, record.get("summary", ""), record.get("tags", [])))
    return _sorted(items, limit)


@dataclass
class _ResearchFrame:
    tag: str
    field: str
    hidden: bool
    parts: list[str] = field(default_factory=list)
    size: int = 0


class _MiniMaxResearch(HTMLParser):
    """Read complete SSR publication cards, not model navigation or Flight data.

    Each card owns its heading, before-heading category/date spans and article
    excerpt. Since late 2026 the article wraps the whole card instead: heading,
    then a footer with the date, and no excerpt.
    No CSS utility names or individual model names are matched.
    """
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
    HIDDEN = {"script", "style", "header", "nav", "footer", "aside", "svg", "noscript", "button"}
    FIELD_LIMITS = {"heading": 256, "title": 2000, "summary": 4000, "meta": 256}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[_ResearchFrame] = []
        self.card: dict[str, object] | None = None
        self.items: dict[str, dict[str, str]] = {}
        self.research_heading = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.VOID:
            return
        if len(self.stack) >= 128:
            raise _invalid("MiniMax research HTML exceeds supported nesting")
        # A footer inside a card holds its date; elsewhere it is page navigation.
        hidden = (tag in self.HIDDEN and not (tag == "footer" and self.card is not None)
                  or bool(self.stack and self.stack[-1].hidden))
        if tag == "h1":  # The page heading can sit in the page's own header.
            hidden = any(frame.tag in self.HIDDEN - {"header"} for frame in self.stack)
        capture = ""
        if not hidden:
            if tag == "a" and self.research_heading:
                if self.card is not None:
                    raise _invalid("nested MiniMax publication links")
                self.card = {"href": dict(attrs).get("href"), "depth": len(self.stack), "tags": [], "dates": []}
            if self.card is not None:
                if tag in {"h2", "h3"}:
                    if "title_seen" in self.card:
                        raise _invalid("multiple MiniMax publication headings")
                    self.card["title_seen"], capture = True, "title"
                    self.card["wrapped"] = any(frame.tag == "article" for frame in self.stack)
                elif tag == "article":
                    if "summary_seen" in self.card:
                        raise _invalid("multiple MiniMax publication excerpts")
                    self.card["summary_seen"], capture = True, "summary"
                elif tag == "time" or tag == "span" and "title_seen" not in self.card:
                    capture = "meta"
            elif tag == "h1":
                capture = "heading"
        self.stack.append(_ResearchFrame(tag, capture, hidden))

    def handle_data(self, data: str) -> None:
        if not self.stack or self.stack[-1].hidden:
            return
        for frame in reversed(self.stack):
            if frame.field:
                frame.size += len(data)
                if frame.size > self.FIELD_LIMITS[frame.field]:
                    raise _invalid("MiniMax publication field exceeds supported size")
                frame.parts.append(data)
                break

    def handle_endtag(self, tag: str) -> None:
        if tag in self.VOID:
            return
        if not self.stack or self.stack[-1].tag != tag:
            raise _invalid("incomplete or changed MiniMax research HTML")
        frame = self.stack.pop()
        text = _plain("".join(frame.parts))
        if frame.field == "heading":
            self.research_heading |= text.casefold() == "minimax research"
        elif self.card is not None:
            if frame.field in {"title", "summary"}:
                self.card[frame.field] = text
            elif frame.field == "meta" and text:
                key = "dates" if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else "tags"
                self.card[key].append(text)
                if len(self.card[key]) > (1 if key == "dates" else 32):
                    raise _invalid("invalid MiniMax research date/category fields")
            if tag == "a" and len(self.stack) == self.card["depth"]:
                card, self.card = self.card, None
                if "title_seen" not in card and "summary_seen" not in card:
                    return  # Ordinary navigation does not constitute a card.
                if "title" not in card or "summary" not in card or len(card["dates"]) != 1:
                    raise _invalid("MiniMax research card has missing publication fields")
                link = card["href"]
                url = publication_url("minimax-research", link) if isinstance(link, str) else ""
                if not url:
                    raise _invalid("invalid MiniMax research publication link")
                # The SSR index has no immutable CMS ID. A canonical permalink
                # hash preserves flags through title/excerpt corrections, not
                # through publisher URL moves; never fabricate that guarantee.
                identity = hashlib.sha256(url.encode()).hexdigest()
                _store(self.items, _item("minimax-research", identity, card["title"], card["dates"][0],
                                        url, "" if card["wrapped"] else card["summary"], card["tags"]))


def parse_minimax_research(payload: bytes, limit: int) -> list[dict[str, str]]:
    parser = _MiniMaxResearch()
    try:
        parser.feed(payload.decode("utf-8"))
    except UnicodeDecodeError:
        raise _invalid("MiniMax research index is not valid UTF-8") from None
    parser.close()
    if parser.stack or parser.card is not None or not parser.research_heading or not parser.items:
        raise _invalid("MiniMax research index has no complete recognizable publication collection")
    return _sorted(parser.items, limit)
