"""What one feed item holds: text, links, media, dates, identity links and filters."""

from __future__ import annotations

from datetime import datetime, timezone
import html
from html.parser import HTMLParser
import json
import time
from typing import NamedTuple
import urllib.parse

from content_cache import byte_lru_cache
import content_filters
import date_rules
from item_store import BodyReference, item_body
import rss_sources
import source_transport
import story_keys
import story_urls

HTML_CACHE_BYTES = 4 * 1024 * 1024
METADATA_CACHE_BYTES = 512 * 1024
FILTER_FIELDS = ("exclude_title_terms", "exclude_authors", "exclude_categories")


class MediaExtractor(HTMLParser):
    """Collect media without retaining prose or constructing plain-text tables."""
    def __init__(self, *, check=None) -> None:
        super().__init__()
        self.images: list[str] = []
        self.links: list[str] = []
        self._check, self._events = check, 0

    def _checkpoint(self, _value=None) -> None:
        if self._check is not None:
            self._events += 1
            if self._events % 64 == 0:
                self._check()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._checkpoint()
        if tag not in {"img", "a"}:
            return
        values = dict(attrs)
        if tag == "img":
            width, height = (values.get("width") or "").strip(), (values.get("height") or "").strip()
            tiny = width.isdecimal() and height.isdecimal() and int(width) <= 16 and int(height) <= 16
            if values.get("src") and not tiny:
                self.images.append(html.unescape(values["src"] or ""))
        elif values.get("href"):
            self.links.append(html.unescape(values["href"] or ""))

    handle_endtag = _checkpoint
    handle_data = _checkpoint
    handle_comment = _checkpoint
    handle_decl = _checkpoint
    handle_pi = _checkpoint
    unknown_decl = _checkpoint


class TextExtractor(MediaExtractor):
    BLOCKS = {"article", "blockquote", "br", "caption", "div", "h1", "h2", "h3", "li", "p", "section"}
    MAX_BUFFERED_ROWS = 8

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.hidden_depth = 0
        self.table_depth = 0
        self.rows: list[tuple[int, list[tuple[list[str], str]]]] = []

    def append_part(self, value: str) -> None:
        cells = self.rows[-1][1] if self.rows else []
        (cells[-1][0] if cells else self.parts).append(value)

    def finish_row(self) -> None:
        _, cells = self.rows.pop()
        if cells:
            row = " | ".join((" ".join("".join(parts).split()) + spans).strip() for parts, spans in cells)
            # Nested layout tables remain grouped rather than merging their rows.
            if self.rows and self.rows[-1][1]:
                row = f"[{row}]"
            self.append_part("\n" + row + "\n")

    def close(self) -> None:
        super().close()
        while self.rows:
            self.finish_row()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"img", "a"}:
            super().handle_starttag(tag, attrs)
        if tag in {"script", "style"}:
            self.hidden_depth += 1
        elif not self.hidden_depth:
            if tag == "table":
                self.table_depth += 1
                self.append_part("\n")
            elif tag == "tr":
                if self.rows and self.rows[-1][0] == self.table_depth:
                    self.finish_row()  # HTML permits omitted row end tags.
                self.append_part("\n")
                if len(self.rows) < self.MAX_BUFFERED_ROWS:
                    self.rows.append((self.table_depth, []))
            elif tag in {"td", "th"}:
                values = dict(attrs)
                if not self.rows:
                    self.rows.append((self.table_depth, []))
                spans = ""
                for attribute, label in (("colspan", "columns"), ("rowspan", "rows")):
                    value = (values.get(attribute) or "").strip()
                    if len(value) <= 4 and value.isdecimal() and int(value) > 1:
                        spans += f" [{int(value)} {label}]"
                if self.rows[-1][0] == self.table_depth:
                    self.rows[-1][1].append(([], spans))
                else:
                    # Deeply nested markup falls back to streamed separators,
                    # avoiding repeated copying at every nesting level.
                    self.append_part(" |" + spans + " ")
            elif tag in self.BLOCKS:
                self.append_part("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self.hidden_depth = max(0, self.hidden_depth - 1)
        elif not self.hidden_depth:
            if tag == "tr":
                if self.rows and self.rows[-1][0] == self.table_depth:
                    self.finish_row()
                else:
                    self.append_part("\n")
            elif tag == "table":
                while self.rows and self.rows[-1][0] >= self.table_depth:
                    self.finish_row()
                self.table_depth = max(0, self.table_depth - 1)
                self.append_part("\n")
            elif tag in self.BLOCKS:
                self.append_part("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden_depth:
            self.append_part(data)


def extract_html_details(value: str, *, check=None, media_only: bool = False) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    parser = MediaExtractor(check=check) if media_only else TextExtractor()
    if check is None:
        parser.feed(value)
    elif media_only:
        # One input avoids repeatedly buffering/reparsing a very large tag.
        # Event checkpoints cannot interrupt one parser/regex call mid-tag.
        check()
        parser.feed(value)
    else:
        for start in range(0, len(value), 16384):
            check()
            parser.feed(value[start:start + 16384])
        check()
    parser.close()
    if check is not None:
        check()
    text = ""
    if not media_only:
        lines = (" ".join(line.split()) for line in html.unescape("".join(parser.parts)).splitlines())
        text = "\n".join(line for line in lines if line)
    return (text,
            tuple(dict.fromkeys(parser.images)), tuple(dict.fromkeys(parser.links)))


@byte_lru_cache(maxsize=128, max_bytes=HTML_CACHE_BYTES)
def html_details(value: str, *, media_only: bool = False) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    transport = source_transport.current() if media_only and len(value) >= 32768 else None
    return extract_html_details(value, media_only=media_only, check=transport.check if transport else None)


def search_body_text(value: str) -> str:
    # Search scans must not evict reader caches or repopulate them after quit.
    return extract_html_details(value)[0]


def reader_body_text(value: str, check) -> str:
    return extract_html_details(value, check=check)[0]


def html_to_text(value: str) -> str:
    return html_details(value)[0]


def html_images(value: str) -> tuple[str, ...]:
    found, details = html_details.cache_lookup(value)
    return (details if found else html_details(value, media_only=True))[1]


def html_links(value: str) -> tuple[str, ...]:
    found, details = html_details.cache_lookup(value)
    return (details if found else html_details(value, media_only=True))[2]


LOCAL_MEDIA_KINDS = (None, "", "local", "json")


def _item_image_url(item: dict[str, str], value: str) -> str:
    if item.get("_kind") in LOCAL_MEDIA_KINDS:
        return value  # Explicit local/JSON media retains local-file support.
    if not isinstance(value, str):
        return ""
    if value.startswith("poster:"):
        video = rss_sources.image_url(item.get("video", ""))
        return value if video and value == "poster:" + video else ""
    return rss_sources.image_url(value)


def item_images(item: dict[str, str]) -> list[str]:
    try:
        images = json.loads(item.get("images", "[]"))
    except json.JSONDecodeError:
        images = []
    if not isinstance(images, list):
        images = []
    values = [str(value) for value in images if value]
    if image := item.get("image"):
        values.insert(0, image)
    return list(dict.fromkeys(valid for value in values if (valid := _item_image_url(item, value))))


def media_index(item: dict[str, str]) -> int:
    return min(max(0, int(item.get("_media_index", "0"))), max(0, len(item_images(item)) - 1))


def current_media_url(item: dict[str, str]) -> str:
    images = item_images(item)
    return images[media_index(item)] if images else ""


def media_label(item: dict[str, str]) -> str:
    images = item_images(item)
    labels = ["VIDEO"] if item.get("video") else []
    if len(images) > 1:
        labels.append(f"GALLERY {media_index(item) + 1}/{len(images)}")
    elif images and not labels:
        labels.append("IMAGE")
    return " · ".join(labels)


class MediaControl(NamedTuple):
    label: str
    key: int | None = None
    enabled: bool = True


def media_controls(item: dict[str, str], *, expanded: bool = False, can_expand: bool = True) -> tuple[MediaControl, ...]:
    """One shared ordering for the reader's labels, styles and mouse targets."""
    images = item_images(item)
    controls = [MediaControl('[Play v]', ord('v'))] if item.get('video') else []
    if len(images) > 1:
        index = media_index(item)
        controls.extend((MediaControl('[Prev]', ord('['), index > 0),
                         MediaControl(f'{index + 1}/{len(images)}'),
                         MediaControl('[Next]', ord(']'), index + 1 < len(images))))
    elif images and not controls:
        controls.append(MediaControl('IMAGE'))
    if images:
        controls.append(MediaControl('[Fit e]' if expanded else '[Expand e]', ord('e'), can_expand))
    return tuple(controls)


def media_control_spans(item: dict[str, str], width: int, *, expanded: bool = False,
                        can_expand: bool = True) -> tuple[tuple[int, MediaControl], ...]:
    spans, left = [], 0
    for control in media_controls(item, expanded=expanded, can_expand=can_expand):
        # Never expose a clipped button as an active mouse target.
        if left + len(control.label) > width:
            break
        spans.append((left, control))
        left += len(control.label) + 1
    return tuple(spans)


def item_status_icons(item: dict[str, str]) -> str:
    if item.get("_kind") == "health":
        return ""
    read = "·" if item.get("_read") == "1" else "●"
    saved = "★" if item.get("_saved") == "1" else " "
    media = "▶" if item.get("video") else ("▣" if item_images(item) else " ")
    return read + saved + media


def enrich_media(item: dict[str, str], *, fallback_image: str = "") -> None:
    remote = item.get("_kind") not in LOCAL_MEDIA_KINDS
    if remote and item.get("video"):
        item["video"] = rss_sources.image_url(item["video"])
    body_images = html_images(item_body(item))
    if remote:
        # Markup never creates local-file permission or synthetic poster jobs.
        body_images = [valid for value in body_images if (valid := rss_sources.image_url(value))]
        fallback_image = rss_sources.image_url(fallback_image)
    images = list(dict.fromkeys([*item_images(item), *body_images]))
    if not images and fallback_image:
        images = [fallback_image]
    if images:
        item["images"] = json.dumps(images)
        item["image"] = images[0]
    elif remote:
        item.pop("image", None)
        item.pop("images", None)
    if not item.get("video"):
        item["video"] = next(
            (valid for link in html_links(item_body(item))
             if (valid := rss_sources.image_url(link)) and urllib.parse.urlparse(valid).netloc == "v.redd.it"),
            "",
        )
    if item.get("video") and not images:
        item["image"] = f"poster:{item['video']}"


def clean_reddit_body(value: str) -> str:
    start, end = "<!-- SC_OFF -->", "<!-- SC_ON -->"
    if start in value and end in value:
        return value.split(start, 1)[1].split(end, 1)[0]
    return value


@byte_lru_cache(maxsize=4096, max_bytes=METADATA_CACHE_BYTES)
def timestamp_seconds(value: str) -> float | None:
    return date_rules.seconds(value)


def _relative_age(elapsed: float) -> str:
    elapsed = max(0, int(elapsed))
    if elapsed < 60:
        return "now"
    if elapsed < 3600:
        return f"{elapsed // 60}m"
    if elapsed < 86400:
        return f"{elapsed // 3600}h"
    return f"{elapsed // 86400}d"


def relative_timestamp(value: str, now: datetime | None = None) -> str:
    if not value:
        return ""
    timestamp = timestamp_seconds(value)
    if timestamp is None:
        return value
    current = now.replace(tzinfo=timezone.utc) if now and now.tzinfo is None else now
    if date_rules.day_only(value):
        return date_rules.day_age(value,current.timestamp() if current else time.time())
    return _relative_age((current.timestamp() if current else time.time()) - timestamp)


def story_url(item: dict[str, str]) -> str:
    if item.get("_kind") not in {None, "", "feed", "model", "release-note"}:
        return ""
    reference = item.get("_body_ref")
    if isinstance(reference, BodyReference):
        return reference.story_url
    url = item.get("url", "")
    platform = story_urls.platform(url)
    if platform:
        for link in html_links(item_body(item)):
            candidate = story_urls.parts(link)
            if candidate is None:
                continue
            candidate_host = candidate.hostname
            if not (candidate_host == platform or candidate_host.endswith("." + platform)):
                url = link
                break
    return story_urls.canonical(url, kind=item.get('_kind', ''), release_scope=item.get('_release_scope', ''))


def deduplicate_items(items: list[dict[str, str]]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    positions: dict[str, int] = {}
    groups: dict[int, list[dict[str, str]]] = {}
    for item in items:
        canonical = story_url(item)
        key = story_keys.group_key(item, canonical)
        if not key or key not in positions:
            if key:
                positions[key] = len(result)
            result.append(item)
            continue
        index = positions[key]
        members = groups.get(index)
        if members is None:
            current = result[index]
            grouped = current.get("_group_items")
            members = list(grouped) if isinstance(grouped, list) else [current]
            group = dict(current)
            group["_group_items"] = members  # type: ignore[assignment]
            result[index] = group
            groups[index] = members
        members.append(item)
    # Build aggregate metadata once, rather than copying/serializing the full
    # group again for every duplicate. Keep complete membership and the exact
    # original URL of the leading displayed record, never open a derived key.
    for index, members in groups.items():
        group = result[index]
        group["_dedupe_count"] = str(len(members))
        group["_source_links"] = json.dumps(
            [{"source": member.get("source", ""), "url": member.get("url", "")} for member in members]
        )
        group["source"] = " + ".join(dict.fromkeys(member.get("source", "") for member in members if member.get("source")))
        group["_read"] = "1" if all(member.get("_read") == "1" for member in members) else "0"
        group["_saved"] = "1" if any(member.get("_saved") == "1" for member in members) else "0"
        for field in ("_reddit_id", "image", "images", "video"):
            if not group.get(field):
                group[field] = next((member.get(field, "") for member in members if member.get(field)), "")
        result[index] = group
    return result


@byte_lru_cache(maxsize=128, max_bytes=METADATA_CACHE_BYTES)
def filter_values(value: str) -> tuple[str, ...]:
    values = json.loads(value or "[]")
    return tuple(term.strip().casefold() for term in values)


def normalized_author(value: str) -> str:
    return value.strip().casefold().removeprefix("/u/").removeprefix("u/")


def filter_reason(source: dict[str, str], item: dict[str, str]) -> str:
    title_terms, authors, category_terms = (filter_values(source.get(field, "")) for field in FILTER_FIELDS)
    if not (title_terms or authors or category_terms):
        return content_filters.item_reason(source, item)
    title = item.get("title", "").casefold()
    for term in title_terms:
        if term in title:
            return f"Title contains {term!r}"
    author = normalized_author(item.get("author") or item.get("sender", ""))
    for term in authors:
        if author and normalized_author(term) == author:
            return f"Author matches {term!r}"
    try:
        categories = json.loads(item.get("categories", "[]"))
    except (TypeError, ValueError):
        categories = []
    categories = {value.strip().casefold() for value in categories if isinstance(value, str)} if isinstance(categories, list) else set()
    for term in category_terms:
        if term in categories:
            return f"Category matches {term!r}"
    return content_filters.item_reason(source, item)


def apply_source_filters(source: dict[str, str]) -> None:
    count = 0
    for item in source.get("_items", []):
        reason = filter_reason(source, item)
        if reason:
            item["_filter_reason"] = reason
            count += item.get("_saved") != "1" and item.get("_hidden") != "1"
        else:
            item.pop("_filter_reason", None)
    source["_filtered_count"] = str(count)


def item_visible(item: dict[str, str], include_filtered: bool = False) -> bool:
    return item.get("_hidden") != "1" and (
        include_filtered or not item.get("_filter_reason") or item.get("_saved") == "1"
    )
