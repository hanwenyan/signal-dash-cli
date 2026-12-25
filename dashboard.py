#!/usr/bin/env python3
"""Small Ghostty dashboard spike. No Python packages required."""

from __future__ import annotations

import argparse
import base64
from collections import OrderedDict
from collections.abc import Callable
from contextlib import ExitStack
import curses
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import fcntl
import gzip
import hashlib
import html
from html.parser import HTMLParser
import io
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import sqlite3
import ssl
import struct
import subprocess
import sys
import tempfile
import termios
import textwrap
import threading
import time
import tomllib
from typing import NamedTuple
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET

import archive_search
import brief
import author_mutes
from author_panel import AuthorPanel
from hide_undo import HideUndo
from restart_notice import RestartNotice
from cache_lease import CacheBusy, CacheLease
from cache_snapshot import PreparedItems, PreparedRow
import feed_sources
import feed_fallback
import finance_sources
import financial_signals
import financial_observations
import financial_articles
import model_signals
import flag_writes
import cache_jobs
import ui_writes
import hn_recovery
import queue_store
import queue_search
import metadata_pages
import refresh_schedule
import refresh_batches
import cache_backend
import cache_projection
import feed_identity
import feed_versions
import date_rules
from refresh_errors import cache_error_message
import rss_sources
import source_audit
import source_groups
import story_keys
import story_urls
import cell_text
import source_transport
import http_client
from http_client import SourceNotModified, http_user_agent, safe_http_validator, http_response_metadata, validate_public_http_url
from image_previews import PreviewCache, PreviewProcesses, PreviewJob, MAX_CACHE_BYTES as IMAGE_CACHE_BYTES, MAX_REQUEST_BYTES, prepare_preview, prepare_local_video_poster, png_dimensions, thumbnail_url, check_preview_cancelled
from content_cache import byte_lru_cache
from item_store import BodyReference, BodyStore, body_digest, item_body, item_body_key
import reader_work
import read_priority
import content_filters
from terminal_input import InputReader, MouseEvent, parse_sgr_mouse
from terminal_video import MAX_RASTER_WIDTH, MAX_RASTER_HEIGHT, VideoOutputError, VideoOutputStalled, run_video

DEFAULT_FEED = "https://www.reddit.com/r/accelerate/.rss"


def default_config(directory: Path) -> Path:
    local = directory / "dashboard.local.toml"
    return local if local.exists() else directory / "dashboard.toml"


DEFAULT_CONFIG = default_config(Path(__file__).parent)
DEFAULT_CACHE = Path(__file__).with_name("dashboard.sqlite3")
_reddit_token: tuple[str, float] | None = None
_source_prepare_lock = threading.Lock()
INLINE_IMAGE_COLS = 52
INLINE_IMAGE_ROWS = 16
READER_ACTIONS = (("open", "[ OPEN ORIGINAL ]"), ("copy", "[ COPY LINK ]"))
MAX_RESPONSE_BYTES = http_client.MAX_RESPONSE_BYTES
MAX_COMMENTS_CACHED = 12
MAX_COMMENTS_PENDING = 2
MAX_IMAGES_CACHED = 8
MAX_IMAGES_PREFETCHED = 3
MAX_SOURCE_PENDING = 3
MAX_SOURCE_RESULTS_PER_TURN = 1
SOURCE_PREPARE_BURST_SECONDS = .002
SOURCE_PREPARE_PAUSE_SECONDS = .001
MAX_SESSION_ERRORS = 128
MAX_ERROR_LENGTH = 1024
HTML_CACHE_BYTES = 4 * 1024 * 1024
PREVIEW_CACHE_BYTES = 8 * 1024 * 1024
COMMENT_LAYOUT_CACHE_BYTES = 2 * 1024 * 1024
METADATA_CACHE_BYTES = 512 * 1024
DEFAULT_REFRESH_SECONDS = 6 * 3600
RSS_HISTORY_DAYS = 30
MAX_RSS_HISTORY_ITEMS = 500
TODAY_SECONDS = 24 * 60 * 60
# Bump when source parsing changes so cached HTTP validators cannot preserve
# content produced by an older parser. No response bodies are stored.
SOURCE_PARSER_VERSION = "3"
# Derived metadata can be rebuilt without altering original JSON or item state.
# Bump when media extraction or canonical story URL semantics change.
ITEM_SUMMARY_VERSION = 2
HTTP_FULL_REFRESH_SECONDS = 24 * 60 * 60
HTTP_STATE_FIELDS = ("request_key", "etag", "last_modified", "content_at", "cache_available", "feed_digest", "date_available", "finance_articles")
VIRTUAL_VIEWS = (("today", "Today"), ("unread", "Unread"), ("saved", "Saved"),
                 ("media", "Media"), ("mail", "Mail"), ("health", "Source health"))
FILTER_FIELDS = ("exclude_title_terms", "exclude_authors", "exclude_categories")
UNREAD_DAYS = 30  # Default for unread_days: older unread posts are marked read.
HISTORY_SOURCE_TYPES = {"rss", "index", "huggingface", "sec"}
REMOTE_SOURCE_TYPES = HISTORY_SOURCE_TYPES | {"gmail"}


class MediaPane(NamedTuple):
    left: int
    top: int
    terminal_cols: int
    terminal_rows: int
    width_px: int
    height_px: int
    display_cols: int
    display_rows: int


class WorkResult(NamedTuple):
    key: tuple[str, str]
    value: object | None
    error: str


class SourceRefresh(NamedTuple):
    # None is an HTTP 304 or a validated identical feed/index selection,
    # never an empty source snapshot. feed_digest distinguishes the latter.
    items: list[dict[str, str]] | PreparedItems | None
    request_key: str = ""
    etag: str = ""
    last_modified: str = ""
    # Track fetch identity even when the response has no reusable validators.
    attempt_key: str = ""
    feed_digest: str = ""
    finance_articles: str = ""


class BackgroundWorker:
    """Nonblocking cancellation; resource owners may opt into full lifetime.

    Non-daemon workers must be closed by their caller. They then finish normal
    job/owner cleanup before interpreter finalizers, without a UI-thread join.
    """
    def __init__(
        self,
        concurrency: int = 1,
        on_close: Callable[[], object] | None = None,
        max_pending: int | None = None,
        *,
        daemon: bool = True,
    ) -> None:
        if not 1 <= concurrency <= 4:
            raise ValueError("worker concurrency must be between 1 and 4")
        if max_pending is not None and (type(max_pending) is not int or max_pending < concurrency):
            raise ValueError("worker pending limit must be an integer at least its concurrency")
        self.requests: queue.Queue[tuple[tuple[str, str], Callable[..., object], tuple[object, ...]] | None] = queue.Queue()
        self.results: queue.SimpleQueue[WorkResult] = queue.SimpleQueue()
        self.pending: set[tuple[str, str]] = set()
        self.closed = False
        self.max_pending = max_pending
        self._on_close = on_close
        self._remaining = concurrency
        self._lock = threading.Lock()
        self._source_transport = source_transport.SourceTransport()
        self.threads = [
            threading.Thread(target=self._run, daemon=daemon, name=f"dashboard-io-{index}")
            for index in range(concurrency)
        ]
        try:
            for thread in self.threads:
                thread.start()
        except BaseException:
            # A constructor that cannot finish never hands an owner to its
            # caller. Signal every planned thread, including a start interrupted
            # just before it returned; an in-progress start can still reach get().
            started = sum(thread.ident is not None for thread in self.threads)
            with self._lock:
                self._remaining = started
            self.close()
            if not started and self._on_close:
                self._on_close()
            raise

    def submit(
        self, key: tuple[str, str], function: Callable[..., object], *args: object, replace_queued: bool = False
    ) -> bool:
        if self.closed or key in self.pending:
            return False
        if self.max_pending is not None and len(self.pending) >= self.max_pending:
            if not replace_queued:
                return False
            try:
                obsolete = self.requests.get_nowait()
            except queue.Empty:
                # Active/completed work cannot be cancelled; poll it first.
                return False
            if obsolete is None:
                self.requests.put(None)
                return False
            self.pending.discard(obsolete[0])
        self.pending.add(key)
        self.requests.put((key, function, args))
        return True

    def poll(self, limit: int | None = None) -> list[WorkResult]:
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError("worker poll limit must be a nonnegative integer or None")
        completed: list[WorkResult] = []
        while limit is None or len(completed) < limit:
            try:
                result = self.results.get_nowait()
            except queue.Empty:
                break
            self.pending.discard(result.key)
            completed.append(result)
        return completed

    def close(self) -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = True
            while True:
                try:
                    self.results.get_nowait()
                except queue.Empty:
                    break
        while True:
            try:
                self.requests.get_nowait()
            except queue.Empty:
                break
        try:
            self._source_transport.close()
        finally:
            self.pending.clear()
            for _ in self.threads:
                self.requests.put(None)

    def _run(self) -> None:
        try:
            while request := self.requests.get():
                key, function, args = request
                try:
                    with self._source_transport.activate():
                        value, error = function(*args), ""
                except Exception as exc:
                    value, error = None, f"{type(exc).__name__}: {exc}"
                with self._lock:
                    if not self.closed:
                        self.results.put(WorkResult(key, value, error))
                # The queue owns the result until poll(); an idle thread must
                # not retain the previous payload, callable, or task arguments.
                del request, key, function, args, value, error
        finally:
            with self._lock:
                self._remaining -= 1
                last = self._remaining == 0
            if last and self._on_close:
                self._on_close()


def remember_error(errors: OrderedDict[str, str], identity: str, error: str) -> None:
    errors[identity] = error if len(error) <= MAX_ERROR_LENGTH else error[: MAX_ERROR_LENGTH - 1] + "…"
    errors.move_to_end(identity)
    while len(errors) > MAX_SESSION_ERRORS:
        errors.popitem(last=False)


def refresh_interval(source: dict[str, str]) -> float:
    if "refresh_minutes" not in source:
        return DEFAULT_REFRESH_SECONDS
    try:
        minutes = float(source["refresh_minutes"])
        if 1 <= minutes <= 1440:
            return minutes * 60
    except (ValueError, TypeError):
        pass
    raise ValueError(f"source {source['id']} refresh_minutes must be between 1 and 1440")


class RefreshSchedule(refresh_schedule.RefreshSchedule):
    def __init__(self, sources: list[dict[str, str]], now: float | None = None, *, fetch=None, batch=None) -> None:
        wall_time = time.time()
        def initial_delay(source):
            try:
                key = source_request_key(source)
                delay = collection_delay(source, key, wall_time)
                if source.get('_attempt_key') == key and source.get('_error'):
                    self.failures[source['id']] = max(1, min(7, int(source.get('_failures') or 1)))
                    if delay:
                        source['_retry_at'] = str(wall_time + delay)
                return delay
            except (TypeError, ValueError):
                return 0  # Give invalid source settings a readable failure.

        super().__init__(sources, fetch=fetch or refresh_prepared_source, interval=refresh_interval,
                         remote_types=REMOTE_SOURCE_TYPES, http_fields=HTTP_STATE_FIELDS, now=now, batch=batch,
                         initial_delay=initial_delay)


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


def image_prefetch_urls(
    items: list[dict[str, str]], start: int, excluded: set[str], limit: int
) -> list[str]:
    # Keep the interest window independent of cache hits / free worker slots.
    # Otherwise a backfilled gallery job is cancelled by keep() on the next
    # frame. Current image wins, then its immediate neighbours, then next posts.
    nearby = items[start : start + MAX_IMAGES_PREFETCHED]
    if not nearby or limit <= 0:
        return []
    images = item_images(nearby[0])
    index = media_index(nearby[0])
    candidates = [current_media_url(nearby[0])]
    if index + 1 < len(images):
        candidates.append(images[index + 1])
    if index:
        candidates.append(images[index - 1])
    candidates.extend(current_media_url(item) for item in nearby[1:])
    wanted = list(dict.fromkeys(url for url in candidates if url))[:MAX_IMAGES_PREFETCHED]
    return [url for url in wanted if url not in excluded][:limit]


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


def source_health_status(source: dict[str, str], now: float | None = None) -> str:
    if source_groups.paused(source):
        return "PAUSED"
    if source.get("_refreshing"):
        return "UPDATING"
    if source.get("_refresh_queued"):
        return "QUEUED"
    if source.get("_error"):
        return "ERROR"
    if source.get("type") in {"local", "json"}:
        return "LOCAL"
    try:
        last_success = float(source.get("_refreshed_at") or 0)
    except (TypeError, ValueError, OverflowError):
        return "UNKNOWN"
    if not last_success:
        return "NEVER"
    current = time.time() if now is None else now
    # NaN fails the ordered comparison too. A corrupt timestamp or clock
    # rollback must not crash drawing or claim that collection is healthy.
    if not 0 < last_success <= current:
        return "UNKNOWN"
    if current - last_success > 3 * refresh_interval(source):
        return "OVERDUE"
    return "OK"


STALLED_DAYS = 3


def stalled_days(source: dict[str, str], now: float | None = None) -> int:
    """Whole days a failing source has gone without a successful refresh.

    Zero below STALLED_DAYS: a short outage usually clears itself. Longer ones
    here have meant a redesigned page or a closed feed, which retries never fix.
    """
    if not source.get("_error") or source_groups.paused(source):
        return 0
    try:
        days = int(((time.time() if now is None else now) - float(source.get("_refreshed_at") or "nan")) // 86400)
    except (TypeError, ValueError, OverflowError):
        return 0
    return days if days >= STALLED_DAYS else 0


def warning_label(sources: list[dict[str, str]], width: int) -> str:
    """Count unhealthy sources and name the one that has been silent longest."""
    active = [source for source in sources if source.get("type") != "combined" and not source_groups.paused(source)]
    warnings = sum(bool(source.get("_error")) or source_health_status(source) in {"OVERDUE", "NEVER", "UNKNOWN"}
                   for source in active)
    if not warnings:
        return ""
    label = f"{warnings} source warning{'s' if warnings != 1 else ''}"
    worst = max(active, key=stalled_days)
    if width >= 120 and (days := stalled_days(worst)):
        label += f" ({cell_text.clip(worst['title'], 24)} silent {days}d)"
    return label + " · i Health"


def health_age(value: str, now: float) -> str:
    """Publication age, not fetch health or an assumed publication schedule."""
    if not value:
        return "no date"
    try:
        timestamp = float(value)
        datetime.fromtimestamp(timestamp, timezone.utc)  # Validate range without local-time lookups.
    except (TypeError, ValueError, OverflowError, OSError):
        return "invalid"
    if timestamp > now:
        return "future"
    return _relative_age(now - timestamp)


def health_timestamp(value: str, now: float) -> str:
    age = health_age(value, now)
    if age == "no date":
        return "not recorded"
    if age == "invalid":
        return "invalid timestamp"
    if age == "now":
        return "just now"  # No local-calendar rendering is needed for this label.
    try:
        seconds = float(value)
        # Use this timestamp's own local offset, including historic DST. Calling
        # astimezone repeatedly during every health rebuild is costly on macOS.
        local = time.localtime(seconds)
        timestamp = datetime.fromtimestamp(seconds, timezone(timedelta(seconds=local.tm_gmtoff)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "invalid timestamp"
    if age == "future":
        return f"{timestamp.isoformat(timespec='minutes')} (ahead of current clock)"
    return f"{age} ago ({timestamp.isoformat(timespec='minutes')})"


def source_window_lines(source: dict[str, str], now: float) -> list[str]:
    """Describe supplied snapshot dates, never infer a complete timeline."""
    count = source.get('_dated_count', '')
    if not count or source.get('_date_notice'):
        return ['Supplied date window: not recorded']
    invalid = ['Supplied date window: invalid metadata; r reloads this source.']
    try:
        dated, total = int(count), int(source.get('_item_count', ''))
    except (TypeError, ValueError):
        return invalid
    if not 0 <= dated <= total:
        return invalid
    lines = [f'Dated items (last fetch): {dated}/{total}']
    if not dated:
        return lines
    oldest = health_timestamp(source.get('_oldest_at', ''), now)
    if oldest in {'not recorded', 'invalid timestamp'}:
        return invalid
    published = source.get('_oldest_published', '')
    if date_rules.day_only(published) and timestamp_seconds(published) is not None:
        oldest = f'{published}; no time supplied'
    lines.append(f'Oldest supplied date (last fetch): {oldest}')
    return lines


def source_health_item(source: dict[str, str], now: float) -> dict[str, str]:
    state = source_health_status(source, now)
    newest = source.get("_newest_at", "")
    published = source.get("_newest_published", "")
    if not newest and not source.get("_item_count"):
        rows = source.get("_items", [])
        published = rows.store.newest_publication(source['id']) if isinstance(rows, queue_store.QueueRows) else max(
            (item.get("published", "") for item in rows),
            key=lambda value: timestamp_seconds(value) if timestamp_seconds(value) is not None else float('-inf'), default='')
        stamp = timestamp_seconds(published)
        newest_label = health_timestamp(str(stamp), now) if stamp is not None else "not reported"
        newest_age = health_age(str(stamp), now) if stamp is not None else "no date"
        cached = stamp is not None
    else:
        newest_label = health_timestamp(newest, now) if newest else "not reported by last fetch"
        newest_age = health_age(newest, now) if newest else "empty" if source.get("_item_count") == "0" else "no date"
        cached = False
    if date_rules.day_only(published) and timestamp_seconds(published) is not None:
        today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
        newest_age = 'future' if published > today else date_rules.day_age(published, now)
        newest_label = f"{newest_age} (publisher day: {published}; no time supplied)"
    if cached:
        newest_label += " (cached; last fetch unknown)"
        newest_age = f"cache {newest_age}"
    if source.get('_date_notice'):
        newest_label, newest_age = 'unknown until a full refresh', 'unknown'
    newest_kind = {"huggingface": "Newest repository created", "sec": "Newest filing accepted / filed"}.get(source.get("type"), "Newest published post")
    model_catalogue = source.get('type') == 'index' and source.get('provider') == 'minimax-models'
    if model_catalogue:
        newest_kind = 'Newest supplied release day'
    lines = [
        f"Status: {state}",
        f"Last successful refresh: {health_timestamp(source.get('_refreshed_at', ''), now)}",
        f"Last attempt: {health_timestamp(source.get('_checked_at', ''), now)}",
        *([f"Not updating for {days} days."] if (days := stalled_days(source, now)) else []),
        *(["Reddit ended its public RSS feeds in November 2026. Set paused = true for this source in your config to stop retries; cached posts stay readable."]
          if source.get("_error") and source.get("type") == "rss" and story_urls.platform(source.get("url", "")) == "reddit.com"
          else ["Retrying is unlikely to help: the publisher probably changed or closed this page."] if days else []),
        f"{newest_kind} (last fetch): {newest_label}",
        f"Items in last fetch: {source.get('_item_count') or 'not recorded'}",
        *source_window_lines(source, now),
        f"Cached posts (excluding hidden): {len(source.get('_items', []))}",
        f"Filtered posts: {source.get('_filtered_count', '0')} (saved posts stay visible)",
    ]
    article_checks = financial_articles.health(source, now)
    if article_checks:
        lines.insert(1, article_checks[0])
    if not source_groups.overview_enabled(source):
        lines.append('Today / Unread: excluded; open this source to browse.')
    if source_groups.paused(source):
        lines.append('Paused: no feed refreshes. Cached posts and Saved remain available. Set paused = false in your config and restart to resume.')
    if content_filters.enabled(source):
        lines.append('Balanced noise hints: supplied categories and headline patterns only, not quality or relevance judgments. Technical/release/financial evidence wins; unknown posts remain visible. f shows matches; Saved bypasses these rules.')
    if model_catalogue:
        lines.insert(4, 'Month-only notices remain undated; the newest supplied day excludes them.')
    if state == "UNKNOWN":
        lines.insert(1, "Refresh time is invalid or ahead of the current clock. Cached posts remain readable; check the clock, then r retries this source.")
    for field in FILTER_FIELDS:
        if values := filter_values(source.get(field, "")):
            lines.append(f"{field.replace('_', ' ').capitalize()}: {', '.join(values)}")
    if source.get("_error"):
        lines.extend(["", f"Last error: {source['_error']}"])
    if source.get("_error_not_saved"):
        lines.append("Failure status is held in this session because the cache could not save it. Check cache storage and permissions.")
    if source.get("_date_notice"):
        lines.extend(["", source['_date_notice']])
    if source.get("_cache_journal"):
        lines.extend(["", f"Cache journal: {source['_cache_journal'].upper()} · SQLite {source.get('_cache_sqlite', sqlite3.sqlite_version)}"])
        if source.get("_cache_notice"):
            lines.append(source['_cache_notice'])
    if source.get("_refreshing"):
        lines.append("Refresh queued or running; cached posts remain readable.")
    if source.get("_refresh_queued"):
        lines.append("Manual full refresh is waiting for a source slot or the current request; cached posts remain readable.")
    elif not source.get("_refreshing") and source.get("_retry_at"):
        delay = max(0, int(float(source["_retry_at"]) - now))
        lines.append(f"Next attempt: in {delay // 60}m {delay % 60}s")
    if source.get("type") in {"local", "json"}:
        lines.append("Local source: use r to reload; no periodic network polling.")
    else:
        lines.extend([f"Normal refresh interval: {int(refresh_interval(source) // 60)}m", "A quiet feed is not a fetch failure. Healthy fetching does not guarantee full topic coverage."])
    if source.get("type") == "huggingface":
        lines.append("Repository creation is not a release date; API-only models and newly public older repositories can be missed.")
    elif source.get("type") == "index":
        if source.get('provider') == 'claude-product':
            lines.append('Official Claude product release notes, grouped by publisher day. Covers supplied app and workflow changes, not every API/CLI update or model release. No linked documentation or media is downloaded.')
        elif source.get('provider') in feed_sources.product_sources.RSS_PROVIDERS:
            lines.append('Official product changelog RSS; includes ChatGPT and Codex announcements, not every CLI build or model release. No linked documentation or media is downloaded.')
        else:
            lines.append("Official page index, not a stable RSS/API contract. Dates are only shown when supplied by the publisher.")
        if source.get('provider') == 'nvidia-results':
            lines.append('Four most recent quarterly-results catalogue entries. Fiscal periods/catalogue dates are not announcement dates; notices remain undated. No financial reports or media are downloaded.')
    elif source.get("type") == "sec":
        lines.append("SEC filing metadata only; company report forms and their amendments are included, not routine ownership filings. This does not establish AI relevance or cover private-company funding.")
    if article_checks:
        lines.extend(['', *article_checks[1]])
    lines.extend(["", "Newest is the age of the item's supplied date, not the time since refresh.",
                  "Paused sources cannot refresh; edit paused = false and restart. i returns to the previous view."
                  if source_groups.paused(source) else "r retries only this source. i returns to the previous view."])
    return {
        "source": source["title"], "title": f"{state} · {source['title']}",
        "body": html.escape("\n".join(lines)), "_kind": "health", "_health_source_id": source["id"],
        "_source_id": "__health__", "_item_id": source["id"], "_read": "1",
        "_health_age": newest_age,
    }


def view_items(
    view: str, sources: list[dict[str, object]], now: float | None = None, include_filtered: bool = False
) -> list[dict[str, str]]:
    if view == "health":
        return [source_health_item(source, time.time() if now is None else now) for source in sources if source.get("type") != "combined"]
    if view == brief.VIEW:
        now = time.time() if now is None else now
        earliest = now - brief.CONTEXT - brief.WINDOW
        rows = []
        dated, learned = [], []
        for source in source_groups.refresh_members({'type': 'combined', 'view': view}, sources):
            group = source_groups.group_key(source)
            for item in source.get('_items', ()):
                if not item_visible(item, include_filtered):
                    continue
                published = item.get('published', '')
                stamp = timestamp_seconds(published)
                claim = financial_signals.article_evidence(item)
                observed = claim.get('observed', 0) if claim else 0
                if stamp is not None and stamp > now:
                    continue
                if stamp is not None and stamp >= earliest:
                    bucket = dated
                elif group == 'ai labs & apis' and now - brief.WINDOW <= observed <= now:
                    bucket = learned
                else:
                    continue
                bucket.append(brief.Headline(len(rows), item.get('title', ''), item.get('url', ''),
                              item.get('_kind', ''), group, source['id'], stamp or 0,
                              date_rules.until(published, stamp) or 0, story_keys.group_key(item, story_url(item)),
                              claim['label'] if claim else '', observed))
                rows.append(item)
        ordered = sorted(dated, key=lambda row: -row.start)[:brief.CANDIDATE_LIMIT]
        ordered.extend(sorted(learned, key=lambda row: -row.observed)[:128])
        cards = brief.build(ordered, now)
        return [brief.annotate(dict(rows[card.lead.identity]), card) for card in brief.shortlist(cards)]
    cutoff = (time.time() if now is None else now) - TODAY_SECONDS
    items: list[dict[str, str]] = []
    for source in sources:
        if source.get("type") == "combined":
            continue
        if view in {'today', 'unread'} and not source_groups.overview_enabled(source):
            continue
        if (groups := source_groups.view_groups(view)) and source_groups.group_key(source) not in groups:
            continue
        for item in source.get("_items", []):
            if not isinstance(item, dict) or not item_visible(item, include_filtered):
                continue
            published = timestamp_seconds(str(item.get("published", "")))
            if view == 'today':
                recent = date_rules.in_today(str(item.get('published', '')), published, cutoff)
                demo_item = source.get('type') == 'json' and published is None
                if source.get('type') == 'local' or not (recent or demo_item):
                    continue
            if source_groups.is_unread_view(view) and item.get("_read") == "1":
                continue
            if view == "saved" and item.get("_saved") != "1":
                continue
            if view == "media" and not (item_images(item) or item.get("video")):
                continue
            if view == "mail" and source.get("type") != "gmail":
                continue
            if view == 'finance-updates' and source_groups.group_key(source) != 'business & finance':
                match = financial_signals.item_match(item)
                if not match:
                    continue
                item = {**item, '_finance_match': match}
            if view == 'ai-updates' and source_groups.group_key(source) != 'ai labs & apis':
                match = model_signals.headline_match(item.get('title', ''))
                if not match:
                    continue
                item = {**item, '_model_match': match}
            items.append(item)
    return deduplicate_items(sorted(items, key=lambda item: timestamp_seconds(item.get("published", "")) or 0, reverse=True))


def search_items(items: list[dict[str, str]], query: str, include_filtered: bool = False) -> list[dict[str, str]]:
    items = [item for item in items if item_visible(item, include_filtered)]
    terms = query.casefold().split()
    if not terms:
        return items
    matches = []
    for item in items:
        text = " ".join((item.get("title", ""), item.get("sender", ""), item.get("source", ""),
                         html_to_text(item_body(item)))).casefold()
        if all(term in text for term in terms):
            matches.append(item)
    return matches


class SearchResults:
    """One active query; navigation must not rescan every archived body."""

    def __init__(self) -> None:
        self.key: tuple | None = None
        self.items: list[dict[str, str]] = []

    def clear(self) -> None:
        self.key, self.items = None, []

    def search(self, items: list[dict[str, str]], query: str, include_filtered: bool = False) -> list[dict[str, str]]:
        if not query.strip():
            self.clear()
            return search_items(items, query, include_filtered)
        # Read flags do not alter body matching. Save/hide/filter changes do
        # alter visibility; fresh references invalidate after a source refresh.
        signature = tuple((id(row), row.get("title", ""), row.get("sender", ""), row.get("source", ""),
                           item_body_key(row), row.get("_body_ref"), row.get("_saved", ""),
                           row.get("_hidden", ""), row.get("_filter_reason", ""), row.get("url", ""),
                           row.get("_source_id", ""), row.get("_item_id", "")) for row in items)
        key = (query, include_filtered, signature)
        if self.key != key:
            self.items = search_items(items, query, include_filtered)
            self.key = key
        return self.items


class ArchiveSearch(archive_search.ArchiveSearch):
    def __init__(self) -> None:
        super().__init__(extract_text=search_body_text, visible=item_visible, worker_factory=BackgroundWorker)


def selected_item_index(items: list[dict[str, str]], previous: dict[str, str], *, hint: int | None = None,
                        ticket: queue_store.SelectionTicket | None = None) -> int | None:
    """Find the same cached item even when refresh changes its position or group representative."""
    if isinstance(items, queue_store.QueueRows):
        return items.find_index(previous, hint=hint, ticket=ticket)
    if isinstance(items, queue_search.MatchedRows):
        return items.find_index(previous)
    identity = (previous.get("_source_id"), previous.get("_item_id"))
    if all(identity):
        for index, item in enumerate(items):
            members = item.get("_group_items", [item])
            if any((member.get("_source_id"), member.get("_item_id")) == identity for member in members):
                return index
    if key := story_keys.group_key(previous, story_url(previous)):
        return next((index for index, item in enumerate(items) if story_keys.group_key(item, story_url(item)) == key), None)
    return None


def load_sources(path: Path) -> list[dict[str, str]]:
    data = tomllib.loads(path.read_text())
    sec_settings = data.get("sec", {})
    if not isinstance(sec_settings, dict) or not isinstance(sec_settings.get("contact", ""), str):
        raise ValueError("[sec].contact must be a string in your private configuration")
    configured = data.get("sources")
    if not isinstance(configured, list) or not configured:
        raise ValueError("dashboard.toml must contain at least one [[sources]] entry")
    sources: list[dict[str, str]] = []
    source_ids: set[str] = set()
    for index, value in enumerate(configured):
        if not isinstance(value, dict):
            raise ValueError("each source must be a TOML table")
        source = {str(key): str(item) for key, item in value.items()}
        if 'group' in value:
            source['group'] = source_groups.validate_group(value['group'])
        source.setdefault("id", f"source-{index + 1}")
        source.setdefault("title", source["id"])
        for field in FILTER_FIELDS:
            terms = value.get(field, [])
            if not isinstance(terms, list) or len(terms) > 100 or any(
                not isinstance(term, str) or not term.strip() or len(term) > 128 for term in terms
            ):
                raise ValueError(f"source {source['id']} {field} must be an array of up to 100 nonempty strings (max 128 characters each)")
            source[field] = json.dumps(terms)
        if source["id"] in source_ids:
            raise ValueError(f"duplicate source id: {source['id']}")
        source_ids.add(source["id"])
        if source.get("type") not in REMOTE_SOURCE_TYPES | {"local"}:
            raise ValueError(f"source {source['id']} must use type 'rss', 'index', 'huggingface', 'sec', 'gmail', or 'local'")
        retain_unread = value.get("retain_unread", source["type"] in HISTORY_SOURCE_TYPES)
        if not isinstance(retain_unread, bool):
            raise ValueError(f"source {source['id']} retain_unread must be a TOML boolean")
        if retain_unread and source["type"] not in HISTORY_SOURCE_TYPES:
            raise ValueError(f"source {source['id']} retain_unread is only supported for feed history")
        source["retain_unread"] = str(retain_unread)
        # An explicit retain_unread = true asked to keep posts until reviewed.
        history = source["type"] in HISTORY_SOURCE_TYPES
        unread_days = value.get("unread_days", UNREAD_DAYS if history and value.get("retain_unread") is not True else 0)
        if type(unread_days) is not int or not 0 <= unread_days <= 3650:
            raise ValueError(f"source {source['id']} unread_days must be a whole number from 0 to 3650 (0 keeps posts until read)")
        if unread_days and not history:
            raise ValueError(f"source {source['id']} unread_days is only supported for feed history")
        source["unread_days"] = str(unread_days)
        include_in_overview = value.get('include_in_overview', True)
        if not isinstance(include_in_overview, bool):
            raise ValueError(f"source {source['id']} include_in_overview must be a TOML boolean")
        source['include_in_overview'] = str(include_in_overview)
        for field in ('paused', 'curate'):
            if type(value.get(field, False)) is not bool:
                raise ValueError(f"source {source['id']} {field} must be a TOML boolean")
            if field in value:
                source[field] = str(value[field])
        if content_filters.enabled(source) and source['type'] not in HISTORY_SOURCE_TYPES:
            raise ValueError(f"source {source['id']} curate is only supported for feed history")
        if 'financial_articles' in value and type(value['financial_articles']) is not bool:
            raise ValueError(f"source {source['id']} financial_articles must be a TOML boolean")
        if source["type"] == "rss" and not source.get("url"):
            raise ValueError(f"RSS source {source['id']} requires a url")
        if source["type"] == "index":
            source["url"] = feed_sources.index_url(source.get("provider", ""))
        elif source["type"] == "huggingface":
            source["url"] = feed_sources.hub_url(source.get("author", ""), source.get("limit", "20"))
        elif source["type"] == "sec":
            # Attach private settings only to SEC sources, never other feeds.
            source["_sec_contact"] = sec_settings.get("contact", "")
            source["cik"] = finance_sources.normalized_cik(value.get("cik"))
            source["url"] = finance_sources.submissions_url(source["cik"])
            source["forms"] = json.dumps(finance_sources.form_types(value.get("forms", finance_sources.DEFAULT_FORMS)))
            source["limit"] = str(finance_sources.filing_limit(source.get("limit", "30")))
        refresh_interval(source)
        sources.append(source)
    return sources


def unread_day_limit(source: dict[str, str]) -> int:
    """Days before an unread post is marked read; ad-hoc sources have no limit."""
    return int(source.get("unread_days") or 0) if source["type"] in HISTORY_SOURCE_TYPES else 0


def expire_unread(connection: sqlite3.Connection, source_id: str, days: int, now: float) -> int:
    """Mark old unread posts read. The caller owns the transaction.

    Age is the publication date, because some feeds list their whole archive on
    every fetch. Undated posts age from when the feed last listed them. Saved
    and hidden posts are left alone; nothing is deleted here.
    """
    if days <= 0:
        return 0
    cursor = connection.execute(
        "UPDATE items SET read = 1 WHERE source_id = ? AND read = 0 AND saved = 0 AND hidden = 0 "
        "AND COALESCE(queue_time, updated_at) < ?", (source_id, now - days * TODAY_SECONDS))
    try:
        return cursor.rowcount
    finally:
        cursor.close()


def history_retains_unread(source: dict[str, str]) -> bool:
    return source["type"] in HISTORY_SOURCE_TYPES and source.get("retain_unread", "True") == "True"


def source_items(source: dict[str, str], fetch: Callable[[str], bytes] | None = None) -> list[dict[str, str]]:
    if source["type"] in HISTORY_SOURCE_TYPES:
        if source["type"] == "rss":
            items = load_feed(source["url"], fetch)
        else:
            def fetch_metadata(url: str) -> bytes:
                return fetch(url) if fetch else fetch_source_metadata(source, url)

            if source["type"] == "index":
                options = {'check': source_parse_check()} if (source['provider'] in feed_sources.product_sources.URLS
                           or source['provider'] in feed_sources.company_sources.URLS) else {}
                items = feed_sources.load_index(source["provider"], fetch_metadata, **options)
            elif source["type"] == "huggingface":
                items = feed_sources.load_models(source["author"], source.get("limit", "20"), fetch_metadata)
            else:
                items = finance_sources.load_filings(source["cik"], source.get("forms", finance_sources.DEFAULT_FORMS), source.get("limit", "30"), fetch_metadata)
        for item in items:
            item["source"] = source["title"]
        return items
    if source["type"] == "gmail":
        return load_gmail(source)
    if source["type"] == "json":
        return load_json(Path(source["path"]))
    return [
        {
            "source": source["title"],
            "title": source.get("item_title", "Local media"),
            "body": source.get("body", ""),
            "video": source.get("video", ""),
            "image": source.get("image", ""),
            "_kind": "local",
        }
    ]


def fetch_source_metadata(
    source: dict[str, str], url: str, headers: dict[str, str] | None = None,
    response_metadata: dict[str, str] | None = None,
) -> bytes:
    options: dict[str, object] = {"max_bytes": feed_sources.MAX_INDEX_BYTES}
    request_headers = dict(headers or {})
    if source["type"] == "sec":
        if url != finance_sources.submissions_url(source["cik"]):
            raise ValueError("SEC metadata requests must use the configured company endpoint")
        request_headers["User-Agent"] = finance_sources.sec_user_agent(source.get("_sec_contact", ""))
        options.update(max_bytes=finance_sources.MAX_SUBMISSION_BYTES, allow_redirects=False)
        finance_sources.REQUEST_GATE.wait()
    if request_headers:
        options["headers"] = request_headers
    if response_metadata is not None:
        options["response_metadata"] = response_metadata
    return fetch_url(url, **options)


def source_request_key(source: dict[str, str]) -> str:
    fields = {key: source.get(key, "") for key in ("type", "url", "provider", "author", "limit", "title")}
    fields.update(parser=SOURCE_PARSER_VERSION, user_agent=http_user_agent(), encoding="gzip")
    if financial_articles.enabled(source):
        fields['financial_articles'] = financial_signals.ARTICLE_VERSION
    if source["type"] == "rss":
        fields["rss_parser"] = rss_sources.PARSER_VERSION
        if feed_fallback.atom_url(source.get('url', '')):
            fields['rss_fallback'] = feed_fallback.VERSION
        if hn_recovery.options(source.get('url', '')) is not None:
            fields['hn_recovery'] = hn_recovery.VERSION
    if source["type"] == "index" and (version := feed_sources.INDEX_ARCHIVE_VERSIONS.get(source.get("provider", ""))):
        fields["api_archive"] = version
    if source['type'] == 'index' and source.get('provider') in feed_sources.product_sources.RSS_PROVIDERS:
        fields['rss_parser'] = rss_sources.PARSER_VERSION
    if source["type"] == "index" and source.get("provider") in feed_sources.PUBLICATION_PROVIDERS:
        fields["publication_parser"] = feed_sources.PUBLICATION_PARSER_VERSION
    if source["type"] == "sec":
        fields.update(cik=source["cik"], forms=source.get("forms", ""), sec_parser=finance_sources.PARSER_VERSION,
                      user_agent=finance_sources.sec_user_agent(source.get("_sec_contact", "")))
    elif source["type"] == "gmail":
        fields.update(query=source.get("query", ""), account=source.get("account", ""), max_items=source.get("max_items", ""))
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def refresh_source(source: dict[str, str], state: dict[str, str] | None = None, force: bool = False) -> SourceRefresh:
    if source_groups.paused(source):
        raise ValueError('Source is paused; cached posts retained. Set paused = false and restart to resume.')
    if source["type"] not in HISTORY_SOURCE_TYPES:
        return SourceRefresh(source_items(source), attempt_key=source_request_key(source) if source["type"] == "gmail" else "")
    state = state or {}
    key = source_request_key(source)
    composite = source["type"] == "index" and source.get("provider") in feed_sources.COMPOSITE_INDEX_PROVIDERS
    headers: dict[str, str] = {}
    try:
        age = time.time() - float(state.get("content_at") or 0)
    except ValueError:
        age = HTTP_FULL_REFRESH_SECONDS
    # The two article-enriched sources need their current candidate metadata
    # even when the feed is unchanged, so capped checks can advance on refresh.
    if not composite and not financial_articles.enabled(source) and not force and state.get("cache_available") == "1" and state.get("date_available", "1") == "1" and state.get("request_key") == key and 0 <= age < HTTP_FULL_REFRESH_SECONDS:
        if etag := safe_http_validator(state.get("etag", ""), "etag"):
            headers["If-None-Match"] = etag
        if modified := safe_http_validator(state.get("last_modified", ""), "last_modified"):
            headers["If-Modified-Since"] = modified
    if force or (state.get("content_at") and age >= HTTP_FULL_REFRESH_SECONDS):
        headers["Cache-Control"] = "no-cache"
    metadata: dict[str, str] = {}
    rss_requests = 0

    def fetch(url: str) -> bytes:
        nonlocal rss_requests
        if source["type"] == "rss":
            rss_requests += 1
            try:
                return fetch_url(url, headers=headers, max_bytes=MAX_RESPONSE_BYTES, response_metadata=metadata)
            except urllib.error.HTTPError as error:
                alternate = feed_fallback.atom_url(url) if url == source['url'] else ''
                if error.code != 404 or not alternate or rss_requests != 1:
                    raise
                # At most two requests, including the existing 304 recovery.
                # Representation validators must not cross RSS/Atom URLs.
                rss_requests += 1
                metadata.clear()
                alternate_headers = {'Cache-Control': 'no-cache'} if headers.get('Cache-Control') == 'no-cache' else {}
                try:
                    alternate_metadata={}
                    payload = fetch_url(alternate, headers=alternate_headers, max_bytes=MAX_RESPONSE_BYTES,
                                        response_metadata=alternate_metadata)
                except SourceNotModified:
                    raise ValueError('unexpected HTTP 304 on Atom fallback; keeping cached content') from None
                # Do not store an Atom ETag as the primary RSS validator.
                metadata['response_url']=alternate_metadata.get('response_url',alternate)
                return payload
        # A validator for either page cannot certify the two-index snapshot.
        # Fetch both unconditionally; the full merged digest can still avoid
        # unchanged imports. Do not leak a root ETag to its companion URL.
        return fetch_source_metadata(source, url, headers, {} if composite else metadata)

    # Keep source_items' two-argument injection contract. The feed parser reads
    # this request-local metadata only after fetch has returned the full body.
    fetch.response_metadata=metadata

    def load_items():
        nonlocal rss_requests
        try:
            return source_items(source, fetch)
        except (TimeoutError, urllib.error.URLError) as error:
            spec = hn_recovery.options(source.get('url', '')) if source['type'] == 'rss' else None
            if spec is None or rss_requests != 1 or not hn_recovery.recoverable(error):
                raise
            # One primary plus one recovery request, sharing the current
            # cancellable transport. Neither validators nor error bodies cross
            # origins; a 304-recovery retry cannot add a third request.
            rss_requests += 1
            metadata.clear()
            fallback_headers = {'Cache-Control': 'no-cache'} if headers.get('Cache-Control') == 'no-cache' else {}
            now = time.time()
            try:
                payload = fetch_url(hn_recovery.api_url(spec, now), headers=fallback_headers, max_bytes=MAX_RESPONSE_BYTES)
            except (SourceNotModified, urllib.error.HTTPError) as fallback_error:
                if isinstance(fallback_error, urllib.error.HTTPError) and fallback_error.code != 304:
                    raise
                raise ValueError('unexpected HTTP 304 on HN recovery; keeping cached content') from None
            items = enrich_feed_items(hn_recovery.parse(payload, spec, now, source['url']), source['url'])
            for item in items:
                item['source'] = source['title']
            return items

    try:
        items = load_items()
    except SourceNotModified:
        if not (headers.get("If-None-Match") or headers.get("If-Modified-Since")):
            raise ValueError("unexpected HTTP 304 without a usable cached snapshot; keeping cached content") from None
        returned_tag, sent_tag = metadata.get("etag", ""), headers.get("If-None-Match", "")
        mismatch = bool(returned_tag and sent_tag and returned_tag.removeprefix("W/") != sent_tag.removeprefix("W/"))
        if not sent_tag and metadata.get("last_modified") and headers.get("If-Modified-Since"):
            mismatch = parsedate_to_datetime(metadata["last_modified"]) > parsedate_to_datetime(headers["If-Modified-Since"])
        if mismatch or metadata.get("invalid_validator"):
            # A mismatched 304 cannot certify the stored representation. Fetch
            # once without preconditions, rather than silently missing updates.
            headers.clear()
            headers["Cache-Control"] = "no-cache"
            metadata.clear()
            try:
                items = load_items()
            except SourceNotModified:
                raise ValueError("unexpected HTTP 304 on unconditional retry; keeping cached content") from None
        else:
            reusable = metadata.get("reusable") == "1"
            return SourceRefresh(None, key if reusable else "",
                                 (metadata.get("etag") or state.get("etag", "")) if reusable else "",
                                 (metadata.get("last_modified") or state.get("last_modified", "")) if reusable else "", key)
    # Validators are returned only after every parsing step succeeds. The UI
    # thread commits them in the same transaction as the parsed source items.
    # Compare the whole parsed selection, not volatile page markup. An index
    # can have a finite upstream window without needing to rewrite identical
    # selected entries. Model/filing metadata uses the same complete-snapshot
    # contract. This does not certify publisher/archive completeness.
    article_cache = financial_articles.enrich(source, items, state.get('finance_articles', ''))
    feed_digest = rss_sources.snapshot_digest(key + ":" + str(history_retains_unread(source)), items)
    if (not force and feed_digest and state.get("cache_available") == "1" and state.get("date_available", "1") == "1"
            and state.get("feed_digest") == feed_digest):
        items = None
    return SourceRefresh(items, key if metadata.get("reusable") == "1" else "",
                         metadata.get("etag", ""), metadata.get("last_modified", ""), key, feed_digest, article_cache)


def item_id(source_id: str, item: dict[str, str]) -> str:
    if (item.get('_kind')=='feed' and item.get('_source_id')==source_id
            and isinstance(item.get('_item_id'),str) and item['_item_id']):
        return item['_item_id']  # A resolved cache address outranks descriptive fields.
    if (item.get('_kind')=='feed' and not item.get('_announcement_id')
            and feed_identity.valid(item.get('_feed_id_key')) and feed_identity.valid(item.get('_feed_origin_key'))):
        key = item.get('_feed_variant_key')
        return feed_identity.native_id(source_id,key if feed_identity.valid(key) else item['_feed_id_key'])
    return legacy_item_id(source_id,item)


def legacy_item_id(source_id: str, item: dict[str, str]) -> str:
    if item.get("_kind") == "filing" and item.get("id"):
        identity = "\0".join((source_id, "sec", item["id"]))
    elif item.get("_kind") == "release-note" and item.get("id"):
        identity = "\0".join((source_id, "release-note", item["id"]))
    elif item.get("_kind") == "feed" and item.get("_announcement_id"):
        identity = "\0".join((source_id, "announcement", item["_announcement_id"]))
    else:
        title_key = item.get("title", "")
        if item.get("_kind") == "feed" and isinstance(item.get("_feed_title_key"), str):
            # A recovered Atom headline keeps the old title-based identity,
            # so existing read/save/hide state and selection need no migration.
            title_key = item["_feed_title_key"]
        url_key=item.get('_feed_url_key') if item.get('_kind')=='feed' else None
        video_key=item.get('_feed_video_key') if item.get('_kind')=='feed' else None
        identity = "\0".join((source_id, url_key if isinstance(url_key,str) else item.get("url", ""), title_key,
                              video_key if isinstance(video_key,str) else item.get("video", "")))
    return hashlib.sha256(identity.encode()).hexdigest()[:20]


def open_cache(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    try:
        cache_backend.configure(connection)
        with connection:
            # SQLite DDL does not start a transaction implicitly. Schema,
            # indexes and triggers must either all upgrade or all roll back.
            connection.execute("BEGIN")
            _initialize_cache(connection)
    except BaseException:
        connection.close()
        raise
    return connection


def _initialize_cache(connection: sqlite3.Connection) -> None:
    author_mutes.initialize(connection)
    connection.execute(
        """CREATE TABLE IF NOT EXISTS items (
            source_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            data TEXT NOT NULL,
            read INTEGER NOT NULL DEFAULT 0,
            saved INTEGER NOT NULL DEFAULT 0,
            hidden INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL,
            PRIMARY KEY (source_id, item_id)
        )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS source_state (
            source_id TEXT PRIMARY KEY,
            refreshed_at REAL,
            error TEXT NOT NULL DEFAULT '',
            checked_at REAL,
            newest_at REAL,
            item_count INTEGER,
            request_key TEXT NOT NULL DEFAULT '',
            etag TEXT NOT NULL DEFAULT '',
            last_modified TEXT NOT NULL DEFAULT '',
            content_at REAL,
            attempt_key TEXT NOT NULL DEFAULT '',
            failures INTEGER NOT NULL DEFAULT 0
        )"""
    )
    if "hidden" not in {row[1] for row in connection.execute("PRAGMA table_info(items)")}:
        connection.execute("ALTER TABLE items ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
    item_columns = {row[1] for row in connection.execute("PRAGMA table_info(items)")}
    if "summary" not in item_columns:
        connection.execute("ALTER TABLE items ADD COLUMN summary TEXT")
    if "summary_version" not in item_columns:
        connection.execute("ALTER TABLE items ADD COLUMN summary_version INTEGER NOT NULL DEFAULT 0")
    for name, kind in queue_store.PROJECTION_COLUMNS:
        if name not in item_columns:
            connection.execute(f"ALTER TABLE items ADD COLUMN {name} {kind}")
    # Refreshes prepend an ordering range instead of shifting every archived
    # row. The partial index keeps retention checks off saved/hidden bodies.
    connection.execute("CREATE INDEX IF NOT EXISTS items_source_position ON items (source_id, position)")
    feed_identity.initialize(connection, ITEM_SUMMARY_VERSION)
    connection.execute(
        """CREATE INDEX IF NOT EXISTS items_unsaved_position ON items (source_id, position, updated_at DESC)
           WHERE saved = 0 AND hidden = 0"""
    )
    connection.execute(
        """CREATE INDEX IF NOT EXISTS items_read_position ON items (source_id, position, updated_at DESC)
           WHERE read = 1 AND saved = 0 AND hidden = 0"""
    )
    predicate = f'hidden = 0 AND queue_version = {queue_store.PROJECTION_VERSION}'
    previous_predicates = ('hidden = 0 AND queue_version = 2', 'hidden = 0 AND queue_version = 3')
    story_columns = 'queue_story, source_id, position'
    old_story_covering = story_columns + ', read, queue_time, item_id, saved, queue_title, queue_author, queue_categories, hidden, queue_version'
    story_covering = old_story_covering + ', queue_finance'
    # Preserve lookup prefixes, but let key scans/filter probes stay on the
    # metadata indexes instead of visiting rows containing article JSON.
    cache_projection.ensure_index(connection, 'items_queue_story',
        story_covering,
        predicate, legacy_shapes=tuple((story_columns, where) for where in
            ('hidden = 0 AND queue_version = 1', *previous_predicates, predicate)) +
            tuple((old_story_covering, where) for where in (previous_predicates[-1], predicate)))
    for name, columns in (('items_queue_time', 'queue_time DESC, source_id, position'),
                          ('items_queue_until', 'queue_until DESC, source_id, position')):
        cache_projection.ensure_index(connection, name, columns, predicate,
                                      ('hidden = 0 AND queue_version = 1', *previous_predicates))
    unread_columns = 'read, COALESCE(queue_time,0) DESC, source_id, position'
    old_unread_covering = unread_columns + ', queue_story, queue_time, item_id, saved, queue_title, queue_author, queue_categories, hidden, queue_version'
    unread_covering = old_unread_covering + ', queue_finance'
    cache_projection.ensure_index(connection, 'items_unread_order',
        unread_covering,
        predicate, legacy_shapes=tuple((unread_columns, where) for where in (*previous_predicates, predicate)) +
            tuple((old_unread_covering, where) for where in (previous_predicates[-1], predicate)))
    cache_projection.ensure_index(connection, 'items_today_order',
                                  'COALESCE(queue_time,0) DESC, source_id, position', predicate, previous_predicates)
    cache_projection.ensure_index(connection, 'items_author_filter',
                                  'source_id, queue_author, queue_story', predicate + ' AND saved = 0',
                                  tuple(where + ' AND saved = 0' for where in previous_predicates))
    cache_projection.ensure_index(connection, 'items_missing_projection', 'source_id, item_id',
        f'(summary IS NULL OR summary_version != {ITEM_SUMMARY_VERSION} OR queue_version != {queue_store.PROJECTION_VERSION})',
        ('hidden = 0 AND (summary IS NULL OR summary_version != 1 OR queue_version != 1)',
         '(summary IS NULL OR summary_version != 1 OR queue_version != 2)',
         '(summary IS NULL OR summary_version != 1 OR queue_version != 3)'))
    # An older dashboard can still update the original JSON after a downgrade.
    # Invalidate its derived summary even if updated_at happens to be equal.
    # Normal writes replace data and summary together; flag-only writes do not.
    for name,desired,legacy in cache_projection.source_trigger_definitions()[:2]:
        cache_projection.ensure_trigger(connection,name,desired,legacy)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(source_state)")}
    for name, kind in (("checked_at", "REAL"), ("newest_at", "REAL"), ("item_count", "INTEGER"),
                       ("request_key", "TEXT NOT NULL DEFAULT ''"), ("etag", "TEXT NOT NULL DEFAULT ''"),
                       ("last_modified", "TEXT NOT NULL DEFAULT ''"), ("content_at", "REAL"),
                       ("attempt_key", "TEXT NOT NULL DEFAULT ''"), ("failures", "INTEGER NOT NULL DEFAULT 0"),
                       ("feed_digest", "TEXT NOT NULL DEFAULT ''"), ("newest_published", "TEXT"),
                       ("finance_articles", "TEXT NOT NULL DEFAULT ''"),
                       ("oldest_at", "REAL"), ("oldest_published", "TEXT"), ("dated_count", "INTEGER")):
        if name not in columns:
            connection.execute(f"ALTER TABLE source_state ADD COLUMN {name} {kind}")
    if "checked_at" not in columns:
        connection.execute("UPDATE source_state SET checked_at = refreshed_at WHERE error = ''")
    # Older builds and explicit cache mutations cannot leave a trusted feed
    # fingerprint attached to different rows. Flag-only changes do not affect
    # source content. A successful snapshot restores its digest atomically.
    for _,sql,_ in cache_projection.source_trigger_definitions()[2:]:
        connection.execute(sql)


def item_summary(item: dict[str, str]) -> str:
    metadata = {key: value for key, value in item.items() if key not in {"body", "_body_ref"}}
    body = item_body(item, strict=True)
    enriched = {**metadata, "body": body}
    enrich_media(enriched)
    for key in ("image", "images", "video"):
        if key in enriched:
            metadata[key] = enriched[key]
        else:
            metadata.pop(key, None)
    metadata["_body_digest"] = body_digest(body)
    metadata["_story_url"] = story_url(enriched)
    feed_identity.summarize(metadata)
    return json.dumps(metadata)


def note_review_digest(item: dict[str, str]) -> str:
    """Only complete publisher-note fingerprints can reopen a read entry."""
    return story_keys.review_digest(item)


def prepare_cache_items(source_id: str, items: list[dict[str, str]], projected_ids: dict[int, str] | None = None,
                        *, cooperative: bool = False) -> PreparedItems:
    """Prepare complete source rows with no SQLite, terminal or flag access.

    Workers own fresh full source records. BodyReferences must be resolved on
    their store's owning thread before preparation; never send them to a worker.
    The worker wrapper opts into cooperative pauses between complete rows.
    A large individual row can exceed the burst target; this is not a deadline.
    """
    if any(isinstance(item.get("_body_ref"), BodyReference) for item in items):
        raise ValueError("Cache preparation requires complete source records, not body references")
    rows = []
    newest, newest_published = None, ""
    oldest, oldest_published, dated_count = None, "", 0
    next_yield = time.monotonic() + SOURCE_PREPARE_BURST_SECONDS if cooperative else None
    for position, item in enumerate(items):
        summary = item_summary(item)
        address = (projected_ids or {}).get(position)
        if (not address and item.get('_kind')=='feed' and item.get('_source_id')==source_id
                and isinstance(item.get('_item_id'),str) and item['_item_id']):
            address = item['_item_id']
        # Explicit cache references select an existing row, not another round
        # of publisher-ID inference (including unmatched historical variants).
        feed = None if address else feed_identity.prepare(source_id, item, summary, legacy_item_id)
        projection = queue_store.projection(summary, timestamp_seconds)
        published = projection[1]
        if published is not None:
            dated_count += 1
            # The complete publisher field stays in the original row. Health
            # labels only need day precision, not arbitrarily large comments.
            label = str(item.get('published', ''))
            if len(label) > 128:
                label = ''  # Day-only labels are always ten characters.
            if newest is None or published > newest:
                newest, newest_published = published, label
            if oldest is None or published < oldest:
                oldest, oldest_published = published, label
        rows.append(PreparedRow(address or
                                (feed_identity.native_id(source_id,feed.variant if feed.conflict else feed.publisher) if feed else item_id(source_id,item)),
                                json.dumps(item), summary, projection, note_review_digest(item),feed,
                                financial_observations.prepare(item)))
        if next_yield is not None and position + 1 < len(items) and time.monotonic() >= next_yield:
            # Worker-only CPU bursts otherwise repeatedly compete with small
            # UI SQLite steps. A short positive pause lets those steps finish;
            # sleep(0) did not relieve this contention in the measured probe.
            read_priority.checkpoint()
            time.sleep(SOURCE_PREPARE_PAUSE_SECONDS)
            next_yield = time.monotonic() + SOURCE_PREPARE_BURST_SECONDS
    return feed_identity.prepare_snapshot(PreparedItems(
        source_id, tuple(rows), newest, ITEM_SUMMARY_VERSION, queue_store.PROJECTION_VERSION,
        newest_published, oldest, oldest_published, dated_count))


def refresh_prepared_source(source: dict[str, str], state: dict[str, str] | None = None, force: bool = False) -> SourceRefresh:
    """Fetch/parse/prepare on a worker; unchanged results allocate no cache rows."""
    update = refresh_source(source, state, force)
    if update.items is None:
        return update
    return update._replace(items=prepare_source_items(source["id"], update.items))


def refresh_write_source(source, state=None, force=False):
    return cache_jobs.Refresh.freeze(source['id'],refresh_prepared_source(source,state,force))


def prepare_source_items(source_id: str, items: list[dict[str, str]]) -> PreparedItems:
    """Keep fetches parallel, but admit one cooperative CPU preparer at a time.

    Waiting source workers block without spinning or touching SQLite. The UI's
    synchronous cache callers do not take this lock or introduce pauses.
    """
    with _source_prepare_lock:
        return prepare_cache_items(source_id, items, cooperative=True)


# Trusted current summaries contain the full-note hash without the article
# body. Older/invalid derived metadata falls back to the original cached row.
ITEM_UPSERT_PREFIX = f"""INSERT INTO items (source_id, item_id, position, data, read, saved, hidden, updated_at,
    summary, summary_version, {','.join(queue_store.PROJECTION_NAMES)})
    VALUES """
ITEM_UPSERT_ROW = f"(?, ?, ?, ?, 0, 0, 0, ?, ?, ?, {','.join('?' for _ in queue_store.PROJECTION_NAMES)})"
ITEM_RETAIN_ROW = ITEM_UPSERT_ROW.replace('?, ?, ?, ?,', "?, ?, ?, json_set(?, '$._finance_article', ?),", 1)
ITEM_UPSERT_UPDATE = f""" ON CONFLICT(source_id, item_id) DO UPDATE SET
    position = excluded.position, data = excluded.data, updated_at = excluded.updated_at,
    read = CASE WHEN ? != '' AND items.read = 1 AND
        CASE WHEN items.summary_version = {ITEM_SUMMARY_VERSION}
                AND items.queue_version = {queue_store.PROJECTION_VERSION} AND json_valid(items.summary)
                AND json_extract(items.summary, '$._note_digest') IS NOT NULL
            THEN json_extract(items.summary, '$._note_digest') IS NOT ?
            ELSE CASE WHEN NOT json_valid(items.data) THEN 1
                WHEN json_extract(items.data, '$._note_digest') IS NOT NULL
                THEN json_extract(items.data, '$._note_digest') IS NOT ?
                ELSE json_extract(items.data, '$.title') IS NOT json_extract(excluded.data, '$.title')
                    OR json_extract(items.data, '$.body') IS NOT json_extract(excluded.data, '$.body')
            END
        END THEN 0 ELSE items.read END,
    summary = excluded.summary, summary_version = excluded.summary_version,
    {','.join(name + ' = excluded.' + name for name in queue_store.PROJECTION_NAMES)}"""
ITEM_UPSERT_SQL = ITEM_UPSERT_PREFIX + ITEM_UPSERT_ROW + ITEM_UPSERT_UPDATE
ITEM_UPSERT_BIND_BYTES = 2 * 1024 * 1024


def upsert_prepared_items(connection: sqlite3.Connection, prepared: PreparedItems, start: int, now: float,
                          retained_finance=None) -> None:
    """Bounded VALUES batches avoid a Python/GIL round-trip per SQLite row.

    Keep incoming order, including duplicate IDs and their read-state changes.
    Only consecutive rows sharing the same review digest and retained-hint
    shape can share UPDATE bindings; distinct notes keep per-row semantics. Binding
    references reuse the already prepared strings, not copies of article JSON.
    Also cap a conservative UTF-8 payload estimate; a single oversized original
    still writes intact on its own, never truncated to satisfy a batch budget.
    Powers of two keep each row form's cached statement shapes to seven.
    """
    retained_finance = retained_finance or {}
    limit = connection.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
    offset = 0
    while offset < len(prepared.rows):
        review = prepared.rows[offset].review_digest
        retaining = offset in retained_finance
        row_sql = ITEM_RETAIN_ROW if retaining else ITEM_UPSERT_ROW
        parameters_per_row = row_sql.count('?')
        batch_size = max(1, min(64, (limit - 3) // parameters_per_row))
        end, payload_bytes = offset, 0
        arguments = []
        while (end < len(prepared.rows) and end - offset < batch_size
               and prepared.rows[end].review_digest == review and (end in retained_finance) == retaining):
            row = prepared.rows[end]
            values = (prepared.source_id, row.identity, start + end, row.data,
                      *((retained_finance[end],) if retaining else ()), now,
                      row.summary, prepared.summary_version, *row.projection)
            # Four bytes/character bounds UTF-8 without encoding/copying large
            # strings just to measure them. This is not a total RSS bound.
            cost = sum(4 * len(value) for value in values if isinstance(value, str))
            if end > offset and payload_bytes + cost > ITEM_UPSERT_BIND_BYTES:
                break
            arguments.extend(values)
            payload_bytes += cost
            end += 1
        # Cached SQLite statements retain their last bindings after reset.
        # Arbitrary 1..64-row statements kept dozens of article batches alive.
        # Consume the largest power-of-two prefix instead: seven SQL shapes,
        # preserving the exact same order, byte cap and per-note bindings.
        size = 1 << ((end - offset).bit_length() - 1)
        end = offset + size
        del arguments[size * parameters_per_row:]
        sql = ITEM_UPSERT_PREFIX + ','.join([row_sql] * (end - offset)) + ITEM_UPSERT_UPDATE
        connection.execute(sql, (*arguments, review, review, review)).close()
        offset = end


ITEM_METADATA_SQL = f"""UPDATE items SET summary = ?, summary_version = ?,
    {','.join(name + ' = ?' for name in queue_store.PROJECTION_NAMES)}
    WHERE source_id = ? AND item_id = ?"""


def finalize_prepared_metadata(connection: sqlite3.Connection, prepared: PreparedItems, start: int) -> None:
    """Keep a current import ready even if an older-writer trigger invalidated it.

    The disjoint position range covers only incoming rows. Reuse the worker's
    serialized metadata; do not load/parse originals or repair protected history.
    """
    if not prepared.rows:
        return
    sql = """SELECT item_id FROM items INDEXED BY items_source_position
        WHERE source_id = ? AND position >= ? AND position < ?
        AND (summary IS NULL OR summary_version IS NOT ? OR queue_version IS NOT ?)"""
    arguments = (prepared.source_id, start, start + len(prepared), prepared.summary_version, prepared.projection_version)
    cursor = connection.execute(sql, arguments)
    try:
        missing = {row[0] for row in cursor}
    finally:
        cursor.close()
    if not missing:
        return
    # Upserts use the last occurrence of an identity. Repair that same record
    # once, even for a caller-supplied snapshot containing repeated identities.
    matching = {row.identity: row for row in prepared.rows if row.identity in missing}
    connection.executemany(ITEM_METADATA_SQL, (
        (row.summary, prepared.summary_version, *row.projection, prepared.source_id, row.identity)
        for row in matching.values()
    ))
    cursor = connection.execute(sql, arguments)
    try:
        rejected = cursor.fetchone() is not None
    finally:
        cursor.close()
    if rejected:
        raise ValueError("Source rejected prepared metadata; keeping cached content")


def cache_items(
    connection: sqlite3.Connection, source_id: str, items: list[dict[str, str]] | PreparedItems, retain_days: int = 0,
    http_state: SourceRefresh | None = None, *, retain_unread: bool = True, unread_days: int = 0,
) -> None:
    if not isinstance(retain_unread, bool):
        raise ValueError("retain_unread must be a boolean")
    # Resolve references before removing superseded unsaved rows. Source
    # workers normally supply full JSON, so only explicit projected callers
    # take this path. Never persist an unavailable-body placeholder as content.
    projected_ids = {}
    if not isinstance(items, PreparedItems) and any(isinstance(item.get("_body_ref"), BodyReference) for item in items):
        for position, item in enumerate(items):
            reference = item.get("_body_ref")
            if isinstance(reference, BodyReference):
                if isinstance(item.get("_group_items"), list):
                    raise ValueError("cache_items requires source records, not aggregated groups")
                if reference.source_id == source_id:
                    projected_ids[position] = reference.item_id
        items = [{**{key: value for key, value in item.items() if key != "_body_ref"},
                  "body": item_body(item, strict=True)} for item in items]
    prepared = items if isinstance(items, PreparedItems) else prepare_cache_items(source_id, items, projected_ids)
    if (prepared.source_id != source_id or prepared.summary_version != ITEM_SUMMARY_VERSION
            or prepared.projection_version != queue_store.PROJECTION_VERSION):
        raise ValueError("Prepared cache rows do not match this source or current metadata version")
    with connection:
        prepared, split_pages, retired_feed_ids = feed_identity.resolve(connection, prepared)
        retained_finance = {}
        if http_state is not None and http_state.finance_articles:
            prepared, retained_finance = financial_observations.retain(connection, prepared)
        first = connection.execute(
            "SELECT position FROM items WHERE source_id = ? ORDER BY position LIMIT 1", (source_id,)
        ).fetchone()
        # Positions are internal ordering keys, not row numbers. New snapshots
        # occupy a range before every old key, keeping publisher order followed
        # by historical order without touching unrelated protected records.
        snapshot_start = first[0] - len(items) if first else 0
        now = time.time()
        if retained_finance:
            upsert_prepared_items(connection, prepared, snapshot_start, now, retained_finance)
        else:
            upsert_prepared_items(connection, prepared, snapshot_start, now)
        finalize_prepared_metadata(connection, prepared, snapshot_start)
        feed_identity.split_history(connection, prepared, split_pages, timestamp_seconds, retired_feed_ids)
        # Upsert before pruning: conflicts preserve flags except the read flag
        # of a changed fixed-anchor publisher note. Save/hide remain explicit.
        expire_unread(connection, source_id, unread_days, now)
        if retain_days:
            # Feed collection must not discard a story before it is reviewed.
            # Snapshot inputs (including Gmail) keep their membership semantics.
            prunable = "source_id = ? AND saved = 0 AND hidden = 0"
            if retain_unread:
                prunable += " AND read = 1"
            connection.execute(
                f"DELETE FROM items WHERE {prunable} AND updated_at < ?",
                (source_id, now - retain_days * TODAY_SECONDS),
            )
            connection.execute(
                f"""DELETE FROM items WHERE {prunable} AND item_id IN (
                   SELECT item_id FROM items WHERE {prunable}
                   ORDER BY position, updated_at DESC LIMIT -1 OFFSET ?
                )""",
                (source_id, source_id, MAX_RSS_HISTORY_ITEMS),
            )
        else:
            # Use the snapshot's disjoint ordering range, not timestamps: an
            # equal/rolled-back system clock must not keep removed messages.
            connection.execute(
                "DELETE FROM items WHERE source_id = ? AND saved = 0 AND hidden = 0 AND position >= ?",
                (source_id, snapshot_start + len(items)),
            )
        connection.execute(
            """INSERT INTO source_state (source_id, refreshed_at, checked_at, newest_at, item_count, error,
                   request_key, etag, last_modified, content_at, attempt_key, failures, feed_digest, newest_published,
                   oldest_at, oldest_published, dated_count, finance_articles)
               VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?) ON CONFLICT(source_id) DO UPDATE SET
               refreshed_at = excluded.refreshed_at, checked_at = excluded.checked_at,
               newest_at = excluded.newest_at, item_count = excluded.item_count, error = '',
               request_key = excluded.request_key, etag = excluded.etag,
               last_modified = excluded.last_modified, content_at = excluded.content_at,
               attempt_key = excluded.attempt_key, failures = 0, feed_digest = excluded.feed_digest,
               newest_published = excluded.newest_published, oldest_at = excluded.oldest_at,
               oldest_published = excluded.oldest_published, dated_count = excluded.dated_count,
               finance_articles = excluded.finance_articles""",
            (source_id, now, now, prepared.newest_at, len(items),
             http_state.request_key if http_state else "", http_state.etag if http_state else "",
             http_state.last_modified if http_state else "", now,
             (http_state.attempt_key or http_state.request_key) if http_state else "",
             http_state.feed_digest if http_state else "", prepared.newest_published,
             prepared.oldest_at, prepared.oldest_published, prepared.dated_count,
             http_state.finance_articles if http_state else ''),
        )


def record_source_unchanged(connection: sqlite3.Connection, source_id: str, update: SourceRefresh) -> None:
    now = time.time()
    with connection:
        cursor = connection.execute(
            """UPDATE source_state SET refreshed_at = ?, checked_at = ?, error = '',
               request_key = ?, etag = ?, last_modified = ?, attempt_key = ?, failures = 0, finance_articles = ?,
               content_at = CASE WHEN ? != '' THEN ? ELSE content_at END
               WHERE source_id = ? AND content_at IS NOT NULL AND newest_published IS NOT NULL AND (? = '' OR feed_digest = ?)""",
            (now, now, update.request_key, update.etag, update.last_modified,
             update.attempt_key or update.request_key, update.finance_articles, update.feed_digest, now, source_id,
             update.feed_digest, update.feed_digest),
        )
        if cursor.rowcount != 1:
            if update.feed_digest:
                raise ValueError("Identical source response has no matching committed snapshot; keeping cached content")
            raise ValueError("HTTP 304 has no committed source snapshot; keeping cached content")


def record_source_error(connection: sqlite3.Connection, source_id: str, error: str, attempt_key: str = "") -> None:
    with connection:
        connection.execute(
            """INSERT INTO source_state (source_id, checked_at, error, attempt_key, failures) VALUES (?, ?, ?, ?, 1)
               ON CONFLICT(source_id) DO UPDATE SET checked_at = excluded.checked_at, error = excluded.error,
               failures = CASE WHEN excluded.attempt_key != '' AND excluded.attempt_key != source_state.attempt_key
                 THEN 1 ELSE MIN(source_state.failures + 1, 7) END,
               attempt_key = CASE WHEN excluded.attempt_key = '' THEN source_state.attempt_key ELSE excluded.attempt_key END""",
            (source_id, time.time(), error, attempt_key),
        )


def load_source_state(connection: sqlite3.Connection, source: dict[str, str]) -> None:
    fields = ("refreshed_at", "checked_at", "newest_at", "item_count", "error", "request_key", "etag", "last_modified", "content_at", "attempt_key", "failures", "feed_digest", "newest_published", "oldest_at", "oldest_published", "dated_count", "finance_articles")
    row = connection.execute(
        "SELECT refreshed_at, checked_at, newest_at, item_count, error, request_key, etag, last_modified, content_at, attempt_key, failures, feed_digest, newest_published, oldest_at, oldest_published, dated_count, finance_articles FROM source_state WHERE source_id = ?",
        (source["id"],),
    ).fetchone()
    source.update({f"_{field}": str(value) if value is not None else "" for field, value in zip(fields, row or (None,) * len(fields))})
    # An empty successfully parsed source is valid. A missing nonempty snapshot
    # is not; hidden-only snapshots still have rows and can be revalidated.
    exists = bool(row and (row[3] == 0 or connection.execute("SELECT 1 FROM items WHERE source_id = ? LIMIT 1", (source["id"],)).fetchone()))
    source["_cache_available"] = "1" if exists and row[8] is not None else ""
    source['_date_available'] = '1' if row and row[12] is not None else ''
    if row and row[12] is None and row[2] is not None:
        source['_newest_at'] = ''
        source['_date_notice'] = 'Cached publication age needs a full refresh; cached posts remain readable.'
    else:
        source.pop('_date_notice',None)
    if not source['_date_available']:
        # Existing content-mutation triggers invalidate newest_published for
        # the whole supplied snapshot. Optional bounds cannot outlive it.
        source['_oldest_at'] = source['_oldest_published'] = source['_dated_count'] = ''
    source.pop("_error_not_saved", None)


def commit_source_refresh(connection: sqlite3.Connection, source: dict[str, str], update: SourceRefresh) -> bool:
    """Apply one complete/unchanged result atomically; caller handles failure."""
    if not isinstance(update, SourceRefresh):
        raise TypeError("source worker returned an invalid refresh result")
    if update.items is None:
        record_source_unchanged(connection, source["id"], update)
        return False
    cache_items(connection, source["id"], update.items,
                RSS_HISTORY_DAYS if source["type"] in HISTORY_SOURCE_TYPES else 0,
                update, retain_unread=history_retains_unread(source), unread_days=unread_day_limit(source))
    return True


def record_refresh_failure(connection: sqlite3.Connection, source: dict[str, str], error: str, attempt_key: str = "") -> bool:
    """Keep a failed source visible even when writing error state also fails.

    Last-good content/validator/publication dates stay unchanged. The UI is the
    serial owner of this source state; do not load/reset its last-good fields.
    """
    error = error[:MAX_ERROR_LENGTH]
    try:
        old_failures = max(0, min(7, int(source.get("_failures") or 0)))
    except (ValueError, TypeError):
        old_failures = 0
    failures = 1 if attempt_key and attempt_key != source.get("_attempt_key", "") else min(old_failures+1, 7)
    recorded = True
    try:
        record_source_error(connection, source["id"], error, attempt_key)
    except sqlite3.Error:
        recorded = False
    source.update(_error=error, _checked_at=str(time.time()), _failures=str(failures),
                  _attempt_key=attempt_key or source.get("_attempt_key", ""))
    if recorded:
        source.pop("_error_not_saved", None)
    else:
        source["_error_not_saved"] = "1"
    return recorded


def collection_due(source: dict[str, str], request_key: str, now: float) -> bool:
    """Respect committed identity, cadence, and backoff without reading bodies."""
    if source_groups.paused(source):
        return False
    return collection_delay(source, request_key, now) == 0


def collection_delay(source: dict[str, str], request_key: str, now: float) -> float:
    if source.get("_attempt_key") != request_key:
        return 0
    try:
        checked = float(source.get("_checked_at") or 0)
        if not 0 < checked <= now:
            return 0  # Includes a missing date, nonfinite value, or clock rollback.
        if source.get("_error"):
            failures = max(1, min(7, int(source.get("_failures") or 1)))
            delay = min(3600, 60 * 2 ** (failures - 1))
        elif source.get("_cache_available") == "1":
            delay = refresh_interval(source)
        else:
            return 0
    except (ValueError, TypeError, OverflowError):
        return 0
    return max(0, checked + delay - now)


def refresh_once(
    connection: sqlite3.Connection, sources: list[dict[str, str]], *, timeout_seconds: float = 120,
) -> dict[str, object]:
    """One bounded non-mail collection cycle; no UI, media, or archive-body load."""
    if not 0 < timeout_seconds <= 120:
        raise ValueError("collection timeout must be between 0 and 120 seconds")
    outcomes: dict[str, dict[str, object]] = {}
    sources_by_id = {source["id"]: source for source in sources}
    jobs: list[tuple[dict[str, str], str]] = []
    checked_at = time.time()
    deadline = time.monotonic() + timeout_seconds

    def failure(identity: str, status: str, key: str, message: str) -> None:
        outcomes[identity] = {"id": identity, "status": status}
        try:
            # Standardized messages never persist request URLs, credentials,
            # or a private SEC contact copied into an exception by a provider.
            record_source_error(connection, identity, message, key)
        except sqlite3.Error:
            outcomes[identity]["state_recorded"] = False

    for source in sources:
        identity = source["id"]
        if source["type"] not in HISTORY_SOURCE_TYPES or source_groups.paused(source):
            outcomes[identity] = {"id": identity, "status": "excluded"}
            if source_groups.paused(source):
                outcomes[identity]['reason'] = 'paused'
            continue
        load_source_state(connection, source)
        try:
            key = source_request_key(source)
        except (ValueError, TypeError):
            failure(identity, "failed", "", "Headless refresh configuration is invalid.")
            continue
        if collection_due(source, key, checked_at):
            jobs.append((source, key))
        else:
            outcomes[identity] = {"id": identity, "status": "not_due"}

    worker = BackgroundWorker(concurrency=3, max_pending=3) if jobs else None
    submitted: dict[str, str] = {}
    attempted = 0
    next_job = 0
    try:
        while worker is not None and (next_job < len(jobs) or worker.pending):
            for result in worker.poll():
                identity = result.key[1]
                key = submitted[identity]
                if result.error:
                    failure(identity, "failed", key, "Headless source request failed; cached content retained.")
                    continue
                try:
                    if not isinstance(result.value, SourceRefresh):
                        raise TypeError("invalid source result")
                    update = result.value._replace(attempt_key=key)
                    if not commit_source_refresh(connection, sources_by_id[identity], update):
                        outcomes[identity] = {"id": identity, "status": "unchanged"}
                    else:
                        outcomes[identity] = {"id": identity, "status": "updated", "items": len(update.items)}
                    del update
                except Exception:
                    failure(identity, "failed", key, "Headless cache update failed; cached content retained.")
            result = None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                for _, identity in worker.pending:
                    failure(identity, "timed_out", submitted[identity], "Headless refresh reached its deadline; cached content retained.")
                for source, _ in jobs[next_job:]:
                    identity = source["id"]
                    outcomes[identity] = {"id": identity, "status": "deferred"}
                break
            while next_job < len(jobs) and len(worker.pending) < 3:
                source, key = jobs[next_job]
                config = {field: value for field, value in source.items() if not field.startswith("_")}
                if source["type"] == "sec":
                    config["_sec_contact"] = source.get("_sec_contact", "")
                state = {field: source.get(f"_{field}", "") for field in HTTP_STATE_FIELDS}
                if not worker.submit(("refresh", source["id"]), refresh_prepared_source, config, state, False):
                    raise RuntimeError("collection worker refused an available slot")
                submitted[source["id"]] = key
                attempted += 1
                next_job += 1
            if worker.pending:
                time.sleep(min(0.01, remaining))
    finally:
        if worker is not None:
            active = bool(worker.pending)
            worker.close()
            if not active:
                for thread in worker.threads:
                    thread.join(0.1)
    counts = {status: sum(row["status"] == status for row in outcomes.values())
              for status in ("updated", "unchanged", "not_due", "excluded", "failed", "timed_out", "deferred")}
    return {"mode": "refresh-once", "status": "partial" if any(counts[key] for key in ("failed", "timed_out", "deferred")) else "ok",
            "attempted": attempted, **counts, "sources": [outcomes[source["id"]] for source in sources]}


def ensure_item_summaries(connection: sqlite3.Connection, source_id: str, *, check=lambda: None) -> None:
    """Stream a legacy projection upgrade without changing original JSON/state."""
    with connection:
        _repair_item_summaries(connection, source_id, check=check)


def _cached_original(connection, source_id, stable_id):
    row = connection.execute('SELECT data FROM items WHERE source_id=? AND item_id=?', (source_id, stable_id)).fetchone()
    if row is None:
        raise ValueError('Cached original disappeared during metadata repair')
    original = json.loads(row[0])
    if not isinstance(original, dict):
        raise ValueError('Cached original is not an item object')
    return {str(key): str(value) for key, value in original.items()}


def _repair_item_summaries(connection, source_id, *, check=lambda: None):
    """Caller owns the transaction; retain only one metadata/original record."""
    check()
    pending = connection.execute(
        f"SELECT item_id, summary, summary_version, queue_digest, queue_version, queue_title, queue_author, queue_categories "
        f"FROM items WHERE source_id = ? AND (summary IS NULL OR summary_version != {ITEM_SUMMARY_VERSION} OR queue_version != {queue_store.PROJECTION_VERSION})",
        (source_id,),
    )
    try:
        for stable_id, summary, version, digest, projection_version, title, author, categories in pending:
            check()
            metadata = None
            if ((version == ITEM_SUMMARY_VERSION or version == 1 and ITEM_SUMMARY_VERSION == 2) and isinstance(summary, str)
                    and hashlib.sha256(summary.encode()).hexdigest() == digest):
                try:
                    value = json.loads(summary)
                except ValueError:
                    value = None
                if (isinstance(value, dict) and isinstance(value.get('url', ''), str)
                        and (value.get('_kind') is None or isinstance(value.get('_kind'), str))
                        and isinstance(value.get('_story_url'), str)
                        and isinstance(value.get('_body_digest'), str)
                        and re.fullmatch(r'[0-9a-f]{64}', value['_body_digest'])):
                    metadata = value
            if metadata is None:
                summary = item_summary(_cached_original(connection, source_id, stable_id))
            else:
                if version == 1 and ITEM_SUMMARY_VERSION == 2:
                    # Direct URLs are complete metadata. Reddit/Techmeme's
                    # external targets were only in the original HTML; recover
                    # those once, rather than trust their lossy old key.
                    needs_body = metadata.get('_kind') in {None, '', 'feed', 'model', 'release-note'} and story_urls.platform(metadata.get('url', ''))
                    canonical = story_url(_cached_original(connection, source_id, stable_id) if needs_body else metadata)
                    if canonical != metadata.get('_story_url'):
                        metadata['_story_url'] = canonical
                        summary = json.dumps(metadata)
                if (projection_version in {2, 3} and queue_store.PROJECTION_VERSION == 4
                        and queue_store.normalized_filters(metadata) == (title, author, categories)):
                    key = story_keys.group_key(metadata, metadata['_story_url'])
                    new_digest = hashlib.sha256(summary.encode()).hexdigest()
                    if version != ITEM_SUMMARY_VERSION or new_digest != digest:
                        connection.execute('UPDATE items SET summary=?,summary_version=?,queue_digest=?,queue_story=?,queue_version=? '
                                           'WHERE source_id=? AND item_id=?',
                            (summary, ITEM_SUMMARY_VERSION, new_digest, key,
                             queue_store.PROJECTION_VERSION, source_id, stable_id))
                    else:
                        connection.execute('UPDATE items SET queue_story=?,queue_version=? WHERE source_id=? AND item_id=?',
                                           (key, queue_store.PROJECTION_VERSION, source_id, stable_id))
                    continue
            connection.execute(
                f"UPDATE items SET summary = ?, summary_version = ?, {','.join(name + ' = ?' for name in queue_store.PROJECTION_NAMES)} WHERE source_id = ? AND item_id = ?",
                (summary, ITEM_SUMMARY_VERSION, *queue_store.projection(summary, timestamp_seconds), source_id, stable_id),
            )
        check()  # Cancellation after the last row must still precede commit.
    finally:
        pending.close()


def make_queue_store(connection, sources, body_store, *, repair=True) -> queue_store.QueueStore:
    """Skipping repair requires a gated writer bootstrap before any view reads."""
    if repair:
        for source in sources:
            if source.get('type') != 'combined':
                ensure_item_summaries(connection, source['id'])
    return queue_store.QueueStore(connection, sources, body_store,
                                  settings=queue_store.policies(sources, filter_values), deduplicate=deduplicate_items)


def cached_items(connection: sqlite3.Connection, source_id: str, *, body_store: BodyStore | None = None) -> list[dict[str, str]]:
    if body_store is not None:
        if body_store.connection is not connection:
            raise ValueError("body store must belong to the current SQLite connection")
        # Old databases keep their complete data column. Build only missing or
        # outdated summaries once, streaming each original instead of retaining
        # all bodies. A failed rebuild rolls back its summaries, not item data.
        ensure_item_summaries(connection, source_id)
    column = "summary" if body_store is not None else "data"
    rows = connection.execute(
        f"SELECT item_id, {column}, read, saved, hidden FROM items WHERE source_id = ? AND hidden = 0 ORDER BY position",
        (source_id,),
    )
    items: list[dict[str, str]] = []
    try:
        # Iterate rather than retaining every serialized body alongside all
        # decoded item dictionaries. Saved content and item order are unchanged.
        for stable_id, payload, read, saved, hidden in rows:
            item = {str(key): str(value) for key, value in json.loads(payload).items()}
            if body_store is None:
                enrich_media(item)
            else:
                digest, canonical = item.pop("_body_digest"), item.pop("_story_url")
                item["_body_ref"] = BodyReference(body_store, source_id, stable_id, digest, canonical)  # type: ignore[assignment]
            item.update(
                {"_item_id": stable_id, "_source_id": source_id, "_read": str(read), "_saved": str(saved), "_hidden": str(hidden)}
            )
            items.append(item)
    finally:
        rows.close()
    return items


def set_item_flag(
    connection: sqlite3.Connection, source_id: str, item: dict[str, str], flag: str, value: bool
) -> bool:
    """False rejects missing targets/stale note receipts, including group members."""
    addressed = feed_identity.address_for_action(connection, source_id, item, ITEM_SUMMARY_VERSION)
    command = flag_writes.freeze(source_id, addressed, flag, value, item_id)
    if flag_writes.apply(connection, command) is False:
        return False
    grouped = item.get("_group_items")
    targets = grouped if isinstance(grouped, list) else [item]
    # Group members must reflect a committed transaction, not a partial update
    # that SQLite can still roll back at a later member or at commit time.
    for target in targets:
        target[f"_{flag}"] = "1" if value else "0"
    item[f"_{flag}"] = "1" if value else "0"
    return True


def mark_item_read_on_leave(
    connection: sqlite3.Connection,
    source: dict[str, str],
    item: dict[str, str],
    previous_index: int,
    next_index: int,
) -> int:
    if next_index == previous_index or item.get("_kind") == "health" or not item or item.get("_read") == "1":
        return next_index
    if set_item_flag(connection, source["id"], item, "read", True) is False:
        return next_index
    return next_index - 1 if source_groups.is_unread_view(source.get("view", "")) and next_index > previous_index else next_index


def refresh_read_views(sources: list[dict[str, str]]) -> None:
    """Update only read flags and Unread membership after a read-only mutation.

    Cached groups keep their content and ordering except an Unread group whose
    representative was read. Rebuild only that group's remaining members.
    Refreshes, filters, save/hide changes, and clock ticks still use full views.
    """
    for source in sources:
        combined = source.get("type") == "combined"
        rows = source.get("_items" if combined else "_display_items", [])
        unread = source_groups.is_unread_view(source.get("view", ""))
        remaining: list[dict[str, str]] = []
        resort = False
        for row in rows:
            members = row.get("_group_items")
            if isinstance(members, list):
                row["_read"] = "1" if all(member.get("_read") == "1" for member in members) else "0"
                if unread:
                    unread_members = [member for member in members if member.get("_read") != "1"]
                    remaining.extend(deduplicate_items(unread_members) if len(unread_members) != len(members) else [row])
                    resort |= bool(unread_members) and unread_members[0] is not members[0]
            elif unread and row.get("_read") != "1":
                remaining.append(row)
        if unread:
            if resort:
                # Full views sort raw rows stably before grouping. Keep that
                # same source/row order when dates tie or are not supplied.
                order = {
                    id(row): index
                    for index, row in enumerate(
                        row for candidate in sources if candidate.get("type") != "combined"
                        for row in candidate.get("_items", [])
                    )
                }

                def position(row: dict[str, str]) -> tuple[float, int]:
                    members = row.get("_group_items")
                    representative = members[0] if isinstance(members, list) else row
                    return timestamp_seconds(row.get("published", "")) or 0, -order[id(representative)]

                remaining.sort(key=position, reverse=True)
            source["_items"] = remaining


def load_json(path: Path) -> list[dict[str, str]]:
    data = json.loads(path.read_text())
    if not isinstance(data, list):
        raise ValueError("JSON input must be a list of items")
    return [{str(k): str(v) for k, v in item.items()} for item in data]


def gmail_items(payload: dict[str, object], source_title: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    messages = payload.get("messages", [])
    if not isinstance(messages, list):
        raise ValueError("gog returned invalid Gmail data")
    for message in messages:
        if not isinstance(message, dict):
            continue
        message_id = str(message.get("id", ""))
        items.append(
            {
                "source": source_title,
                "sender": str(message.get("from") or "Unknown sender"),
                "title": str(message.get("subject") or "(No subject)"),
                "body": str(message.get("body") or message.get("snippet") or "(No message body.)"),
                "published": str(message.get("date") or ""),
                "url": f"https://mail.google.com/mail/u/0/#all/{message_id}" if message_id else "",
                "_kind": "gmail",
            }
        )
    return items


def load_gmail(source: dict[str, str]) -> list[dict[str, str]]:
    if not shutil.which("gog"):
        raise RuntimeError("Gmail requires the installed gog command")
    command = [
        "gog",
        "gmail",
        "messages",
        "search",
        source.get("query", "in:inbox is:unread"),
        "--max",
        source.get("max_items", "20"),
        "--include-body",
        "--json",
        "--no-input",
    ]
    if account := source.get("account"):
        command.extend(["--account", account])
    result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Gmail refresh failed")
    return gmail_items(json.loads(result.stdout), source["title"])


def child_text(node: ET.Element, name: str) -> str:
    child = node.find(name)
    return "" if child is None or child.text is None else child.text.strip()


def fetch_url(
    url: str,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
    response_metadata: dict[str, str] | None = None,
    allow_redirects: bool = True,
) -> bytes:
    # Background HTTP has an owned total deadline; synchronous callers retain
    # the shared transport and the facade's established override points.
    if transport := source_transport.current():
        return transport.fetch(
            url, headers=headers, data=data, max_bytes=max_bytes,
            response_metadata=response_metadata, allow_redirects=allow_redirects,
            user_agent=http_user_agent(),
        )
    return http_client.fetch_url(
        url, headers=headers, data=data, max_bytes=max_bytes,
        response_metadata=response_metadata, allow_redirects=allow_redirects,
        _validator=validate_public_http_url, _redirect_handler=PublicRedirectHandler,
        _user_agent=http_user_agent(),
    )


class PublicRedirectHandler(http_client.PublicRedirectHandler):
    def validate_redirect(self, url: str) -> None:
        # Resolve on each redirect, including when a test overrides the guard
        # after constructing the facade handler.
        validate_public_http_url(url)


def image_http_command() -> list[str]:
    return [sys.executable, str(Path(__file__).with_name('image_http.py'))]


def fetch_image_bytes(url: str, run=None) -> bytes:
    """Only managed previews use a cancellable, stateless HTTP subprocess."""
    check_preview_cancelled(run)
    if not isinstance(run, (PreviewProcesses, PreviewJob)):
        return fetch_url(url)
    request = json.dumps({'url': url, 'user_agent': http_user_agent()}, ensure_ascii=False).encode('utf-8')
    if len(request) > MAX_REQUEST_BYTES:
        raise ValueError('image HTTP request exceeds 16 KiB limit')
    result = run(
        image_http_command(), input=request, text=False, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=20, max_stdout_bytes=MAX_RESPONSE_BYTES,
    )
    if result.returncode:
        error = result.stderr.decode('utf-8', errors='replace').strip()
        raise RuntimeError(error or 'image HTTP fetch failed')
    check_preview_cancelled(run)
    return result.stdout


def materialize_image(url: str, directory: Path, run=None) -> str:
    check_preview_cancelled(run)
    if url.startswith("poster:"):
        return materialize_video_thumbnail(url.removeprefix("poster:"), directory, run)
    location = urllib.parse.urlparse(url)
    remote = location.scheme in {"http", "https"}
    if location.scheme == "file" and location.netloc.casefold() not in {"", "localhost"}:
        raise ValueError("file image URL must refer to this computer, not a remote file server")
    local = Path(urllib.request.url2pathname(location.path)) if location.scheme == "file" else Path(url)
    digest = hashlib.sha256(url.encode()).hexdigest()
    target = directory / f"{digest}.png"
    with tempfile.TemporaryDirectory(prefix=f"{digest}-", dir=directory) as staging:
        source, prepared = Path(staging) / "source", Path(staging) / "preview.png"
        if not remote and local.is_file():
            with local.open("rb") as image:
                payload = image.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise ValueError("image exceeds 8 MiB input limit")
        else:
            if not remote:
                raise ValueError("image must be a local file or HTTP(S) URL")
            payload = fetch_image_bytes(url, run)
        check_preview_cancelled(run)
        source.write_bytes(payload)
        del payload
        prepare_preview(source, prepared, run)
        check_preview_cancelled(run)
        prepared.replace(target)
    return str(target)


def video_thumbnail_command(url: str) -> list[str]:
    return [
        "yt-dlp",
        "--ignore-config",
        "--no-playlist",
        "--no-progress",
        "--skip-download",
        "--dump-single-json",
        url,
    ]


def materialize_video_thumbnail(url: str, directory: Path, run=None) -> str:
    check_preview_cancelled(run)
    location = urllib.parse.urlsplit(url)
    local = None
    if location.scheme not in {"http", "https"}:
        if location.scheme not in {"", "file"}:
            raise ValueError("video preview must be a local file or HTTP(S) URL")
        if location.scheme == "file" and location.netloc.casefold() not in {"", "localhost"}:
            raise ValueError("file video URL must refer to this computer, not a remote file server")
        local = Path(urllib.request.url2pathname(location.path) if location.scheme == "file" else url).expanduser()
        if not local.is_file():
            raise ValueError("video file missing or not a regular file")
        local = local.resolve()
    digest = hashlib.sha256(url.encode()).hexdigest()
    target = directory / f"{digest}.png"
    with tempfile.TemporaryDirectory(prefix=f"{digest}-", dir=directory) as staging:
        scratch = Path(staging)
        poster = scratch / "poster"
        if local is not None:
            prepare_local_video_poster(local, poster, run)
        else:
            result = (run or subprocess.run)(
                video_thumbnail_command(url),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=20, check=False,
            )
            if result.returncode:
                raise RuntimeError(result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "video thumbnail unavailable")
            check_preview_cancelled(run)
            payload = fetch_image_bytes(thumbnail_url(result.stdout), run)
            check_preview_cancelled(run)
            poster.write_bytes(payload)
            del payload
        prepared = scratch / "preview.png"
        prepare_preview(poster, prepared, run)
        check_preview_cancelled(run)
        prepared.replace(target)
    return str(target)


def reddit_post_id(url: str) -> str:
    parts = [part for part in urllib.parse.urlparse(url).path.split("/") if part]
    try:
        return parts[parts.index("comments") + 1]
    except (ValueError, IndexError):
        return ""


def reddit_comment_id(url: str) -> str:
    parts = [part for part in urllib.parse.urlparse(url).path.split("/") if part]
    try:
        comments_index = parts.index("comments")
        return parts[comments_index + 3] if len(parts) > comments_index + 3 else ""
    except ValueError:
        return ""


def source_parse_check():
    """Share worker-only cancellation and cooperative parsing across feeds."""
    transport = source_transport.current()
    check = None
    if transport is not None:
        transport.check()
        next_yield = time.monotonic() + SOURCE_PREPARE_BURST_SECONDS

        def check():
            nonlocal next_yield
            transport.check()
            if time.monotonic() >= next_yield:
                read_priority.checkpoint()
                transport.check()
                time.sleep(SOURCE_PREPARE_PAUSE_SECONDS)
                transport.check()
                next_yield = time.monotonic() + SOURCE_PREPARE_BURST_SECONDS

    return check


def load_feed(url: str, fetch: Callable[[str], bytes] | None = None, *, response_metadata=None) -> list[dict[str, str]]:
    metadata=response_metadata
    if metadata is None:
        candidate=getattr(fetch,'response_metadata',None)
        metadata=candidate if isinstance(candidate,dict) else {}
    payload = fetch(url) if fetch else fetch_url(url,response_metadata=metadata)
    return enrich_feed_items(rss_sources.parse_feed(payload, check=source_parse_check(),
                                                   base_url=metadata.get('response_url',url)), url)


def enrich_feed_items(items: list[dict[str, str]], url: str) -> list[dict[str, str]]:
    for item in items:
        source = "r/accelerate · live RSS" if url == DEFAULT_FEED else url
        item["source"] = source
        if reddit_post_id(item["url"]):
            item["body"] = clean_reddit_body(item["body"])
        enrich_media(item, fallback_image=item.pop("_feed_image", ""))
        if feed_identity.valid(item.get('_feed_variant_key')):
            # Reddit cleanup can normalize the body after XML parsing. Keep
            # uncached addresses consistent with the final prepared record.
            feed_versions.mark(item)
        if post_id := reddit_post_id(item["url"]):
            item["_reddit_id"] = post_id
    return items


def parse_comment_feed(payload: bytes) -> list[dict[str, object]]:
    atom = "{http://www.w3.org/2005/Atom}"
    root = ET.fromstring(payload)
    comments: list[dict[str, object]] = []
    for entry in root.findall(atom + "entry"):
        link_node = entry.find(atom + "link")
        link = "" if link_node is None else link_node.attrib.get("href", "")
        if not reddit_comment_id(link):
            continue
        author_node = entry.find(atom + "author/" + atom + "name")
        author = "[deleted]" if author_node is None or not author_node.text else author_node.text.strip()
        body = child_text(entry, atom + "content") or child_text(entry, atom + "summary")
        comments.append({"author": author, "body": html_to_text(body), "depth": 0, "url": link})
    return comments


def parse_comments(children: list[dict[str, object]], depth: int = 0) -> list[dict[str, object]]:
    comments: list[dict[str, object]] = []
    for child in children:
        data = child.get("data")
        if not isinstance(data, dict):
            continue
        if child.get("kind") == "more":
            count = data.get("count", 0)
            comments.append({"depth": depth, "more": count if isinstance(count, int) else 0})
            continue
        if child.get("kind") != "t1":
            continue
        comments.append(
            {
                "author": str(data.get("author", "[deleted]")),
                "body": str(data.get("body", "")),
                "score": int(data.get("score", 0)),
                "depth": depth,
            }
        )
        replies = data.get("replies")
        if isinstance(replies, dict):
            reply_data = replies.get("data")
            if isinstance(reply_data, dict) and isinstance(reply_data.get("children"), list):
                comments.extend(parse_comments(reply_data["children"], depth + 1))
    return comments


def reddit_access_token() -> str:
    global _reddit_token
    client_id, client_secret = os.getenv("REDDIT_CLIENT_ID"), os.getenv("REDDIT_CLIENT_SECRET")
    if not client_id or not client_secret:
        return ""
    if _reddit_token and _reddit_token[1] > time.time() + 60:
        return _reddit_token[0]
    credentials = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    payload = json.loads(
        fetch_url(
            "https://www.reddit.com/api/v1/access_token",
            {"Authorization": f"Basic {credentials}", "Content-Type": "application/x-www-form-urlencoded"},
            urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
        )
    )
    token = str(payload.get("access_token", ""))
    if not token:
        raise ValueError("Reddit OAuth did not return an access token")
    _reddit_token = token, time.time() + int(payload.get("expires_in", 3600))
    return token


def load_comments(post_id: str) -> list[dict[str, object]]:
    post_id = urllib.parse.quote(post_id)
    if token := reddit_access_token():
        payload = json.loads(
            fetch_url(
                f"https://oauth.reddit.com/comments/{post_id}?raw_json=1&sort=best",
                {"Authorization": f"Bearer {token}"},
            )
        )
        if not isinstance(payload, list) or len(payload) < 2:
            raise ValueError("Reddit returned an unexpected thread response")
        children = payload[1].get("data", {}).get("children", [])
        if not isinstance(children, list):
            raise ValueError("Reddit returned invalid comment data")
        return parse_comments(children)
    try:
        return parse_comment_feed(fetch_url(f"https://www.reddit.com/comments/{post_id}.rss"))
    except urllib.error.HTTPError as exc:
        if exc.code in {403, 404, 429}:
            raise RuntimeError("Reddit no longer serves comments anonymously. Press o to read them in your browser, or configure Reddit OAuth.") from exc
        raise


def video_command(
    path: str,
    renderer: str,
    pane: MediaPane | None = None,
) -> list[str]:
    if renderer == "native":
        # An explicit GPU-window option avoids serializing frames through the
        # terminal. Request safe hardware decoding, retaining mpv's software
        # fallback for unsupported clips/devices. Never pick this silently.
        return [
            "mpv", "--no-config", "--vo=gpu-next", "--hwdec=auto-safe",
            "--autofit=80%x80%", "--title=Signal Dash video",
            "--cache=yes", "--cache-secs=8", "--really-quiet",
            "--osc=yes", "--osd-level=1", "--input-terminal=yes", "--", path,
        ]
    if renderer == "kitty":
        # A fixed fps=30 duplicates frames from slower clips. Cap the known
        # input rate instead; unknown rates retain the existing 30 fps fallback.
        output = ["--vo=kitty", "--vo-kitty-use-shm=no",
                  "--vf=lavfi=[fps=fps='if(gt(source_fps,0),min(30,source_fps),30)']", "--framedrop=vo"]
        # Bound encoded traffic independently of display size. run_video adds
        # an aspect-preserving terminal placement to each small raster frame.
        output.extend([f"--vo-kitty-width={min(pane.width_px, MAX_RASTER_WIDTH) if pane else MAX_RASTER_WIDTH}",
                       f"--vo-kitty-height={min(pane.height_px, MAX_RASTER_HEIGHT) if pane else MAX_RASTER_HEIGHT}"])
        if pane:
            output.extend(
                [
                    f"--vo-kitty-left={pane.left + 1}",
                    f"--vo-kitty-top={pane.top + 1}",
                    f"--vo-kitty-cols={pane.terminal_cols}",
                    f"--vo-kitty-rows={pane.terminal_rows}",
                    "--vo-kitty-alt-screen=no",
                    "--vo-kitty-config-clear=no",
                ]
            )
    elif renderer == "tct":
        output = ["--vo=tct", "--vo-tct-algo=half-blocks"]
    else:
        raise ValueError("Unknown video renderer")
    return [
        "mpv", "--no-config", "--profile=sw-fast", "--cache=yes", "--cache-secs=8",
        "--really-quiet", "--osc=no", "--osd-level=0", *output, "--", path,
    ]


WIDE_COLUMNS = 96
MIN_COLUMNS = 44
MIN_ROWS = 12


def pane_layout(width: int) -> tuple[int, int]:
    if width < WIDE_COLUMNS:
        return 0, 0  # The focused pane takes the full terminal width.
    sources_end = min(26, max(20, width // 5))
    items_end = sources_end + min(44, max(30, (width - sources_end) * 2 // 5))
    return sources_end, items_end


def terminal_pixel_size(fd: int, cols: int, rows: int) -> tuple[int, int]:
    try:
        _, _, width_px, height_px = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
    except (OSError, ValueError):
        width_px = height_px = 0
    return width_px or cols * 8, height_px or rows * 16


def media_pane(
    terminal_cols: int,
    terminal_rows: int,
    pixel_width: int,
    pixel_height: int,
    left: int,
    top: int,
    cols: int,
    rows: int,
) -> MediaPane:
    return MediaPane(
        left,
        top,
        terminal_cols,
        terminal_rows,
        max(1, pixel_width * cols // terminal_cols),
        max(1, pixel_height * rows // terminal_rows),
        cols,
        rows,
    )


def play_video(
    stdscr: curses.window,
    path: str,
    renderer: str,
) -> str:
    if renderer not in {"kitty", "tct", "native"}:
        return "Unknown video mode. Select 1 for Kitty, 2 for TCT, or 3 for a GPU window."
    # A stale Downloads path used to fail silently: every exit was reported as
    # successful playback. Check local files before handing over the terminal.
    try:
        location = urllib.parse.urlsplit(path)
        if location.scheme not in {"http", "https"}:
            if location.scheme == "file" and location.netloc not in {"", "localhost"}:
                return "Video file URL must refer to this computer, not a remote file server."
            local = Path(urllib.request.url2pathname(location.path) if location.scheme == "file" else path).expanduser()
            if not local.is_file():
                return "Video file missing. Check the source's video path, then press r to reload."
            path = str(local.resolve())
    except (OSError, ValueError, RuntimeError):
        return "Video path is invalid or inaccessible. Check this source's video path."
    if not shutil.which("mpv"):
        return "Video playback needs mpv. Install it with brew install mpv."
    height, width = stdscr.getmaxyx()
    if height < MIN_ROWS or width < MIN_COLUMNS:
        return f"Resize the terminal to at least {MIN_COLUMNS}×{MIN_ROWS} before playing video."
    _, items_end = pane_layout(width)
    pixel_width, pixel_height = terminal_pixel_size(sys.stdout.fileno(), width, height)
    # Keep the last two rows for status and controls, including tall videos.
    pane = media_pane(width, height, pixel_width, pixel_height, items_end + 3, 3, width - items_end - 4, height - 5)
    curses.def_prog_mode()
    set_terminal_mouse(False)
    try:
        if renderer in {"kitty", "native"}:
            if renderer == "kitty":
                # Clear the reader once, including text outside the frame.
                # Native-window playback leaves the current post visible.
                reader_left, reader_width = items_end + 1, width - items_end - 2
                for row in range(2, height - 2):
                    stdscr.addnstr(row, reader_left, " " * reader_width, reader_width)
            stdscr.addnstr(height - 2, 0, " " * (width - 1), width - 1)
            playing = ("Playing in a GPU window · Close video or press q to return"
                       if renderer == "native" else "Playing inline · Kitty · up to 640×360 / 30 fps")
            stdscr.addnstr(height - 2, 1, playing, width - 2, curses.A_DIM)
            controls = (" In video window or here: Space Pause/Resume   ←/→ Seek   q Stop and return "
                        if renderer == "native" else " Space Pause/Resume   ←/→ Seek   q Stop and return ")
            stdscr.addnstr(height - 1, 0, controls.ljust(width - 1), width - 1, curses.A_REVERSE)
            stdscr.refresh()
        else:
            curses.endwin()
        result = run_video(
            video_command(path, renderer, pane if renderer == "kitty" else None),
            pane if renderer == "kitty" else None,
        )
        if result.returncode:
            if renderer == "native":
                return f"GPU window failed (mpv exit {result.returncode}). 1 Kitty / 2 TCT, then v to retry."
            suggestion = " Press V for a GPU window." if renderer == "kitty" else " Check that the file is a playable video."
            return f"Video did not start or failed (mpv exit {result.returncode}).{suggestion}"
        return f"Returned from {renderer.upper()} playback."
    except VideoOutputStalled:
        return "Terminal video stalled. Press V for GPU or 2 then v for TCT."
    except VideoOutputError:
        return "Inline video output failed. Press V for a GPU window."
    except OSError:
        return "Could not launch mpv. Check its installation and the video file permissions."
    except curses.error:
        return "Terminal changed size before playback. Resize it and press v to retry."
    except KeyboardInterrupt:
        return "Video stopped."
    finally:
        clear_terminal_graphics()
        curses.reset_prog_mode()
        # mpv's terminal VOs disable mouse reporting and show the cursor on
        # exit. Curses' saved termios mode does not restore these escape modes.
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        stdscr.keypad(False)
        set_terminal_mouse(True)
        stdscr.clearok(True)
        stdscr.clear()


def clear_terminal_graphics() -> None:
    sys.stdout.write("\033_Ga=d,d=A\033\\")
    sys.stdout.flush()


def set_terminal_mouse(enabled: bool) -> None:
    suffix = "h" if enabled else "l"
    sys.stdout.write(f"\033[?1000{suffix}\033[?1006{suffix}")
    sys.stdout.flush()


class InlineImage:
    def __init__(self) -> None:
        self.key: tuple[str, MediaPane] | None = None

    def show(self, path: str, pane: MediaPane) -> bool:
        if self.key == (path, pane):
            return True
        self.clear()
        try:
            sys.stdout.write(kitty_image_command(path, pane))
            sys.stdout.flush()
        except (OSError, ValueError):
            clear_terminal_graphics()
            return False
        self.key = path, pane
        return True

    def clear(self) -> None:
        if self.key:
            clear_terminal_graphics()
        self.key = None


def kitty_image_constraint(image_width: int, image_height: int, pane: MediaPane) -> str:
    if image_width * pane.height_px >= image_height * pane.width_px:
        return f"c={pane.display_cols}"
    return f"r={pane.display_rows}"


def kitty_image_command(path: str, pane: MediaPane) -> str:
    payload = base64.standard_b64encode(os.fsencode(path)).decode("ascii")
    constraint = kitty_image_constraint(*png_dimensions(path), pane)
    return (
        f"\0337\033[{pane.top + 1};{pane.left + 1}H"
        f"\033_Ga=T,f=100,t=f,{constraint},C=1,q=2;{payload}\033\\"
        "\0338"
    )


def preview_header_lines(
    source: str, sender: str, age: str, title: str, media: str, width: int, reason: str = "",
    preview_error: str = "",
    media_rows: int = INLINE_IMAGE_ROWS,
    headline_match: str = "",
    brief_reason: str = "",
) -> tuple[tuple[str, int], ...]:
    hint = (f"Article match: {headline_match.removeprefix('article:')}" if headline_match.startswith('article:')
            else f"Headline match: {headline_match}" if headline_match else '')
    metadata = " · ".join(filter(None, (hint, source,
                                       sender, age, "filtered" if reason else "")))
    lines: list[tuple[str, int]] = [(metadata, curses.A_DIM)]
    lines.extend((line, curses.A_DIM) for line in cell_text.wrap(brief_reason, width))
    lines.append(("", curses.A_NORMAL))
    lines.extend((line, curses.A_BOLD) for line in cell_text.wrap(title, width))
    if media:
        lines.append((media, curses.A_DIM | curses.A_BOLD))
        if preview_error:
            lines.extend((line, curses.A_DIM) for line in textwrap.wrap(preview_error, width))
        elif media_rows:
            lines.extend([("", curses.A_NORMAL)] * (media_rows + 1))
    if media and not preview_error and not media_rows:
        lines.append(("", curses.A_NORMAL))
    else:
        lines.extend([("", curses.A_NORMAL), ("─" * width, curses.A_DIM), ("", curses.A_NORMAL)])
    if reason:
        lines.extend((line, curses.A_DIM) for line in textwrap.wrap(f"Filter match: {reason}. f toggles filtered posts; saved posts stay visible.", width))
        lines.append(("", curses.A_NORMAL))
    return tuple(lines)


@byte_lru_cache(maxsize=64, max_bytes=PREVIEW_CACHE_BYTES)
def formatted_preview_lines(
    source: str, sender: str, age: str, title: str, body: str, media: str, width: int, reason: str = "",
    preview_error: str = "",
    media_rows: int = INLINE_IMAGE_ROWS,
    headline_match: str = "",
    brief_reason: str = "",
) -> tuple[tuple[str, int], ...]:
    lines = list(preview_header_lines(source, sender, age, title, media, width, reason, preview_error, media_rows,
                                      headline_match, brief_reason))
    for paragraph in html_to_text(body).splitlines():
        lines.extend((line, curses.A_NORMAL) for line in (cell_text.wrap(paragraph, width) or [""]))
        lines.append(("", curses.A_NORMAL))
    return tuple(lines)


def preview_arguments(item: dict[str, str], width: int, *, resolve_body: bool = True, preview_error: str = "", media_rows: int = INLINE_IMAGE_ROWS, media_expanded: bool = False) -> tuple:
    age = relative_timestamp(item.get("published", ""))
    if item.get("_kind") == "model" and age:
        age = "repo created " + age
    elif item.get("_kind") == "filing" and age:
        age = item.get("_sec_date_kind", "filed") + " " + age
    body = item_body(item) if resolve_body else item_body_key(item)
    media = ' '.join(control.label for _, control in media_control_spans(item, width, expanded=media_expanded)) or media_label(item)
    if item.get("_kind") == "feed" and not body.strip() and not media and item.get("url"):
        body = "Headline-only feed. Open original to read the article."
    return (
        item.get("source", ""),
        item.get("sender") or item.get("author", ""),
        age,
        item.get("title", "Untitled"),
        body,
        media,
        width,
        item.get("_filter_reason", ""),
        preview_error,
        media_rows,
        ('article:' + item['_finance_match'] if item.get('_finance_match') and not financial_signals.headline_match(item.get('title', ''))
         and financial_signals.article_match(item) == item['_finance_match'] else item.get('_finance_match', '') or item.get('_model_match', '')),
        item.get('_brief_reason', ''),
    )


def preview_lines(item: dict[str, str], width: int, *, preview_error: str = "", media_rows: int = INLINE_IMAGE_ROWS, media_expanded: bool = False) -> tuple[tuple[str, int], ...]:
    return formatted_preview_lines(*preview_arguments(item, width, preview_error=preview_error, media_rows=media_rows, media_expanded=media_expanded))


def preview_failure_hint(item: dict[str, str]) -> str:
    action = "v plays video; " if item.get("video") else "Open original; " if item.get("url") else ""
    return "Preview unavailable. " + action + "r refreshes."


def preview_image_row(item: dict[str, str], width: int) -> int:
    return 4 + len(cell_text.wrap(item.get("title", "Untitled"), width)) + len(cell_text.wrap(item.get('_brief_reason', ''), width))


def inline_image_rows(item: dict[str, str], width: int, visible_rows: int, *, expanded: bool = False) -> int:
    # Leave three rows for context after the title, media label and spacing.
    # The formatter and graphics placement share this budget, including resize.
    available = visible_rows - preview_image_row(item, width) - 6
    rows = available if expanded else min(INLINE_IMAGE_ROWS, available)
    return rows if rows >= 3 else 0


def can_expand_image(item: dict[str, str], width: int, visible_rows: int) -> bool:
    rows = inline_image_rows(item, width, visible_rows, expanded=True)
    return bool(rows and (width > INLINE_IMAGE_COLS or rows > inline_image_rows(item, width, visible_rows)))


def reader_action_at(x: int, left: int) -> int:
    for index, (_, label) in enumerate(READER_ACTIONS):
        if left <= x < left + len(label):
            return index
        left += len(label) + 2
    return -1


def activate_reader_action(item: dict[str, str], index: int) -> str:
    url = item.get("url", "")
    if not url:
        return "No link on this item."
    if READER_ACTIONS[index][0] == "open":
        return "Opened the original link." if webbrowser.open(url) else "Could not open a browser. y copies the link instead."
    if shutil.which("pbcopy"):
        subprocess.run(["pbcopy"], input=url.encode(), check=False)
        return "Copied the complete original URL."
    return "Clipboard command unavailable."


def inline_image_pane(
    item: dict[str, str],
    preview_width: int,
    preview_scroll: int,
    visible_rows: int,
    terminal_cols: int,
    terminal_rows: int,
    pixel_width: int,
    pixel_height: int,
    preview_left: int,
    *,
    expanded: bool = False,
) -> MediaPane | None:
    row = preview_image_row(item, preview_width) - preview_scroll
    rows = inline_image_rows(item, preview_width, visible_rows, expanded=expanded)
    if not current_media_url(item) or preview_scroll or not rows:
        return None
    return media_pane(
        terminal_cols,
        terminal_rows,
        pixel_width,
        pixel_height,
        preview_left,
        row + 3,
        preview_width if expanded else min(INLINE_IMAGE_COLS, preview_width),
        rows,
    )


def reader_tabs(item: dict[str, str], preview_mode: str, source_type: str = "") -> str:
    if item.get("_kind") == "health":
        return "[SOURCE HEALTH]"
    if item.get("_kind") == "model":
        return "[MODEL REPOSITORY]"
    if item.get("_kind") == "filing":
        return "[SEC FILING]"
    if item.get("_kind") == "release-note":
        return {'model':'[MODEL UPDATE]', 'product':'[PRODUCT UPDATE]'}.get(item.get('_release_scope'), '[API UPDATE]')
    if item.get("_reddit_id"):
        return "[POST]  COMMENTS" if preview_mode == "post" else " POST  [COMMENTS]"
    if source_type == "gmail" or item.get("_kind") == "gmail":
        return "[EMAIL]"
    if source_type == "local" or item.get("video"):
        return "[VIDEO]"
    return "[ARTICLE]" if item.get("_kind") == "feed" else "[ITEM]"


def pane_for_x(x: int, width: int, focus: str = "preview") -> str:
    if width < WIDE_COLUMNS:
        return focus
    sources_end, items_end = pane_layout(width)
    if x <= sources_end:
        return "sources"
    if x <= items_end:
        return "items"
    return "preview"


def coalesce_sgr_wheel(
    reader: InputReader, initial: MouseEvent, width: int | None = None
) -> tuple[int, int | MouseEvent | None]:
    total = initial.wheel
    try:
        for _ in range(8):
            # Stop consuming before the redraw cap. Clamping after reading
            # more packets used to discard movement from fast wheel bursts.
            if abs(total) >= 18:
                break
            key = reader.read(0)
            if key == -1:
                break
            if not isinstance(key, MouseEvent) or not key.wheel or key.wheel * total < 0:
                return max(-18, min(18, total)), key
            if width is not None and pane_for_x(key.x, width) != pane_for_x(initial.x, width):
                return max(-18, min(18, total)), key
            total += key.wheel
    finally:
        reader.window.timeout(-1)
    return max(-18, min(18, total)), None


@byte_lru_cache(maxsize=16, max_bytes=COMMENT_LAYOUT_CACHE_BYTES)
def formatted_comment_lines(
    comments: tuple[tuple[str, str, int | None, int, int | None], ...], width: int
) -> tuple[tuple[str, int], ...]:
    if not comments:
        return (("No comments yet.", curses.A_DIM),)
    lines: list[tuple[str, int]] = []
    for author, body, score, depth, more in comments:
        indent = "  " * min(depth, 6)
        available = max(10, width - len(indent))
        if more is not None:
            lines.append((f"{indent}▶ {more} more replies", curses.A_DIM))
            lines.append(("", curses.A_NORMAL))
            continue
        header = f"{indent}{author}"
        if score is not None:
            header += f" · {score} points"
        lines.append((header, curses.A_BOLD))
        for paragraph in body.splitlines() or [""]:
            lines.extend((indent + line, curses.A_NORMAL) for line in (textwrap.wrap(paragraph, available) or [""]))
        lines.append(("", curses.A_NORMAL))
    return tuple(lines)


def comment_signature(comments: list[dict[str, object]]) -> tuple:
    return tuple(
        (
            str(comment.get("author", "[deleted]")),
            str(comment.get("body", "")),
            int(comment["score"]) if "score" in comment else None,
            int(comment.get("depth", 0)),
            int(comment["more"]) if "more" in comment else None,
        )
        for comment in comments
    )


def comment_lines(comments: list[dict[str, object]], width: int) -> tuple[tuple[str, int], ...]:
    return formatted_comment_lines(comment_signature(comments), width)


class ReaderLayout:
    """Keep just the current complete layout, even if too large for reuse.

    This active-reader state is separate from bounded historical memoization.
    It prevents oversized articles from being wrapped again on every scroll.
    """

    def __init__(self, *, worker_factory=None) -> None:
        self.key: tuple | None = None
        self.lines: tuple[tuple[str, int], ...] = ()
        self._body_start = 0
        self._body_reusable = False
        self.pending = False
        self.readable = False
        self._preparation = reader_work.BodyPreparation(worker_factory, reader_body_text) if worker_factory else None

    def clear(self) -> None:
        self.key, self.lines = None, ()
        self._body_start = 0
        self._body_reusable = False
        self.pending, self.readable = False, False
        if self._preparation:
            self._preparation.clear()

    def close(self) -> None:
        self.clear()
        if self._preparation:
            self._preparation.close()

    def poll(self) -> bool:
        ready = self._preparation.poll() if self._preparation else False
        return bool(self.pending and ready)

    @property
    def preparing(self) -> bool:
        preparation = self._preparation
        return bool(self.pending or preparation and preparation.worker and preparation.worker.pending)

    def _async_render(self, key, item, width, metadata):
        preparation = self._preparation
        hint = ('Headline-only feed. Open original to read the article.'
                if item.get('_kind') == 'feed' and not metadata[5] and item.get('url') else '')
        stamp = key[2], metadata[4], width, hint
        if preparation.stamp != stamp:
            preparation.clear()
            job = reader_work.request(item, width, hint)
            if job is None:
                return False
            try:
                preparation.start(stamp, job)
            except (OSError, RuntimeError):
                preparation.clear()
                self.key, self.pending, self.readable = key, False, False
                self._body_reusable, self._body_start = False, 0
                self.lines = preview_header_lines(*metadata[:4], *metadata[5:]) + tuple((line, curses.A_DIM) for line in textwrap.wrap(
                    'Article preparation unavailable. Select it again or press r to refresh.', width))
                return True
        preparation.poll()
        header = preview_header_lines(*metadata[:4], *metadata[5:])
        if preparation.outcome is not None:
            outcome = preparation.outcome
            self.lines = header + outcome.lines
            self.pending, self.readable = False, outcome.readable
            self._body_start, self._body_reusable = len(header), outcome.reusable
            preparation.clear()
        else:
            self.lines = header + tuple((line, curses.A_DIM) for line in textwrap.wrap(
                'Preparing full article… You can keep navigating; q quits.', width))
            self.pending, self.readable = True, False
            self._body_start, self._body_reusable = 0, False
        self.key = key
        return True

    def render(self, item: dict[str, str], comments: list[dict[str, object]], mode: str, width: int, *, preview_error: str = "", media_rows: int = INLINE_IMAGE_ROWS, media_expanded: bool = False) -> tuple[tuple[str, int], ...]:
        if mode != 'comments' and width <= 0:
            self.clear()
            raise ValueError('reader width must be positive')
        metadata = (comment_signature(comments), width) if mode == "comments" else preview_arguments(item, width, resolve_body=False, preview_error=preview_error, media_rows=media_rows, media_expanded=media_expanded)
        key = (mode, metadata, item.get("_body_ref") if mode != "comments" else None)
        if key != self.key or self.pending:
            if (mode != 'comments' and self._body_reusable and self.key is not None and self.key[0] == mode
                    and self.key[2] is key[2] and self.key[1][4] == metadata[4]
                    and self.key[1][6] == width):
                # Only header metadata changed. Reuse this active body's lines,
                # not a second cache or another item's/body reference's text.
                # Media/error/title changes can move the body to a new row.
                header = preview_header_lines(*metadata[:4], *metadata[5:])
                lines = header + self.lines[self._body_start:]
                self._body_start = len(header)
            elif mode != 'comments' and self._preparation and self._async_render(key, item, width, metadata):
                return self.lines
            else:
                self.clear()
                arguments = metadata if mode == "comments" else preview_arguments(item, width, preview_error=preview_error, media_rows=media_rows, media_expanded=media_expanded)
                lines = (formatted_comment_lines if mode == "comments" else formatted_preview_lines)(*arguments)
                self.readable = True
                if mode != 'comments':
                    self._body_start = len(preview_header_lines(*arguments[:4], *arguments[5:]))
                    # Do not indefinitely reuse a transient body-load failure
                    # (or a substituted headline-only hint) as archived content.
                    reference = key[2]
                    self._body_reusable = not isinstance(reference, BodyReference) or body_digest(arguments[4]) == reference.digest
            self.key, self.lines = key, lines
        return self.lines


def content_cache_stats() -> dict[str, dict[str, int]]:
    return {function.__name__: function.cache_stats() for function in
            (html_details, timestamp_seconds, filter_values, formatted_preview_lines, formatted_comment_lines)}


def clear_content_caches() -> None:
    for function in (html_details, timestamp_seconds, filter_values, formatted_preview_lines, formatted_comment_lines):
        function.cache_clear()


def move_vertical(
    focus: str,
    source_selected: int,
    item_selected: int,
    preview_scroll: int,
    delta: int,
    source_count: int,
    item_count: int,
    max_scroll: int,
) -> tuple[int, int, int]:
    if focus == "sources":
        return max(0, min(source_count - 1, source_selected + delta)), 0, 0
    if focus == "items":
        return source_selected, max(0, min(item_count - 1, item_selected + delta)), 0
    return source_selected, item_selected, max(0, min(max_scroll, preview_scroll + delta))


def tab_target(focus: str, preview_mode: str, backward: bool, comments_available: bool) -> tuple[str, str]:
    states = [("sources", "post"), ("items", "post"), ("preview", "post")]
    if comments_available:
        states.append(("preview", "comments"))
    current = (focus, preview_mode if focus == "preview" else "post")
    index = states.index(current) if current in states else 0
    return states[(index + (-1 if backward else 1)) % len(states)]


def horizontal_target(focus: str, reader_action: int, delta: int, has_url: bool) -> tuple[str, int]:
    if focus == "preview" and delta < 0 and reader_action >= 0:
        return focus, reader_action - 1
    if focus == "preview" and delta > 0 and has_url:
        return focus, min(len(READER_ACTIONS) - 1, reader_action + 1)
    panes = ["sources", "items", "preview"]
    return panes[max(0, min(2, panes.index(focus) + delta))], -1


def prompt_search(stdscr: curses.window) -> str | None:
    """Enter returns the query (empty clears); Esc or a resize returns None."""
    height, width = stdscr.getmaxyx()
    label, value = " Search / ", ""
    room = width - len(label) - 2
    if height < 2 or room <= 0:
        return None
    try:
        stdscr.addnstr(height - 2, 0, label.ljust(width - 1), width - 1, curses.A_REVERSE)
        stdscr.addnstr(height - 1, 0, " Enter Search  Esc Cancel  Empty clears the search".ljust(width - 1), width - 1, curses.A_DIM)
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        # The main input loop polls background work. A search needs to wait
        # for a key instead of treating that short timeout as an empty query.
        stdscr.timeout(-1)
        while True:
            stdscr.addnstr(height - 2, len(label), cell_text.pad(value, room), room, curses.A_REVERSE)
            stdscr.move(height - 2, len(label) + cell_text.cells(value))
            stdscr.refresh()
            key = stdscr.get_wch()
            if key == curses.KEY_RESIZE or stdscr.getmaxyx() != (height, width):
                return None
            if key in ("\n", "\r", curses.KEY_ENTER):
                return value.strip()
            if key == "\x1b":
                # A lone Esc cancels. Mouse reports and arrow keys also start
                # with Esc, but their remaining bytes are already waiting.
                stdscr.timeout(25)
                try:
                    stdscr.get_wch()
                except curses.error:
                    return None
                try:
                    while True:
                        stdscr.get_wch()
                except curses.error:
                    stdscr.timeout(-1)
            elif key in ("\x7f", "\b", curses.KEY_BACKSPACE):
                value = value[:-1]
            elif key == "\x15":  # Ctrl-U
                value = ""
            elif isinstance(key, str) and key.isprintable() and cell_text.cells(value + key) <= room:
                value += key
    except curses.error:
        return None  # A resize can interrupt the prompt; retain the old query.
    finally:
        try:
            curses.curs_set(0)
        except curses.error:
            pass


def controls_text(width: int, focus: str, item: dict[str, str], group_toggle: bool = False, author_available: bool = False, preview_mode: str = "post", undo_available: bool | str = False) -> str:
    if width < WIDE_COLUMNS:
        navigation = {'sources': '↑↓ Source  → Items', 'items': '← Back  ↑↓ Select  → Read',
                      'preview': '← Items  ↑↓ Scroll'}[focus]
        next_action = 'Space Group' if group_toggle else 'V GPU' if item.get('video') else '? Help'
        if undo_available:
            next_action = 'z Undo'
        return f' {navigation}  {next_action}  q Quit '
    action = 'Group' if group_toggle else {"sources": "Source", "items": "Select", "preview": "Scroll"}[focus]
    enter = "Enter Read" if item.get("_kind") == "health" else "Enter Open"
    parts = ["Tab/⇧Tab Pane" if width >= 120 else "Tab Pane", f"↑↓ {action}", enter, "/ Search", "f Filters", "i Health", "r Refresh", "? Help", "q Quit"]
    if group_toggle:
        parts[2:3] = ['Space Expand/collapse', 'Enter Feed']
        if width < 120:
            parts = ['Tab Pane', '↑↓ Group', 'Space Expand/collapse', 'Enter Feed', 'r Refresh', '? Help', 'q Quit']
    if author_available and not group_toggle:
        if width < 120:
            parts.remove('r Refresh')
        parts.insert(3, 'a Authors')
    if undo_available:
        parts.insert(3, 'z Undo read' if undo_available == 'read' else 'z Undo hide')
        # Recovery stays discoverable even when the terminal is narrow.
        for label in ('r Refresh', 'i Health', 'f Filters'):
            if len('  '.join(parts)) + 2 > width - 1 and label in parts:
                parts.remove(label)
    optional = [] if group_toggle or item.get("_kind") == "health" else ["m Read s Save x Hide"]
    if item.get("url") and not group_toggle:
        optional.append("→ Actions")
    if not group_toggle and focus == "preview" and preview_mode == "post" and len(item_images(item)) > 1:
        optional.insert(0, "[] Images")
    if item.get("video") and not group_toggle:
        optional.append("v Video  V GPU")
    for label in optional:
        candidate = parts[:-2] + [label] + parts[-2:]
        if len("  ".join(candidate)) + 2 <= width - 1:
            parts = candidate
    return " " + "  ".join(parts) + " "


def list_heading(source: dict[str, str], width: int, search_query: str = "", include_filtered: bool = False) -> str:
    """Prioritize collection identity and state before optional scope detail."""
    budget = max(0, width - 2)  # The header's existing leading/trailing spaces.
    def fit(text, size):
        return text if len(text) <= size else text[:max(0, size - 1)] + ("…" if size else "")
    health = source.get("view") == "health"
    title = "FETCH / SOURCE" if health else source["title"].upper()
    primary = title + (f" /{search_query}" if search_query else "")
    count = int(source.get("_filtered_count", "0"))
    state = " NEWEST" if health else " · ALL POSTS" if include_filtered else f" · {count} FILTERED" if count else ""
    scope = ('PAUSED' if source_groups.paused(source) else source_groups.scope_label(source)) if not health else ""
    complete = primary + (f" · {scope}" if scope else "") + state
    if len(complete) <= budget:
        return primary.ljust(budget - len(state)) + state if health else complete
    # Scope is supplemental; it must never consume the collection's name.
    if budget - len(state) < min(6, len(title)) and not health:
        state = " · ALL" if include_filtered else " · FILTERED" if count else ""
    state = fit(state, budget)
    room = max(0, budget - len(state))
    if search_query and len(primary) > room and room >= 3:
        title_room = min(len(title), max(1, room // 2))
        primary = fit(title, title_room) + " " + fit(f"/{search_query}", room - title_room - 1)
    else:
        primary = fit(primary, room)
    return primary.ljust(room) + state if health else primary + state


def draw(
    stdscr: curses.window,
    sources: list[dict[str, str]],
    source_selected: int,
    items: list[dict[str, str]],
    item_selected: int,
    preview_scroll: int,
    status: str,
    focus: str,
    preview_mode: str,
    comments: list[dict[str, object]] | None,
    reader_action: int = -1,
    search_query: str = "",
    include_filtered: bool = False,
    reader_layout: ReaderLayout | None = None,
    search_pending: bool = False,
    search_error: str = "",
    sidebar: source_groups.Sidebar | None = None,
    author_panel: AuthorPanel | None = None,
    preview_error: str = "",
    undo_available: bool | str = False,
    question: bool = False,
    restart_notice: str = "",
    flush: bool = True,
    metadata_pending: bool = False,
    metadata_error: str = '',
    metadata_count: int | None = None,
    media_expanded: bool = False,
    sources_top: int | None = None,
    items_top: int | None = None,
    retained_item: dict[str, str] | None = None,
) -> int:
    stdscr.erase()
    height, width = stdscr.getmaxyx()
    if height < MIN_ROWS or width < MIN_COLUMNS:
        if reader_layout is not None:
            reader_layout.clear()
        message = f"Resize to at least {MIN_COLUMNS}×{MIN_ROWS}"
        if height and width > 1:
            stdscr.addnstr(height // 2, max(0, (width - len(message)) // 2), message, width - 1, curses.A_BOLD)
        if flush:stdscr.refresh()
        return 0

    sources_end, items_end = pane_layout(width)
    compact = width < WIDE_COLUMNS
    source_width = width - 1 if compact else sources_end
    reader_shown = not compact or focus == 'preview'
    source = sources[source_selected]
    selected_item = items[item_selected] if items else retained_item or {}
    tabs = '[AUTHOR FILTERS]' if author_panel is not None else reader_tabs(selected_item, preview_mode, source.get("type", ""))
    item_width = width - 4 if compact else items_end - sources_end - 3
    health_list = source.get("view") == "health"
    heading = list_heading(source, item_width, search_query, include_filtered)
    headers = [
        (1, source_width - 2, " SOURCES ", "sources"),
        (
            sources_end + 2,
            item_width,
            f" {heading} ",
            "items",
        ),
        (items_end + 2, width - items_end - 3, f" {tabs} ", "preview"),
    ]
    for left, size, label, pane_focus in headers:
        if compact and focus != pane_focus:
            continue
        stdscr.addnstr(
            0,
            left,
            label.ljust(size),
            size,
            curses.A_BOLD | (curses.A_REVERSE if focus == pane_focus else 0),
        )
    stdscr.hline(1, 0, curses.ACS_HLINE, width - 1)
    if not compact:
        stdscr.vline(2, sources_end, curses.ACS_VLINE, height - 4)
        stdscr.vline(2, items_end, curses.ACS_VLINE, height - 4)

    visible = height - 4
    if compact and focus != 'sources':
        source_rows = ()
    elif sidebar:
        sidebar.reveal(source_selected)
        source_rows = sidebar.window(source_selected, visible, sources_top)
    else:
        source_start = source_groups.viewport_start(source_selected, len(sources), visible, sources_top)
        source_rows = [source_groups.SidebarRow(candidate['title'], source_start + index)
                       for index, candidate in enumerate(sources[source_start:source_start + visible])]
    for row, entry in enumerate(source_rows, start=2):
        if entry.index is None:
            stdscr.addnstr(row, 2, entry.label, source_width - 3, curses.A_DIM)
            continue
        index = entry.index
        listed_source = sources[index]
        listed_items = listed_source.get('_items', [])
        if isinstance(listed_items, queue_store.QueueRows):
            unread = listed_items.unread_count
        elif '_queue_unread' in listed_source:
            unread = int(listed_source['_queue_unread'])
        else:
            if listed_source.get("type") != "combined":
                cached_display = listed_source.get("_display_items")
                listed_items = cached_display if cached_display is not None else deduplicate_items(listed_items)
            unread = sum(item.get("_read") != "1" for item in listed_items)
        suffix = str(unread) if unread else ""
        members = (source_groups.refresh_members(listed_source, sources) if source_groups.topic_key(listed_source.get('view', ''))
                   else [listed_source] if listed_source.get('type') != 'combined' else [])
        states = {source_health_status(member) for member in members}
        badge = "! " if any(member.get('_error') and not source_groups.paused(member) for member in members) else "* " if states & {"UPDATING", "QUEUED"} else "~ " if states & {"OVERDUE", "NEVER", "UNKNOWN"} else ""
        disclosure = ('v ' if index in sidebar.expanded else '> ') if sidebar and index in sidebar.children else ''
        label = '  ' * entry.depth + disclosure + badge + entry.label
        label = cell_text.clip(label, max(1, source_width - len(suffix) - 4))
        line = f" {label}{suffix.rjust(max(1, source_width - cell_text.cells(label) - 3))} "
        style = (curses.A_REVERSE if focus == "sources" else curses.A_BOLD) if index == source_selected else curses.A_NORMAL
        stdscr.addnstr(row, 1, cell_text.pad(line, source_width - 2), source_width - 2, style)

    item_start = source_groups.viewport_start(item_selected, len(items), visible, items_top)
    list_rows = () if compact and focus != 'items' else items[item_start : item_start + visible]
    for row, item in enumerate(list_rows, start=2):
        index = item_start + row - 2
        icons = item_status_icons(item)
        timestamp = (item.get("_health_age", "") if item.get("_kind") == "health"
                     else item.get("_brief_age") or relative_timestamp(item.get("published", "")))
        title_width = max(1, item_width - len(icons) - len(timestamp) - (2 if timestamp else 1))
        label = f"{icons} {cell_text.clip(item.get('title', 'Untitled'), title_width)}"
        if timestamp:
            label = cell_text.pad(label, item_width - len(timestamp) - 1) + " " + timestamp
        style = (curses.A_REVERSE if focus == "items" else curses.A_BOLD) if index == item_selected else curses.A_NORMAL
        stdscr.addnstr(row, sources_end + 2, cell_text.pad(label, item_width), item_width, style)

    preview_width = width - items_end - 4
    empty_title = "Searching…" if search_pending else "Search unavailable" if search_error else "No matching items"
    empty_body = ("Searching complete article content in the background. / changes or clears the query; q quits."
                  if search_pending else search_error or "Clear / Search, press f to show filtered posts, or r to refresh this source.")
    if source.get('view') == brief.VIEW and not search_query:
        empty_title = 'No matching updates in the past 24 hours'
        if not selected_item and reader_shown:
            ready = source_groups.refresh_members(source, sources)
            now = time.time()
            checks = [member['_refreshed_at'] for member in ready if member.get('_refreshed_at')]
            valid = [value for value in checks if health_age(value, now) not in {'invalid', 'future', 'no date'}]
            oldest = min(valid, key=float, default='')
            checked = f'Oldest successful check {health_timestamp(oldest, now)}.' if oldest else 'No successful feed checks recorded.'
            behind = sum(source_health_status(member, now) in {'OVERDUE', 'NEVER', 'UNKNOWN', 'ERROR'} for member in ready)
            attention = f' {behind} of {len(ready)} feeds need attention.' if behind else ''
            empty_body = f'{checked}{attention}\ni Source health lists individual checks. r Refresh.'
    if source.get('view') in source_groups.UPDATE_VIEWS and not search_pending and not search_error and not search_query:
        group = source_groups.topic_key(source['view'])
        label = next((label for _, label, _ in source_groups.topics(sources) if label.casefold() == group), group)
        empty_title = 'No unread cached updates'
        empty_body = f'Unread items from {label} appear here. Open that collection for read items, or r to refresh its sources. This is not a complete-coverage guarantee.'
        if source['view'] == 'ai-updates':
            empty_body = ('Unread AI labs & APIs items and model-announcement headline matches from Business & finance appear here. '
                          'Matches use local rules and can be wrong or miss news. Open the original collections for read items; r refreshes both groups. '
                          'This is not a complete-coverage guarantee.')
        elif source['view'] == 'finance-updates':
            empty_body = ('Unread Business & finance items and funding, earnings, acquisition or investment headline matches from AI labs & APIs appear here. '
                          'Matches use local rules and can be wrong or miss news. Open the original collections for read items; r refreshes both groups. '
                          'This is not a complete-coverage guarantee.')
    if metadata_pending or metadata_error:
        empty_title='Cached items unavailable' if metadata_error else 'Loading cached items…'
        empty_body=metadata_error or 'Loading titles and content addresses. Arrows and mouse navigation remain available; q quits.'
    item = selected_item or {"source": source["title"], "title": empty_title, "body": empty_body}
    preview_visible = visible - 2 if item.get("url") and author_panel is None else visible
    media_rows = inline_image_rows(item, preview_width, preview_visible, expanded=media_expanded) if media_label(item) else INLINE_IMAGE_ROWS
    lines = (() if not reader_shown else
             author_panel.render(preview_width, visible) if author_panel is not None else
             preview_lines(item, preview_width) if (metadata_pending or metadata_error) and not retained_item else
             reader_layout.render(item, comments or [], preview_mode, preview_width, preview_error=preview_error, media_rows=media_rows, media_expanded=media_expanded) if reader_layout is not None
             else comment_lines(comments or [], preview_width) if preview_mode == "comments" else preview_lines(item, preview_width, preview_error=preview_error, media_rows=media_rows, media_expanded=media_expanded))
    max_scroll = max(0, len(lines) - preview_visible) if reader_shown else preview_scroll
    preview_scroll = min(preview_scroll, max_scroll)
    for row, (line, style) in enumerate(lines[preview_scroll : preview_scroll + preview_visible], start=2):
        stdscr.addnstr(row, items_end + 2, cell_text.clip(line, preview_width), preview_width, style)
    toolbar_row = preview_image_row(item, preview_width) - preview_scroll
    if (reader_shown and author_panel is None and preview_mode == 'post' and not metadata_pending and not metadata_error
            and 2 <= toolbar_row < 2 + preview_visible):
        for left, control in media_control_spans(item, preview_width, expanded=media_expanded,
                                               can_expand=media_expanded or not preview_error and can_expand_image(item, preview_width, preview_visible)):
            style = curses.A_BOLD if control.key is not None and control.enabled else curses.A_DIM
            stdscr.addnstr(toolbar_row, items_end + 2 + left, control.label, len(control.label), style)
    if reader_shown and item.get("url") and author_panel is None:
        left = items_end + 2
        for index, (_, label) in enumerate(READER_ACTIONS):
            style = curses.A_BOLD | (curses.A_REVERSE if focus == "preview" and reader_action == index else 0)
            stdscr.addnstr(height - 3, left, label, min(len(label), width - left - 1), style)
            left += len(label) + 2

    total=metadata_count if metadata_count is not None else len(items)
    position = f"{item_selected + 1}/{total}" if total else "0/0"
    if not question and (warnings := warning_label(sources, width)):
        status = f"{warnings} | {status}"
    status_left, status_room = 1, width - len(position) - 3
    if restart_notice:
        prefix = restart_notice + " | "
        size = min(len(prefix), status_room)
        stdscr.addnstr(height - 2, status_left, prefix, size, curses.A_BOLD)
        status_left, status_room = status_left + size, status_room - size
    stdscr.addnstr(height - 2, status_left, status, status_room, curses.A_DIM)
    stdscr.addnstr(height - 2, width - len(position) - 1, position, len(position), curses.A_DIM)
    controls = (' ↑↓ Select  Enter Mute/unmute  Esc Back  q Quit ' if author_panel is not None else
                controls_text(width, focus, item, bool(sidebar and focus == 'sources' and source_selected in sidebar.children),
                              author_mutes.owner(source, item, sources) is not None, preview_mode=preview_mode,
                              undo_available=undo_available))
    if author_panel is not None:
        if author_panel.error or not author_panel.choices:
            controls = ' Esc Back  q Quit '
        elif author_panel.choices[author_panel.selected].action == 'configured':
            controls = ' ↑↓ Select  In TOML (read-only)  Esc Back  q Quit '
    stdscr.addnstr(height - 1, 0, controls.ljust(width - 1), width - 1, curses.A_REVERSE)
    if flush:stdscr.refresh()
    return max_scroll


def help_lines(renderer: str) -> tuple[str, ...]:
    lines = [
        "Today             Published in the past 24 hours",
        "Collections       Member sources, all cached dates",
        "Brief Recent public updates and practical tips; / searches titles",
        "AI/Finance updates Unread topic items + labeled cross-feed hints",
        "f                 Show / hide filtered posts (reversible)",
        "a                 Reddit author filters (Enter changes; Esc back)",
        "i                 Source health / return to previous view",
        "! failed · ~ overdue/unfetched/unknown · * queued/updating",
        "Click              Focus/select or activate reader buttons",
        "Double-click item  Focus the selected item or play its video",
        "Mouse wheel        Scroll without changing selection",
        "Compact window    Shows one pane at a time. Use ←/→ or Tab.",
        "Shift-drag         Native Ghostty text selection",
        "← / → or h / l    Focus sources / items / reader",
        "→ in reader       Select Open / Copy; ← moves back",
        "[ / ]             Previous / next gallery image",
        "e                 Expand / fit image in the reader (no new download)",
        "Tab / Shift-Tab   Move forward / backward through panes",
        "↑ / ↓ or j / k    Move within the focused pane",
        "Space on group    Expand / collapse individual sources",
        "Enter on group    Read its combined feed (newest first)",
        "/                  Search the selected source; empty clears",
        "u / d             Page preview up / down",
        "Tab               Switch Post / Comments",
        "Enter             Focus, play, or activate selected action",
        "Select next item  Mark the previous item read",
        "● unread   · read   ★ saved",
        "▣ image    ▶ video",
        "m                 Toggle read / unread",
        "s                 Toggle saved",
        "M                 Mark everything in this view read (M again confirms)",
        "x                 Hide from the dashboard",
        "z                 Undo the last hide or mark-all-read (this session)",
        "o                 Always open the original link",
        "y                 Copy the complete original URL",
        "Images            Render automatically in the reader",
        "v / V             Play with the selected mode / in a GPU window",
        "t                 Cycle Kitty / TCT / GPU window video",
        "1 / 2 / 3         Select Kitty / TCT / GPU window",
        "GPU window        Bypasses terminal frames; q closes and returns",
        "r                 Refresh source / selected group's members",
        "g / G             Jump to first / last item",
        "q                 Quit",
        "",
        f"Current video renderer: {renderer.upper()}",
    ]
    return tuple(lines)


def show_help(stdscr: curses.window, renderer: str, *, input_reader: InputReader | None = None) -> None:
    # Share packet assembly with the caller. A mouse ESC is not a close key,
    # and release suffixes must never become dashboard read/save/hide keys.
    reader = input_reader if input_reader is not None else InputReader(stdscr)
    content, scroll = help_lines(renderer), 0
    try:
        while True:
            height, width = stdscr.getmaxyx()
            box_width = min(76, max(5, width - 4))
            lines = tuple(line for paragraph in content
                          for line in (textwrap.wrap(paragraph, max(1, box_width - 4)) or ['']))
            box_height = min(max(4, height - 2), len(lines) + 4)
            visible = max(1, box_height - 4)
            max_scroll = max(0, len(lines) - visible)
            scroll = min(scroll, max_scroll)
            top, left = max(0, (height - box_height) // 2), max(0, (width - box_width) // 2)
            try:
                if height < 6 or width < 28:
                    stdscr.erase()
                    if height and width > 1:
                        stdscr.addnstr(0, 0, 'Resize Help; Esc closes', width - 1, curses.A_BOLD)
                    stdscr.refresh()
                else:
                    window = stdscr.derwin(box_height, box_width, top, left)
                    window.erase()
                    window.border()
                    title = f'HELP {scroll + 1}-{min(len(lines), scroll + visible)}/{len(lines)}'
                    window.addnstr(1, 2, title, box_width - 4, curses.A_BOLD)
                    for row, line in enumerate(lines[scroll:scroll + visible], start=2):
                        window.addnstr(row, 2, line, box_width - 4)
                    controls = ('↑↓/jk Scroll  u/d Page  Wheel  ?/Esc Close' if box_width >= 60
                                else 'u/d Page  ?/Esc Close')
                    window.addnstr(box_height - 2, 2, controls.ljust(box_width - 4), box_width - 4, curses.A_REVERSE)
                    window.refresh()
            except curses.error:
                pass  # Resize can race drawing; still wait for input, never spin.
            key = reader.read(100)
            while key == -1:
                key = reader.read(100)
            if key in (ord('?'), 27):
                return
            delta = 0
            if isinstance(key, MouseEvent):
                if top <= key.y < top + box_height and left <= key.x < left + box_width:
                    delta = key.wheel
            elif key in (curses.KEY_DOWN, ord('j')):
                delta = 1
            elif key in (curses.KEY_UP, ord('k')):
                delta = -1
            elif key in (ord('d'), ord(' ')):
                delta = visible
            elif key in (ord('u'), ord('b')):
                delta = -visible
            elif key == ord('g'):
                scroll = 0
            elif key == ord('G'):
                scroll = max_scroll
            scroll = max(0, min(max_scroll, scroll + delta))
    finally:
        stdscr.clearok(True)


def run_ui(
    stdscr: curses.window,
    sources: list[dict[str, str]],
    connection: sqlite3.Connection,
    initial_status: str,
    body_store: BodyStore | None = None,
    queues: queue_store.QueueStore | None = None,
    checkpoints: cache_backend.Checkpoints | None = None,
    sidebar: source_groups.Sidebar | None = None,
    restart_notice: RestartNotice | None = None,
    writes: ui_writes.Writes | None = None,
) -> None:
    # Every restoration still runs if an earlier terminal write fails.
    with ExitStack() as cleanup:
        if body_store is not None:
            cleanup.callback(body_store.close)
        cleanup.callback(clear_content_caches)
        cleanup.callback(clear_terminal_graphics)
        cleanup.callback(set_terminal_mouse, False)
        set_terminal_mouse(True)
        _run_ui(stdscr, sources, connection, initial_status, body_store, queues, checkpoints, sidebar, restart_notice, writes)


def diagnose_terminal(stdscr: curses.window) -> None:
    stdscr.keypad(False)
    input_reader = InputReader(stdscr)
    set_terminal_mouse(True)
    last_event = "Waiting for input"
    try:
        while True:
            rows, cols = stdscr.getmaxyx()
            width_px, height_px = terminal_pixel_size(sys.stdout.fileno(), cols, rows)
            stdscr.erase()
            stdscr.addnstr(0, 0, "Ghostty dashboard input diagnostic", max(1, cols - 1), curses.A_BOLD)
            stdscr.addnstr(2, 0, f"Grid: {cols}×{rows}  Pixels: {width_px}×{height_px}", max(1, cols - 1))
            stdscr.addnstr(4, 0, f"Last event: {last_event}", max(1, cols - 1))
            stdscr.addnstr(6, 0, "Scroll and click anywhere. q or Esc exits.", max(1, cols - 1), curses.A_DIM)
            stdscr.refresh()
            key = input_reader.read()
            while key == -1:
                key = input_reader.read()
            if key in (ord("q"), 27):
                return
            last_event = repr(key)
    finally:
        input_reader.clear()
        set_terminal_mouse(False)


def _run_ui(
    stdscr: curses.window,
    sources: list[dict[str, str]],
    connection: sqlite3.Connection,
    initial_status: str,
    body_store: BodyStore | None = None,
    queues: queue_store.QueueStore | None = None,
    checkpoints: cache_backend.Checkpoints | None = None,
    sidebar: source_groups.Sidebar | None = None,
    restart_notice: RestartNotice | None = None,
    writes: ui_writes.Writes | None = None,
) -> None:
    # Scope ownership to this UI invocation, not interpreter shutdown. Direct
    # callers/tests and caught errors must release exactly the same resources.
    with ExitStack() as cleanup:
        UiSession(stdscr, sources, connection, initial_status, body_store,
                  queues, checkpoints, sidebar, restart_notice, writes, cleanup=cleanup).run()


ENTER_KEYS = (10, 13, curses.KEY_ENTER)
ITEM_KEYS = tuple(map(ord, "msxaoyvVe[]"))  # Keys that act on the selected post.


class UiSession:
    """One run of the reader: its state, and one method per step or key.

    run() repeats turn(): pin the cache, take in finished work, draw, wait for
    one key and act on it. A step that ends the turn early returns a false value.
    """

    def __init__(self, stdscr: curses.window, sources: list[dict[str, str]], connection: sqlite3.Connection,
                 initial_status: str, body_store: BodyStore | None, queues: queue_store.QueueStore | None,
                 checkpoints: cache_backend.Checkpoints | None, sidebar: source_groups.Sidebar | None,
                 restart_notice: RestartNotice | None, writes: ui_writes.Writes | None, *, cleanup: ExitStack) -> None:
        self.stdscr, self.sources, self.connection, self.body_store = stdscr, sources, connection, body_store
        self.queues, self.checkpoints, self.sidebar = queues, checkpoints, sidebar
        self.restart_notice, self.writes = restart_notice, writes
        self.done = False
        self.start_terminal(cleanup)
        self.source_selected, self.item_selected, self.preview_scroll = 0, 0, 0
        self.sources_top = self.items_top = None
        self.status, self.renderer, self.focus = initial_status, "kitty", "sources"
        self.start_readers(cleanup)
        self.start_workers(cleanup)
        # Clicks, focus and the open post.
        self.last_click_at = 0.0
        self.last_click_position = (-1, -1)
        self.reader_action = -1
        self.media_expanded = False
        self.author_panel = None
        self.preview_mode = "post"
        self.search_query = ""
        self.search_source_id = self.sources[self.source_selected]["id"]
        self.include_filtered = False
        self.health_bookmark: tuple[str, dict[str, str], int, str, str, int, str] | None = None
        self.selection_to_restore: dict[str, str] | None = None
        self.pending_read_selection: tuple[str, int, dict[str, str]] | None = None
        # Bounded results of background work.
        self.comments_cache: OrderedDict[str, list[dict[str, object]]] = OrderedDict()
        self.image_cache = PreviewCache(Path(self.image_temp.name), max_entries=MAX_IMAGES_CACHED, max_bytes=IMAGE_CACHE_BYTES)
        self.comment_errors: OrderedDict[str, str] = OrderedDict()
        self.image_errors: OrderedDict[str, str] = OrderedDict()
        self.sources_by_id = {source["id"]: source for source in self.sources}
        self.start_refresh(cleanup)
        # Work and keys carried from one turn to the next.
        self.ready_results: list[WorkResult] = []
        self.ready_image_results: list[WorkResult] = []
        self.pending_key: int | MouseEvent | None = None
        self.last_content_key: tuple[str, str, str, str, str] | None = None
        self.view_revision, self.next_view_update = -1, 0.0
        self.read_revision: int | None = None
        self.items: list[dict[str, str]] = []
        # What was last drawn, and actions waiting for it to become current.
        self.rendered_source_id = ""
        self.rendered_item={}
        self.pending_target=None
        self.pending_location=None
        self.rendered_view=self.pending_click_view=None
        self.quitting=False
        self.metadata_anchor=None
        self.metadata_origin=None
        self.metadata_read=None
        self.metadata_action=None
        self.metadata_quit=False
        # The current view, replaced on every turn.
        self.source, self.item, self.post_id = sources[self.source_selected], {}, ""
        self.metadata_loading, self.metadata_error, self.prepared = False, '', None
        self.metadata_requested_index = self.max_scroll = 0

    def start_terminal(self, cleanup):
        try:
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, -1, -1)
            self.stdscr.bkgd(" ", curses.color_pair(1))
        except curses.error:
            pass
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        # Read escape sequences ourselves. macOS ships an old ncurses that cannot
        # report wheel-down reliably, while Ghostty emits standard SGR mouse input.
        self.stdscr.keypad(False)
        self.input_reader = InputReader(self.stdscr)
        cleanup.callback(self.input_reader.clear)
        self.frame_stack=ExitStack()
        if self.writes:cleanup.callback(self.writes.close)
        clear_terminal_graphics()
        self.stdscr.clearok(True)

    def start_readers(self, cleanup):
        if self.checkpoints:
            cleanup.callback(self.checkpoints.close)
        self.inline_image = InlineImage()
        cleanup.callback(self.inline_image.clear)
        self.reader_layout = ReaderLayout(worker_factory=BackgroundWorker)
        cleanup.callback(self.reader_layout.close)
        self.metadata=None
        if self.writes and self.queues and self.body_store is not None and self.body_store.readonly_uri:
            pin=self.writes._pin.pin() if self.writes._pin is not None else None
            self.metadata=metadata_pages.Pages(self.body_store.readonly_uri,self.queues,deduplicate_items,pin=pin)
            cleanup.callback(self.metadata.close)
        self.hide_undo = HideUndo()
        self.read_all = None  # (scope, frozen receipts, prompt) waiting for a confirming second M.
        cleanup.callback(self.hide_undo.clear)
        self.search_results = (queue_search.QueueSearch(extract_text=search_body_text, deduplicate=deduplicate_items,
                                                      worker_factory=BackgroundWorker) if self.queues else ArchiveSearch())
        cleanup.callback(self.search_results.close)

    def start_workers(self, cleanup):
        self.worker = BackgroundWorker(concurrency=3, max_pending=MAX_SOURCE_PENDING)
        cleanup.callback(self.worker.close)
        self.comment_worker = BackgroundWorker(max_pending=MAX_COMMENTS_PENDING)
        cleanup.callback(self.comment_worker.close)
        self.image_temp = tempfile.TemporaryDirectory(prefix="ghostty-dashboard-")
        try:
            self.image_processes = PreviewProcesses()
            cleanup.callback(self.image_processes.close)
            self.image_worker = BackgroundWorker(concurrency=2, on_close=self.image_temp.cleanup,
                                                 max_pending=MAX_IMAGES_PREFETCHED, daemon=False)
        except BaseException:
            self.image_temp.cleanup()
            raise
        # Once admitted, the final image worker owns directory cleanup: do not
        # remove staging files while a cancelled preparation still uses them.
        # Keep those two threads alive through interpreter shutdown so temporary
        # directory finalizers cannot overtake their cancelled context unwinding.
        cleanup.callback(self.image_worker.close)
        cleanup.callback(self.frame_stack.close)  # End a key frame before graphics/worker cleanup can wait.

    def start_refresh(self, cleanup):
        self.refresh_batch = refresh_batches.Cycle() if self.writes else None
        if self.refresh_batch is not None:cleanup.callback(self.refresh_batch.clear)
        staging = refresh_batches.Staging() if self.writes else None
        self.expired_refreshes = set()

        def stage_refresh(source, state, force):
            result = refresh_write_source(source, state, force)
            return staging.store(result) if source['type'] in HISTORY_SOURCE_TYPES else result

        self.refresh = RefreshSchedule(self.sources,fetch=stage_refresh,batch=self.refresh_batch) if self.writes else RefreshSchedule(self.sources)
        if self.refresh.submit_due(self.worker):
            self.status = "Refreshing sources in the background; cached content stays available."

    def run(self) -> None:
        while not self.done:
            self.frame_stack.close()
            self.turn()

    def quit(self) -> None:
        self.done = True

    def turn(self) -> None:
        frame = self.open_frame()
        if frame is None:
            return
        write_selection, write_changed, health_changed = frame
        self.poll_services()
        refreshed, selection, ticket = self.receive_results(write_selection, write_changed)
        self.receive_images()
        # Refill on every UI turn, not just idle time: held navigation keys must
        # not starve sources waiting behind the bounded admission limit.
        self.submit_refresh_batch()
        if not self.quitting and self.refresh.submit_due(self.worker) and not self.writes:
            self.view_revision = -1
        if refreshed and (self.comment_errors or self.image_errors):
            self.drop_stale_errors()
        self.update_views(health_changed)
        brief_prepared = self.list_items()
        retained_item = self.select_item(brief_prepared, refreshed, selection, ticket)
        self.resume_waiting_action()
        self.check_reader_address(retained_item)
        self.refresh_author_panel()
        reader_shown, prefetch_items = self.draw_view(retained_item)
        preview_failed_now = self.show_preview(reader_shown)
        self.prefetch_images(prefetch_items)
        if preview_failed_now:
            # Show failure/context immediately, even with no key or worker
            # event pending. The error ledger prevents a repeated render loop.
            return
        self.frame_stack.close()  # No pinned read may survive an input/prompt/media wait.
        if self.writes and self.writes.deferred and self.pending_key is not None:
            self.writes.wait(.001)
            return  # Keep the lookahead packet intact until the frozen action is admitted.
        key, click_view = self.wait_for_key()
        if key != -1:
            self.handle_key(key, click_view)

    # --- Saved changes and the pinned cache

    def capture_input_target(self):
        # A loading frame has no item to freeze. Preserve a pending selection
        # bookmark when one exists; otherwise bind the unknown ordinal to its
        # data epoch and requested view, never to an empty placeholder target.
        target=self.rendered_item or (self.metadata_anchor[1] if self.metadata_anchor is not None else {})
        if target:return self.input_target(self.sources[self.source_selected]['id'],target),None
        mark=metadata_pages.row_epoch(self.writes.state.queue.mark) if self.writes.state is not None else None
        return None,(mark,self.sources[self.source_selected]['id'],
                     self.item_selected,self.include_filtered,self.search_query)

    def flush_metadata_read(self, destination=None):
        if self.metadata_read is None:return True
        identity,command=self.metadata_read
        if self.writes.automatic_read(command):
            if destination is not None and identity==self.source['id']:
                self.pending_read_selection=identity,self.item_selected,destination
            self.metadata_read=None
            return True
        if self.writes.fatal:
            self.metadata_read=None
            self.status='Read receipt not saved. Restart the dashboard.'
        return False

    def input_target(self, source_id, current):
        return (source_id,current.get('_source_id'),current.get('_item_id'),
                item_body_key(current),note_review_digest(current))

    def input_view(self):
        return (self.queues.order_generation,self.queues.clock_generation,self.include_filtered,
                self.source_selected,self.item_selected,self.preview_scroll,self.preview_mode,self.reader_action,self.focus,
                self.sources_top,self.items_top,self.stdscr.getmaxyx())

    def pending_action(self, command):
        if self.writes.submit(command,defer=True):
            self.status='Writing changes… navigation remains available.'
            return True
        self.status=self.writes.message or 'An item action is pending. Wait, then retry.'
        return False

    def receive_writes(self):
        for event in self.writes.poll():
            command,effect=event.command,event.effect
            if isinstance(command,cache_jobs.RefreshBatch):
                completed=effect.refreshes if effect is not None else tuple(
                    cache_jobs.Effect('failure',part.source_id,error=event.message or 'Refresh not saved; cached items retained.')
                    for part in command.commands)
                for part in completed:self.refresh.finished(part.source_id,part.error)
                self.refresh_batch.clear()
                if len(completed)==1:
                    part=completed[0]
                    title=self.sources_by_id[part.source_id]['title']
                    self.status=(f'{title} refresh failed: {part.error}' if part.error else
                            f'Refreshed {title}: {part.count} items.' if part.changed else
                            f'Checked {title}: unchanged; cached items retained.')
                else:self.status=refresh_batches.summary(completed)
            elif isinstance(command,(cache_jobs.Refresh,cache_jobs.Failure)):
                failure=effect.error if effect else event.message
                self.refresh.finished(command.source_id,failure)
                title=self.sources_by_id[command.source_id]['title']
                if failure:
                    self.status=f"{title} refresh failed: {failure}"
                elif event.accepted:
                    self.status=f"Refreshed {title}: {effect.count} items."
                else:
                    self.status=f"Checked {title}: unchanged; cached items retained."
            elif isinstance(command,flag_writes.FlagWrite):
                if event.accepted and effect and effect.targets:self.hide_undo.remember(effect.targets)
                if event.message and not (event.accepted and command.flag=='read' and
                        self.focus=='preview' and self.reader_action>=0 and not self.quitting):
                    self.status=event.message
            elif isinstance(command,cache_jobs.ReadAll):
                if event.accepted and effect:self.hide_undo.remember(effect.targets,'read')
                self.status=event.message
            elif isinstance(command,cache_jobs.Undo):
                if event.accepted or effect is not None:
                    if self.hide_undo.targets==command.targets:self.hide_undo.clear()
                    if effect and effect.targets:
                        self.selection_to_restore=dict(zip(('_source_id','_item_id'),effect.targets[0]))
                    if command.flag=='hidden':self.preview_mode,self.preview_scroll,self.reader_action='post',0,-1
                if event.message:self.status=event.message
            elif isinstance(command,cache_jobs.Author):
                if event.accepted and self.author_panel is not None and self.author_panel.source_id==command.source_id:
                    self.selection_to_restore=self.author_panel.original_item
                if event.message:
                    self.status=event.message if event.accepted else 'Author filter not saved. '+event.message
            if event.user and (not event.accepted and not isinstance(command,cache_jobs.Undo)):
                self.quitting=False  # Show rejection/failure; a subsequent q may exit.
        if self.writes.user_pending:
            if self.quitting:self.status='Finishing saved changes before exit…'
            elif self.focus!='preview' or self.reader_action<0:self.status='Writing changes… navigation remains available.'

    def refresh_failure(self, identity, message):
        target = self.sources_by_id[identity]
        attempt_key = ''
        if target['type'] in REMOTE_SOURCE_TYPES:
            try:attempt_key = source_request_key(target)
            except (ValueError,TypeError):pass
        return cache_jobs.Failure(identity, message[:MAX_ERROR_LENGTH], attempt_key)

    def collect_refresh_result(self, result):
        identity=result.key[1]
        if identity in self.expired_refreshes:
            self.expired_refreshes.discard(identity)
            if isinstance(result.value, cache_jobs.StagedRefresh):
                result.value.close()
            return
        if identity not in self.refresh_batch.members or self.quitting:return
        self.refresh.writing.add(identity)
        command=result.value
        if (result.error or not isinstance(command,(cache_jobs.Refresh,cache_jobs.StagedRefresh,cache_jobs.Failure))
                or command.source_id!=identity):
            command=self.refresh_failure(identity, result.error or 'Invalid refresh snapshot; r Reload.')
        self.refresh_batch.add(command)

    def submit_refresh_batch(self):
        if self.refresh_batch is None or self.quitting:
            return
        if self.refresh_batch.expired():
            pending=self.refresh.pending(self.worker)
            for identity in self.refresh_batch.missing():
                if ('refresh',identity) in pending:
                    self.expired_refreshes.add(identity)
                self.refresh.writing.add(identity)
                self.refresh_batch.add(self.refresh_failure(identity, 'Refresh deadline reached; cached items retained. r Retry.'))
        if self.refresh_batch.ready and self.writes.submit(self.refresh_batch.packet(),user=False):
            self.refresh_batch.submitted()

    def open_frame(self):
        """Pin the cache: (selection to keep, rows changed, health changed)."""
        write_selection={}
        if not self.writes:
            return write_selection, False, False
        self.receive_writes()
        self.writes.want(self.include_filtered,time.time()-86400)
        active_frame=self.frame_stack.enter_context(self.writes.frame())
        if not active_frame.ready:
            return self.wait_for_frame()
        write_changed=active_frame.changed
        if write_changed:
            if self.rendered_source_id==self.sources[self.source_selected]['id']:
                write_selection=(self.pending_read_selection[2] if self.pending_read_selection and
                                 self.pending_read_selection[:2]==(self.rendered_source_id,self.item_selected) else self.rendered_item)
            self.view_revision=-1
            self.search_results.clear()
        if self.quitting and not self.writes.pending:return self.quit()
        return write_selection, write_changed, active_frame.health

    def wait_for_frame(self) -> None:
        """Keep the last screen, and read keys, until the writer has a cache to show."""
        self.frame_stack.close()
        if self.writes.fatal:
            # An obsolete buffered key must not prevent reading q after
            # the writer stops. No mutation can be retried in this state.
            self.pending_key=self.pending_target=self.pending_location=self.pending_click_view=None
        if self.quitting and not self.writes.pending:return self.quit()
        height,width=self.stdscr.getmaxyx()
        if not self.rendered_source_id:self.stdscr.erase()
        waiting=self.writes.message or ('Finishing saved changes before exit…' if self.quitting else
            'Writing changes…' if self.writes.user_pending else 'Updating cached views… q Quit')
        if height > 0 and width > 1:
            self.stdscr.addnstr(max(0,height-2),0,waiting.ljust(width-1),width-1,curses.A_DIM)
        self.stdscr.refresh()
        # Before the first snapshot, no item action has been accepted.
        # A buffered navigation key must not hide quit during repair.
        starting=self.writes.state is None and not self.writes.user_pending
        if self.pending_key is None or starting:
            key=self.input_reader.read(10)
            if key in (ord('q'),27):
                if starting or not self.writes.pending:return self.quit()
                self.quitting=True
            elif key!=-1 and self.pending_key is None:
                self.pending_key=key
                self.pending_target,self.pending_location=self.capture_input_target()
                self.pending_click_view=self.rendered_view
        else:self.writes.wait(.01)

    # --- Finished background work

    def poll_services(self):
        if self.restart_notice is not None:
            self.restart_notice.poll()
        if self.checkpoints:
            self.checkpoints.tick()
            if self.checkpoints.notice:
                for candidate in self.sources:
                    if candidate.get('type') != 'combined' and candidate.get('_cache_notice') != self.checkpoints.notice:
                        candidate['_cache_notice'] = self.checkpoints.notice
                        self.view_revision = -1  # Rebuild an already-open health view without a data write.

    def receive_results(self, selected_before_refresh, refreshed):
        """Apply refreshes and comments: (rows changed, selection to keep, its ticket)."""
        results = self.ready_results or (self.worker.poll(limit=MAX_SOURCE_RESULTS_PER_TURN) + self.comment_worker.poll())
        selected_ticket = None
        read_selection, self.pending_read_selection = self.pending_read_selection, None
        if not self.writes and any(result.key[0] == "refresh" and not result.error for result in results):
            # The last rendered rows are authoritative for selection. Re-running
            # a full-body query here used to block input on every source refresh.
            if self.items and self.sources[self.source_selected]["id"] == self.rendered_source_id:
                if read_selection is not None and read_selection[:2] == (self.rendered_source_id, self.item_selected):
                    selected_before_refresh = read_selection[2]
                else:
                    selected_before_refresh = self.items[min(self.item_selected, len(self.items) - 1)]
                    if isinstance(self.items, queue_store.QueueRows):
                        selected_ticket = self.items.selection_ticket(min(self.item_selected, len(self.items) - 1))
        for result in results:
            kind, identity = result.key
            if kind == "refresh":
                refreshed = self.finish_refresh(identity, result) or refreshed
            elif kind == "comments":
                self.finish_comments(identity, result)
        results.clear()
        self.ready_results = []
        return refreshed, selected_before_refresh, selected_ticket

    def finish_refresh(self, identity, result) -> bool:
        target = self.sources_by_id.get(identity)
        if not target:
            return False
        if self.writes:
            self.collect_refresh_result(result)
            return False
        self.view_revision = -1
        failure = result.error
        changed = False
        counts_snapshot = None
        if not failure:
            try:
                if self.queues and isinstance(result.value, SourceRefresh) and result.value.items is not None:
                    try:
                        counts_snapshot = self.queues.source_snapshot(identity, result.value.items)
                    except sqlite3.Error:
                        pass  # A badge-cache miss must not reject a valid source update.
                changed = commit_source_refresh(self.connection, target, result.value)
            except (sqlite3.Error, ValueError, TypeError, OSError) as error:
                failure = cache_error_message(error)
        if failure:
            attempt_key = ""
            if target["type"] in HISTORY_SOURCE_TYPES:
                try:
                    attempt_key = source_request_key(target)
                except (ValueError, TypeError):
                    pass  # Keep invalid SEC contact/config errors readable.
            record_refresh_failure(self.connection, target, failure, attempt_key)
            self.refresh.finished(identity, failure)
            self.status = f"{target['title']} refresh failed: {target['_error']}"
        else:
            update = result.value
            self.refresh.finished(identity, "")
            if not changed:
                self.status = f"Checked {target['title']}: unchanged; cached items retained."
            else:
                if self.queues:
                    try:
                        self.queues.source_changed(counts_snapshot)
                    except sqlite3.Error:
                        # Content is already committed. Recount normally
                        # below instead of reporting a failed source write.
                        pass
                else:
                    target["_items"] = cached_items(self.connection, identity, body_store=self.body_store)
                self.status = f"Refreshed {target['title']}: {len(update.items)} items."
            del update
            load_source_state(self.connection, target)
        if self.queues:
            self.queues.acknowledge_health()
        return not failure

    def finish_comments(self, identity, result):
        if result.error:
            remember_error(self.comment_errors, identity, result.error)
            self.status = f"Comments unavailable: {self.comment_errors[identity]}"
        else:
            self.comments_cache[identity] = result.value if isinstance(result.value, list) else []
            self.comments_cache.move_to_end(identity)
            while len(self.comments_cache) > MAX_COMMENTS_CACHED:
                self.comments_cache.popitem(last=False)
            self.status = f"Loaded {len(self.comments_cache[identity])} comments."

    def receive_images(self):
        for result in self.ready_image_results or self.image_worker.poll():
            _, identity = result.key
            if result.error.startswith("PreviewCancelled:"):
                continue
            if result.error or not isinstance(result.value, str):
                remember_error(self.image_errors, identity, result.error or "image download failed")
            else:
                try:
                    self.image_cache.put(identity, result.value, protected_path=self.inline_image.key[0] if self.inline_image.key else None)
                except (OSError, ValueError) as error:
                    remember_error(self.image_errors, identity, str(error))
        self.ready_image_results = []

    def drop_stale_errors(self):
        if self.queues:
            live_images, live_posts = self.queues.live_errors(self.image_errors, self.comment_errors)
        else:
            live_images = {
                url for candidate in self.sources if candidate.get("type") != "combined"
                for row in candidate.get("_items", []) for url in item_images(row)
            }
            live_posts = {
                row.get("_reddit_id", "") for candidate in self.sources if candidate.get("type") != "combined"
                for row in candidate.get("_items", [])
            }
        for errors, live in ((self.image_errors, live_images), (self.comment_errors, live_posts)):
            for identity in list(errors):
                if identity not in live:
                    del errors[identity]

    # --- The current view

    def update_views(self, health_changed):
        clock_due = time.monotonic() >= self.next_view_update
        if self.view_revision >= 0 and self.read_revision == self.connection.total_changes and not clock_due:
            if not self.queues:
                refresh_read_views(self.sources)
            else:
                self.queues.counts()
            self.view_revision = self.connection.total_changes
        elif self.connection.total_changes != self.view_revision or clock_due:
            if self.queues:
                if clock_due and not self.writes:
                    self.queues.tick()
                self.queues.counts()
                if not self.writes or health_changed or clock_due:
                    health = next(candidate for candidate in self.sources if candidate.get('view') == 'health')
                    health['_items'] = view_items('health', self.sources)
            else:
                for candidate in self.sources:
                    if candidate.get("type") != "combined":
                        apply_source_filters(candidate)
                        candidate["_display_items"] = deduplicate_items(search_items(candidate.get("_items", []), "", self.include_filtered))
                for candidate in self.sources:
                    if candidate.get("type") == "combined":
                        candidate["_items"] = view_items(candidate.get("view", "today"), self.sources, include_filtered=self.include_filtered)
            self.view_revision, self.next_view_update = self.connection.total_changes, time.monotonic() + 60
        self.read_revision = None

    def list_items(self):
        """Choose the listed rows. Returns the brief's page, if the brief is open."""
        self.source = self.sources[self.source_selected]
        if self.source["id"] != self.search_source_id:
            self.search_query, self.search_source_id = "", self.source["id"]
            self.items_top = None
        brief_prepared = None
        if self.source.get('view') == brief.VIEW:
            if self.metadata is not None:
                shortlist,brief_prepared=self.metadata.ensure_brief(self.writes.state.queue,self.item_selected)
            elif self.queues:
                shortlist=self.queues.brief_items(time.time())
            else:
                shortlist=self.source['_items']
            terms=self.search_query.casefold().split()
            self.items=[row for row in shortlist if all(term in row.get('title','').casefold() for term in terms)]
            if self.search_results.key is not None:self.search_results.clear()
        elif self.source.get("type") != "combined" and not self.search_query:
            if self.search_results.key is not None:
                self.search_results.clear()
            self.items = self.source.get("_display_items", [])
        else:
            searchable = self.source.get('_display_items', []) if self.queues and self.source.get('type') != 'combined' else self.source.get('_items', [])
            self.items = self.search_results.update(searchable, self.search_query, self.include_filtered, scope=self.source["id"])
            if self.source.get("type") != "combined" and not self.queues:
                self.items = deduplicate_items(self.items)
        return brief_prepared

    def select_item(self, brief_prepared, refreshed, selected_before_refresh, selected_ticket):
        """Find the selected post again. Returns the one to keep open while its list loads."""
        if self.metadata_anchor is not None and self.metadata_anchor[0]!=self.source['id']:
            self.metadata_anchor=None
        if self.metadata_origin is not None and self.metadata_origin[0]!=self.source['id']:
            self.metadata_origin=None
        if self.metadata_read is not None and self.metadata_read[0]!=self.source['id']:
            self.flush_metadata_read()
        previous_selection = self.selection_to_restore or (selected_before_refresh if refreshed else None)
        self.metadata_loading,self.metadata_error=False,''
        self.prepared=None
        if brief_prepared is None or brief_prepared.ready:
            self.item_selected=min(self.item_selected,max(0,len(self.items)-1))
        self.metadata_requested_index=self.item_selected
        if brief_prepared is not None and not brief_prepared.ready:
            self.prepared=brief_prepared
            self.metadata_loading,self.metadata_error=True,self.prepared.error
            if previous_selection and self.metadata_anchor is None:
                self.metadata_anchor=self.source['id'],previous_selection,0
        elif self.metadata is not None and self.metadata.supported(self.items) and not self.search_results.pending:
            if previous_selection and self.metadata_anchor is None:
                self.metadata_anchor=self.source['id'],previous_selection,0
            self.prepared=self.metadata.ensure(self.items,self.item_selected,max(1,self.stdscr.getmaxyx()[0]-4),self.writes.state.queue,
                previous=self.metadata_anchor[1] if self.metadata_anchor else None,
                ticket=selected_ticket if previous_selection is selected_before_refresh else None,
                shift=self.metadata_anchor[2] if self.metadata_anchor else 0,
                prefetch=MAX_IMAGES_PREFETCHED, top=self.items_top)
            self.metadata_loading,self.metadata_error=not self.prepared.ready,self.prepared.error
            if self.prepared.ready:
                self.item_selected=self.prepared.selected
                self.metadata_anchor=None
            self.selection_to_restore=None
        elif previous_selection:
            preserved_index = selected_item_index(self.items, previous_selection, hint=self.item_selected,
                ticket=selected_ticket if previous_selection is selected_before_refresh else None)
            if preserved_index is not None:
                self.item_selected = preserved_index
            else:
                self.preview_scroll, self.reader_action = 0, -1
        if brief_prepared is not None and brief_prepared.ready:
            self.prepared=brief_prepared
            if self.metadata_anchor is not None:
                preserved=selected_item_index(self.items,self.metadata_anchor[1],hint=self.item_selected)
                if preserved is not None:self.item_selected=preserved
                self.metadata_anchor=None
        if self.metadata is None or not self.metadata.supported(self.items) or self.search_results.pending:
            if self.metadata is not None and brief_prepared is None:self.metadata.cancel()
            self.selection_to_restore = previous_selection if self.search_results.pending else None
        if not self.metadata_loading or brief_prepared is None:
            self.item_selected = min(self.item_selected, max(0, len(self.items) - 1))
        # A cold viewport may be far from an already verified selection.
        # Keep its reader open while the visible list metadata loads.
        retained_item = (self.items.cached_item(self.item_selected) if self.metadata_loading and self.items_top is not None
                         and self.metadata is not None and self.metadata.supported(self.items) and self.metadata_anchor is None else None)
        self.item = self.items[self.item_selected] if self.items and not self.metadata_loading else retained_item or {}
        return retained_item

    def resume_waiting_action(self):
        if self.metadata_action is not None and (self.metadata_error or self.prepared is None or
                self.metadata_action[1]!=(self.prepared.key,self.source['id'],self.metadata_requested_index,self.focus,self.preview_mode,self.reader_action)):
            self.metadata_action=None
            self.metadata_quit=False
            self.status='Item changed or is unavailable. The waiting action was not applied; review it and retry.'
        if not self.metadata_loading and self.metadata_action is not None and self.pending_key is None:
            self.pending_key,_,self.pending_target=self.metadata_action
            self.metadata_action=None
        elif self.metadata_quit and self.metadata_action is None and self.pending_key is None:
            self.pending_key=ord('q')
            self.metadata_quit=False

    def check_reader_address(self, retained_item):
        if self.metadata_loading:
            known=self.metadata_anchor[1] if self.metadata_anchor is not None and self.metadata_anchor[2]==0 else {}
            previous=self.metadata_origin[2] if self.metadata_origin is not None else {}
            # Hide unverified content, but do not cancel preparation of the
            # exact same body merely because its flags/header are reloading.
            # Fresh metadata must verify this address before it can reappear.
            if not retained_item and (not known or self.input_target(self.source['id'],known)!=self.input_target(self.source['id'],previous)):
                self.reader_layout.clear()
        elif self.metadata_read is not None:
            self.flush_metadata_read(self.item if self.item else None)
        if self.writes:
            before=(self.rendered_item or (self.metadata_origin[2] if self.metadata_origin is not None else {})).get('_body_ref')
            after=self.item.get('_body_ref')
            if (isinstance(before,BodyReference) and isinstance(after,BodyReference) and
                    before.store is after.store and (before.source_id,before.item_id,before.digest)==
                    (after.source_id,after.item_id,after.digest)):
                # The pinned epoch has verified this row again. Keep only the
                # active reader's identical address; changed IDs/digests must
                # still cancel/reformat. No historical body/layout cache grows.
                self.item['_body_ref']=before

    def refresh_author_panel(self):
        if self.author_panel is None:
            return
        try:
            if self.writes:
                self.author_panel.refresh(self.connection,self.sources_by_id[self.author_panel.source_id],revision=self.queues.generation)
            else:
                self.author_panel.refresh(self.connection,self.sources_by_id[self.author_panel.source_id])
        except (sqlite3.Error, OSError, ValueError):
            self.author_panel.error = 'Author controls unavailable. Esc returns; reopen after fixing the cache.'
            self.author_panel.choices = []

    # --- Drawing

    def draw_view(self, retained_item):
        """Draw the panes. Returns whether the reader shows, and posts to prefetch for."""
        # Resolve only this bounded metadata window under the matched read.
        # Terminal output can block; no lazy queue access may follow its flush.
        prefetch_items=tuple(self.items[self.item_selected:self.item_selected+MAX_IMAGES_PREFETCHED]) if self.author_panel is None and not self.metadata_loading else ()
        clear_before_flush=False
        reader_shown = self.stdscr.getmaxyx()[1] >= WIDE_COLUMNS or self.focus == 'preview'
        if not reader_shown:
            if self.writes:clear_before_flush=True
            else:self.inline_image.clear()
        self.post_id = self.item.get("_reddit_id", "")
        content_key = (
            self.source["id"],
            self.item.get("_item_id", ""),
            self.item.get("title", ""),
            item_body_key(self.item),
            self.preview_mode,
        )
        if content_key != self.last_content_key:
            if self.writes:clear_before_flush=True
            else:self.inline_image.clear()
            self.stdscr.clearok(True)
            self.last_content_key = content_key
            self.media_expanded = False
            if not reader_shown:
                self.reader_layout.clear()
        if reader_shown and self.preview_mode == "comments" and self.post_id and self.post_id not in self.comments_cache:
            if self.writes:clear_before_flush=True
            else:self.inline_image.clear()
            if self.post_id in self.comment_errors:
                self.comment_errors.move_to_end(self.post_id)
                self.status = f"Comments unavailable: {self.comment_errors[self.post_id]}"
            elif self.comment_worker.submit(("comments", self.post_id), load_comments, self.post_id, replace_queued=True):
                self.status = "Loading Reddit comments in the background…"
        comments = self.comments_cache.get(self.post_id)
        if self.post_id in self.comments_cache:
            self.comments_cache.move_to_end(self.post_id)
        search_status, search_error = self.search_message(retained_item)
        if self.author_panel is not None and self.reader_layout.pending:
            self.reader_layout.clear()
        self.max_scroll = draw(
            self.stdscr,
            self.sources,
            self.source_selected,
            [] if self.metadata_loading else self.items,
            self.item_selected,
            self.preview_scroll,
            search_status,
            self.focus,
            self.preview_mode,
            comments,
            self.reader_action,
            self.search_query,
            self.include_filtered,
            self.reader_layout,
            self.search_results.pending,
            search_error,
            self.sidebar,
            self.author_panel,
            preview_error=preview_failure_hint(self.item) if current_media_url(self.item) in self.image_errors else "",
            undo_available=self.hide_undo.flag if self.hide_undo.targets else False,
            question=self.read_all is not None and self.status == self.read_all[2],
            restart_notice=self.restart_notice.message if self.restart_notice is not None else "",
            flush=not bool(self.writes),
            metadata_pending=self.metadata_loading,
            metadata_error=self.metadata_error,
            metadata_count=len(self.items) if self.metadata_loading else None,
            media_expanded=self.media_expanded,
            sources_top=self.sources_top,
            items_top=self.items_top,
            retained_item=retained_item,
        )
        self.rendered_source_id = self.source["id"]
        self.rendered_item=self.item
        if not self.metadata_loading:
            self.metadata_origin=self.source['id'],self.item_selected,self.item,self.reader_layout.readable
        if self.writes:self.rendered_view=self.input_view()
        self.frame_stack.close()  # Release SQLite before curses/graphics can block on terminal output.
        if clear_before_flush:self.inline_image.clear()
        self.image_processes.keep(image_prefetch_urls(prefetch_items,0,set(),MAX_IMAGES_PREFETCHED))
        if self.writes:self.stdscr.refresh()
        return reader_shown, prefetch_items

    def search_message(self, retained_item):
        search_status = self.status
        if retained_item is not None:
            search_status = self.metadata_error or 'Loading the visible list…'
        if self.search_results.pending:
            processed, total = self.search_results.progress
            search_status = f"Searching complete content: {processed}/{total} · / changes or clears · q Quit"
        elif self.search_results.error:
            search_status = self.search_results.error
        elif self.search_query and self.search_results.unavailable:
            search_status = f"Search partial · {self.search_results.unavailable} cached bod{'y' if self.search_results.unavailable == 1 else 'ies'} unavailable · r Reload"
        search_error = self.search_results.error or (
            "Some cached article bodies could not be searched. Press r to reload this source, or change / Search."
            if self.search_query and self.search_results.unavailable else ""
        )
        return search_status, search_error

    def show_preview(self, reader_shown) -> bool:
        """Show the post's image. True means it failed and the screen needs redrawing."""
        height, width = self.stdscr.getmaxyx()
        _, items_end = pane_layout(width)
        pixel_width, pixel_height = terminal_pixel_size(sys.stdout.fileno(), width, height)
        preview_failed_now = False
        if reader_shown and self.author_panel is None and self.preview_mode == "post" and current_media_url(self.item):
            pane = inline_image_pane(
                self.item,
                width - items_end - 4,
                self.preview_scroll,
                height - (6 if self.item.get("url") else 4),
                width,
                height,
                pixel_width,
                pixel_height,
                items_end + 3,
                expanded=self.media_expanded,
            )
            if pane:
                image_url = current_media_url(self.item)
                if image_url in self.image_errors:
                    self.image_errors.move_to_end(image_url)
                    self.inline_image.clear()
                    self.status = f"Image unavailable: {self.image_errors[image_url]}"
                elif local_image := self.image_cache.get(image_url):
                    if not self.inline_image.show(local_image, pane):
                        remember_error(self.image_errors, image_url, "terminal graphics failed")
                        self.status = "Image unavailable: terminal graphics failed."
                        preview_failed_now = True
                else:
                    self.inline_image.clear()
                    if self.image_worker.submit(
                        ("image", image_url), self.image_processes.prepare, image_url, materialize_image,
                        image_url, Path(self.image_temp.name), replace_queued=True
                    ):
                        self.status = "Loading image in the background…"
            else:
                self.inline_image.clear()
        else:
            self.inline_image.clear()
        return preview_failed_now

    def prefetch_images(self, prefetch_items):
        pending_images = {identity for kind, identity in self.image_worker.pending if kind == "image"}
        available = MAX_IMAGES_PREFETCHED - len(pending_images)
        if available > 0 and self.author_panel is None:
            excluded = set(self.image_cache) | set(self.image_errors) | pending_images
            for image_url in image_prefetch_urls(prefetch_items, 0, excluded, available):
                self.image_worker.submit(("image", image_url), self.image_processes.prepare, image_url,
                                    materialize_image, image_url, Path(self.image_temp.name))

    # --- Keys

    def idle_timeout(self) -> int:
        if (self.metadata_loading and not self.metadata_error or self.search_results.pending
                or self.reader_layout.preparing or self.writes and self.writes.pending):
            return 10
        if (self.worker.pending or self.comment_worker.pending or self.image_worker.pending
                or self.checkpoints and self.checkpoints.pending):
            return 100
        return self.refresh.wait_ms()

    def wait_for_key(self):
        """Returns (key, the view it was typed in), or key -1 when there is news to draw."""
        clock_update = time.monotonic() + 60
        while True:
            idle_timeout = self.idle_timeout()
            self.stdscr.timeout(idle_timeout)
            if self.pending_key is not None:
                key, self.pending_key = self.pending_key, None
                click_view,self.pending_click_view=self.pending_click_view,None
            else:
                key = self.input_reader.read(idle_timeout)
                click_view=self.rendered_view
            if key != -1:
                break
            if self.writes and self.writes.writer.received.is_set():break
            if self.metadata_loading and not self.metadata_error:break
            source_results=self.worker.poll(limit=MAX_SOURCE_PENDING if self.writes else MAX_SOURCE_RESULTS_PER_TURN)
            if self.writes:
                # Refresh completions are background bookkeeping, not render
                # events. Only the final committed batch wakes the UI. Other
                # input, reader, image and user-write events still render.
                for result in source_results:self.collect_refresh_result(result)
                source_results.clear()
                result=None  # Do not retain the last complete source body while idle.
                self.submit_refresh_batch()
                if not self.quitting:self.refresh.submit_due(self.worker)
            else:self.ready_results.extend(source_results)
            self.ready_results.extend(self.comment_worker.poll())
            self.ready_image_results.extend(self.image_worker.poll())
            if self.ready_results or self.ready_image_results or self.reader_layout.poll():
                break
            if self.search_results.pending:
                break  # Feed/poll bounded search work without blocking input.
            if self.checkpoints and self.checkpoints.needs_poll():
                break  # Service commits/results/retries even without another key or source refresh.
            if self.restart_notice is not None and self.restart_notice.poll():
                break  # A passive notice must appear even while the reader is idle.
            if not self.writes and not self.quitting and self.refresh.submit_due(self.worker):
                self.view_revision = -1
                self.status = "Refreshing sources in the background; cached content stays available."
                break
            if time.monotonic() >= clock_update:
                break
        return key, click_view

    def hold_key(self, key, click_view):
        self.pending_key=key
        self.pending_target,self.pending_location=self.capture_input_target()
        self.pending_click_view=click_view

    def quit_after_writes(self):
        if self.metadata_action is not None and not self.metadata_quit:
            self.metadata_quit=True
            self.status='Waiting for the item action before exit… q again cancels the waiting action.'
            return
        self.metadata_action=None
        self.flush_metadata_read()
        if not self.writes.pending:return self.quit()
        self.quitting=True
        self.status='Finishing saved changes before exit…'

    def admit_key(self, key, click_view) -> bool:
        """Check a key against the saved state. False means it was held, refused or used."""
        if key == ord('q') or key == 27 and self.author_panel is None:
            return self.quit_after_writes()
        if self.quitting:return False
        if self.writes.deferred:
            self.hold_key(key, click_view)
            return False
        key_frame=self.frame_stack.enter_context(self.writes.frame())
        if not key_frame.ready:
            self.frame_stack.close()
            self.hold_key(key, click_view)
            return False
        if self.pending_location is not None:
            location,self.pending_location=self.pending_location,None
            if location!=(metadata_pages.row_epoch(self.writes.state.queue.mark),self.source['id'],self.metadata_requested_index,
                          self.include_filtered,self.search_query) and key in ITEM_KEYS + ENTER_KEYS:
                self.status='Item changed. Review it and retry the action.'
                return False
        if self.metadata_loading and self.author_panel is None and (
                key in ITEM_KEYS or key==ord('f') or key in ENTER_KEYS and self.focus!='sources'):
            self.wait_for_item(key)
            self.pending_target = None
            return False
        if (isinstance(key,MouseEvent) and key.left_click and not key.shift and
                pane_for_x(key.x,self.stdscr.getmaxyx()[1],self.focus)!='sources' and click_view!=self.input_view()):
            self.status='View changed. Review it and click again.'
            self.pending_target=None
            return False
        if self.pending_target is not None:
            changed=self.pending_target!=self.input_target(self.source['id'],self.item)
            self.pending_target=None
            if changed and key in ITEM_KEYS + ENTER_KEYS:
                self.status='Item changed. Review it and retry the action.'
                return False
        return True

    def wait_for_item(self, key):
        """Hold an item action until the selected post has loaded."""
        if self.metadata_error:
            self.status='Cached items unavailable. Action not applied. r Reload; q Quit.'
        elif (key in (ord('m'),ord('s'),ord('x')) and self.metadata_action is None and self.metadata_anchor is not None
                and self.metadata_anchor[2]==0 and isinstance(self.metadata_anchor[1].get('_body_ref'),BodyReference)
                and all(field in self.metadata_anchor[1] for field in ('_read','_saved','_hidden'))):
            # A refreshed/reordered view still has an exact seen item.
            # Freeze that item now; an ordinal-only loading action must
            # wait, but a known Save must survive later navigation.
            previous=self.metadata_anchor[1]
            flag={ord('m'):'read',ord('s'):'saved',ord('x'):'hidden'}[key]
            expected=self.input_target(self.source['id'],previous)
            if self.pending_target is None or self.pending_target[:3]+self.pending_target[4:]==expected[:3]+expected[4:]:
                self.pending_action(flag_writes.freeze(self.source['id'],previous,flag,
                    flag=='hidden' or previous.get('_'+flag)!='1',item_id))
            else:self.status='Item changed. Review it and retry the action.'
        elif self.metadata_action is None:
            self.metadata_action=(key,(self.prepared.key,self.source['id'],self.item_selected,self.focus,self.preview_mode,self.reader_action),self.pending_target)
            self.status='Waiting for the selected item before applying the action…'
        else:self.status='An item action is already waiting. Navigation cancels it; q waits to finish.'

    def handle_key(self, key, click_view) -> None:
        if self.writes and not self.admit_key(key, click_view):
            return
        if key in (ord('g'),ord('G'),ord('/')):self.metadata_anchor=None
        if self.read_all is not None and key != ord('M'):
            self.read_all, self.status = None, 'Nothing marked read.'
        if key == ord('a') and self.author_panel is None:
            return self.open_author_panel()
        if self.author_panel is not None and not self.author_panel_key(key):
            return
        if key in (ord('q'), 27):
            return self.quit()
        if isinstance(key, MouseEvent):
            return self.handle_mouse(key, click_view)
        if key == ord(' ') and self.focus == 'sources' and self.sidebar and self.source_selected in self.sidebar.children:
            return self.toggle_group()
        if key in (ord('m'), ord('s'), ord('x')) and self.item.get('_kind') == 'health':
            self.status = "Source diagnostics are read-only. r retries this source; i returns."
            return
        action = self.KEYS.get(key)
        if action:
            action(self, key)

    def open_author_panel(self):
        owner = author_mutes.owner(self.source, self.item, self.sources)
        if owner is None:
            self.status = 'Author controls require a Reddit post or Reddit source.'
        else:
            self.frame_stack.close()
            self.inline_image.clear()
            self.author_panel = AuthorPanel(owner, author_mutes.current_author(self.item, owner),
                                            (self.focus, self.preview_mode, self.preview_scroll, self.reader_action), self.item)
            self.focus, self.preview_mode, self.preview_scroll, self.reader_action = 'preview', 'post', 0, -1
            self.status = 'Choose an author action. Enter applies it; Esc returns without a change.'

    def author_panel_key(self, key) -> bool:
        """Handle a key in the author panel. True means the key also acts on the feed."""
        if key in (27, ord('a')):
            self.focus, self.preview_mode, self.preview_scroll, self.reader_action = self.author_panel.bookmark
            self.author_panel = None
            self.status = 'Returned from author filters.'
            return False
        if isinstance(key, MouseEvent) and pane_for_x(key.x, self.stdscr.getmaxyx()[1], self.focus) == 'preview':
            if key.wheel:
                wheel, self.pending_key = coalesce_sgr_wheel(self.input_reader, key, self.stdscr.getmaxyx()[1])
                self.pending_click_view=self.rendered_view
                self.author_panel.scroll(wheel)
            elif key.left_click and not key.shift:
                self.author_panel.click(key.y)
            return False
        if key in (curses.KEY_DOWN, ord('j'), curses.KEY_UP, ord('k')):
            self.author_panel.move(1 if key in (curses.KEY_DOWN, ord('j')) else -1)
            return False
        if key in ENTER_KEYS:
            self.apply_author_choice()
            return False
        if key == ord('q'):
            pass
        elif isinstance(key, MouseEvent) or key in (9, getattr(curses,'KEY_BTAB',-1), curses.KEY_LEFT, ord('h'), ord('f'), ord('?')):
            old_focus, self.preview_mode, self.preview_scroll, self.reader_action = self.author_panel.bookmark
            if key in (ord('f'), ord('?')):
                self.focus = old_focus
            self.author_panel = None
        else:
            self.status = '↑/↓ selects; Enter changes the author rule; Esc returns; q quits.'
            return False
        return True

    def apply_author_choice(self):
        if not self.author_panel.choices:
            self.status = 'No author selected. Esc returns to the feed.'
            return
        choice = self.author_panel.choices[self.author_panel.selected]
        if choice.action == 'configured':
            self.status = 'This author rule is configured in TOML; edit that rule to remove it.'
            return
        if self.writes:
            self.pending_action(cache_jobs.Author(self.author_panel.source_id,choice.author,choice.action=='mute'))
            return
        author_counts = None
        if self.queues:
            try:
                author_counts = self.queues.author_snapshot(self.author_panel.source_id, choice.author)
            except sqlite3.Error:
                pass  # A badge-cache miss must not prevent a valid preference write.
        try:
            owner = self.sources_by_id[self.author_panel.source_id]
            author_mutes.set_muted(self.connection, owner, choice.author, choice.action == 'mute')
        except (sqlite3.Error, OSError, ValueError) as error:
            self.status = 'Author filter not saved. ' + cache_error_message(error, retry='Retry Enter after fixing the cache.')
            return
        if self.queues:
            try:
                self.queues.authors_changed(author_counts, queue_store.policies(self.sources, filter_values))
            except sqlite3.Error:
                pass  # Preference committed; the helper dropped stale badges for a normal recount.
        self.search_results.clear()
        self.selection_to_restore, self.view_revision = self.author_panel.original_item, -1
        self.status = ('Muted' if choice.action == 'mute' else 'Unmuted') + f' u/{choice.author} in {owner["title"]}. Saved posts stay visible.'

    # --- Mouse

    def handle_mouse(self, key, click_view):
        mouse_x, mouse_y = key.x, key.y
        mouse_focus = pane_for_x(mouse_x, self.stdscr.getmaxyx()[1], self.focus)
        if key.wheel:
            return self.scroll_pane(key, mouse_focus)
        if not key.left_click or key.shift:
            return
        clicked_at = time.monotonic()
        double_clicked = self.last_click_position == (mouse_x, mouse_y) and clicked_at - self.last_click_at <= 0.35
        self.last_click_at, self.last_click_position = clicked_at, (mouse_x, mouse_y)
        self.focus = mouse_focus
        if self.focus != "preview":
            self.reader_action = -1
        height, width = self.stdscr.getmaxyx()
        _, items_end = pane_layout(width)
        visible = height - 4
        if mouse_y == 0 and self.focus == "preview" and self.post_id:
            comments_left = items_end + 11
            self.preview_mode = "comments" if comments_left <= mouse_x < comments_left + 8 else "post"
            self.preview_scroll = 0
            self.reader_action = -1
        elif 2 <= mouse_y < height - 2 and self.focus == "sources":
            if not self.click_source(mouse_x, mouse_y, visible):
                return
        elif 2 <= mouse_y < height - 2 and self.focus == "items":
            item_start = source_groups.viewport_start(self.item_selected, len(self.items), visible, self.items_top)
            selected = item_start + mouse_y - 2
            if selected < len(self.items):
                self.item_selected = self.leave_item(self.item_selected, selected)
                self.preview_scroll, self.preview_mode = 0, "post"
        elif self.focus == "preview" and mouse_y == height - 3 and self.item.get("url"):
            self.reader_action = reader_action_at(mouse_x, items_end + 2)
            if self.reader_action >= 0:
                self.activate(self.reader_action)
        elif 2 <= mouse_y < height - 3 and self.focus == "preview":
            self.reader_action = -1
            self.click_media_controls(mouse_x, mouse_y, width, height, click_view)
        if double_clicked:
            self.open_clicked()

    def scroll_pane(self, key, mouse_focus):
        wheel, self.pending_key = coalesce_sgr_wheel(self.input_reader, key, self.stdscr.getmaxyx()[1])
        self.pending_click_view=self.rendered_view
        visible = max(1, self.stdscr.getmaxyx()[0] - 4)
        if mouse_focus == 'sources':
            if self.sidebar:
                rows, start = self.sidebar.viewport(self.source_selected, visible, self.sources_top)
                count = len(rows)
            else:
                count = len(self.sources)
                start = source_groups.viewport_start(self.source_selected, count, visible, self.sources_top)
            near = source_groups.viewport_start(self.source_selected, count, visible, start + wheel)
            if near != start:
                self.sources_top = near
        elif mouse_focus == 'items':
            start = source_groups.viewport_start(self.item_selected, len(self.items), visible, self.items_top)
            near = source_groups.viewport_start(self.item_selected, len(self.items), visible, start + wheel)
            if near != start:
                self.items_top = near
        else:
            self.preview_scroll = max(0, min(self.max_scroll, self.preview_scroll + wheel))

    def click_source(self, mouse_x, mouse_y, visible) -> bool:
        """Select a clicked source. False means the click has no source to open."""
        if self.sidebar:
            rows = self.sidebar.window(self.source_selected, visible, self.sources_top)
            entry = rows[mouse_y - 2] if mouse_y - 2 < len(rows) else None
            if entry is None or entry.index is None:
                return False
            if entry.index in self.sidebar.children and mouse_x in (2, 3):
                selected = self.sidebar.toggle(entry.index, self.source_selected)
                if selected != self.source_selected:
                    self.source_selected, self.item_selected, self.preview_scroll, self.preview_mode = selected, 0, 0, 'post'
                return False
            selected = entry.index
        else:
            source_start = source_groups.viewport_start(self.source_selected, len(self.sources), visible, self.sources_top)
            selected = source_start + mouse_y - 2
        if selected < len(self.sources) and selected != self.source_selected:
            self.source_selected, self.item_selected, self.preview_scroll, self.preview_mode = selected, 0, 0, 'post'
        return True

    def click_media_controls(self, mouse_x, mouse_y, width, height, click_view):
        _, items_end = pane_layout(width)
        preview_width = width - items_end - 4
        toolbar_row = preview_image_row(self.item, preview_width) - self.preview_scroll
        if self.preview_mode == 'post' and mouse_y == toolbar_row:
            visible_rows = height - (6 if self.item.get('url') else 4)
            for left, control in media_control_spans(self.item, preview_width, expanded=self.media_expanded,
                                                   can_expand=self.media_expanded or current_media_url(self.item) not in self.image_errors and can_expand_image(self.item, preview_width, visible_rows)):
                if control.key is not None and control.enabled and items_end + 2 + left <= mouse_x < items_end + 2 + left + len(control.label):
                    # Reuse the keyboard path, including frozen-target
                    # checks, rather than a separate mouse media player.
                    self.pending_key, self.pending_click_view = control.key, click_view
                    self.pending_target = self.input_target(self.source['id'], self.item) if self.writes else None
                    break

    def open_clicked(self):
        if self.focus == "sources":
            self.focus, self.status = "items", "Items focused."
        elif self.focus == "items" and self.items:
            if self.metadata is not None and self.metadata.supported(self.items):
                selected_item=self.items.cached_item(self.item_selected)
                if selected_item is None:
                    self.focus,self.preview_mode,self.preview_scroll='preview','post',0
                    return
                self.item=selected_item
            else:self.item = self.items[self.item_selected]
            if self.item.get("video"):
                self.play(self.item["video"], self.renderer)
            else:
                self.focus, self.preview_mode, self.preview_scroll = "preview", "post", 0

    # --- Item actions

    def flag_failure(self, error):
        self.status = "Item state not saved. " + cache_error_message(
            error, retry="Retry the item action after fixing the cache.")

    def rejected_flag(self):
        if self.queues:
            self.queues.invalidate()
        else:
            grouped = self.item.get('_group_items')
            members = grouped if isinstance(grouped, list) else [self.item]
            identities = {member.get('_source_id', self.source['id']) for member in members}
            for candidate in self.sources:
                if candidate.get('type') != 'combined' and candidate['id'] in identities:
                    candidate['_items'] = cached_items(self.connection, candidate['id'], body_store=self.body_store)
        self.search_results.clear()
        self.reader_layout.clear()
        self.view_revision = -1
        self.status = "Item changed or disappeared. Reselect it and retry."

    def leave_item(self, previous_index: int, next_index: int) -> int:
        if self.metadata is not None and self.metadata_loading and previous_index!=next_index:
            if self.metadata_anchor is not None:
                self.metadata_anchor=self.metadata_anchor[0],self.metadata_anchor[1],self.metadata_anchor[2]+next_index-previous_index
            if self.metadata_origin is not None and self.metadata_origin[:2]==(self.source['id'],previous_index):
                origin,readable=self.metadata_origin[2:]
                if readable and origin.get('_read')!='1' and self.metadata_read is None:
                    self.metadata_read=self.source['id'],flag_writes.freeze(self.source['id'],origin,'read',True,item_id)
            self.metadata_origin=None
            return next_index
        if not self.reader_layout.readable:
            return next_index  # A loading/error placeholder is not a read receipt.
        read_requested = bool(self.item and self.item.get('_read') != '1' and self.item.get('_kind') != 'health'
                              and previous_index != next_index)
        if self.writes:
            if not read_requested:return next_index
            destination=(self.items.cached_item(next_index) if self.metadata is not None and self.metadata.supported(self.items)
                         else self.items[next_index] if 0<=next_index<len(self.items) else None)
            command=flag_writes.freeze(self.source['id'],self.item,'read',True,item_id)
            if self.metadata is not None and destination is None and 0<=next_index<len(self.items):
                self.metadata_read=self.source['id'],command
                self.metadata_origin=None
                return next_index
            if self.writes.automatic_read(command) and destination is not None:
                self.pending_read_selection=self.source['id'],next_index,destination
                if self.pending_key is not None:self.pending_target=self.input_target(self.source['id'],destination)
            return next_index
        snapshot = self.queues.flag_snapshot(self.item) if self.queues and read_requested else None
        destination = self.items.cached_item(next_index) if snapshot is not None and isinstance(self.items, queue_store.QueueRows) else None
        try:
            next_index = mark_item_read_on_leave(self.connection, self.source, self.item, previous_index, next_index)
            if read_requested and self.item.get('_read') != '1':
                self.rejected_flag()
                if destination is not None:
                    self.selection_to_restore = destination
                return next_index
        except (sqlite3.Error, OSError) as error:
            self.flag_failure(error)
            return next_index
        # SQLite counts rolled-back updates too. Only the post-commit UI flag
        # published by set_item_flag is a successful read receipt.
        if read_requested and self.item.get('_read') == '1':
            self.read_revision = self.connection.total_changes
            if self.queues:
                self.queues.flags_changed(snapshot, flag='read')
                self.search_results.flags_changed(self.item, 'read', True)
            if destination is not None:
                # Auto-read can invalidate Unread before a ready refresh is
                # consumed. Keep only the already-cached requested destination;
                # never load another page just to create this one-turn bookmark.
                self.pending_read_selection = self.source['id'], next_index, destination
        return next_index

    def change_flag(self, flag, value):
        if self.writes:
            self.pending_action(flag_writes.freeze(self.source['id'],self.item,flag,value,item_id))
            return False  # The confirmed receipt, not admission, publishes success.
        snapshot = self.queues.flag_snapshot(self.item) if self.queues else None
        try:
            hidden_targets = self.hide_undo.capture(self.connection, self.source['id'], self.item, item_id) if flag == 'hidden' and value else ()
            if set_item_flag(self.connection, self.source['id'], self.item, flag, value) is False:
                self.rejected_flag()
                return False
        except (sqlite3.Error, OSError) as error:
            self.flag_failure(error)
            return False
        self.hide_undo.remember(hidden_targets)
        if self.queues:
            self.queues.flags_changed(snapshot, flag=flag)
            self.search_results.flags_changed(self.item, flag, value)
        return True

    def navigate(self, delta):
        if self.focus == 'sources':
            self.sources_top = None
        elif self.focus == 'items':
            self.items_top = None
        if self.focus == 'sources' and self.sidebar:
            selected = self.sidebar.move(self.source_selected, delta)
            return (selected, 0, 0) if selected != self.source_selected else (self.source_selected, self.item_selected, self.preview_scroll)
        return move_vertical(self.focus, self.source_selected, self.item_selected, self.preview_scroll,
                             delta, len(self.sources), len(self.items), self.max_scroll)

    def activate(self, index):
        self.frame_stack.close()
        self.status = activate_reader_action(self.item, index)

    def play(self, video, renderer):
        self.frame_stack.close()
        self.inline_image.clear()
        self.status = play_video(self.stdscr, video, renderer)

    # --- One method per key; KEYS below names them

    def move_sideways(self, key):
        delta = -1 if key in (ord("h"), curses.KEY_LEFT) else 1
        self.focus, self.reader_action = horizontal_target(self.focus, self.reader_action, delta, bool(self.item.get("url")))
        self.status = (
            f"{READER_ACTIONS[self.reader_action][1].strip('[] ')} selected. Enter activates."
            if self.reader_action >= 0
            else f"{self.focus.title()} focused."
        )

    def toggle_media_size(self, key):
        if self.focus != 'preview' or self.preview_mode != 'post' or not current_media_url(self.item):
            return
        if not self.media_expanded and current_media_url(self.item) in self.image_errors:
            self.status = preview_failure_hint(self.item)
            return
        height, width = self.stdscr.getmaxyx()
        _, items_end = pane_layout(width)
        if not self.media_expanded and not can_expand_image(self.item, width - items_end - 4, height - (6 if self.item.get('url') else 4)):
            self.status = 'Preview already uses the available space. Enlarge the terminal to expand it.'
            return
        self.media_expanded = not self.media_expanded
        self.reader_action, self.preview_scroll = -1, 0
        self.status = ('Expanded image in the reader. e fits it back.' + (' [] changes gallery images.' if len(item_images(self.item)) > 1 else '')
                  if self.media_expanded else 'Image fitted to the compact reader preview.')

    def change_image(self, key):
        images = item_images(self.item)
        if self.focus != "preview" or self.preview_mode != "post" or len(images) < 2:
            return
        index = media_index(self.item)
        next_index = max(0, min(len(images) - 1, index + (1 if key == ord("]") else -1)))
        if next_index != index:
            self.item["_media_index"] = str(next_index)
            if self.queues:
                self.queues.remember_media(self.item)
        self.reader_action, self.preview_scroll = -1, 0
        self.status = media_label(self.item)

    def move_vertically(self, key):
        delta = 1 if key in (ord("j"), curses.KEY_DOWN) else -1
        if self.focus == "preview" and self.reader_action >= 0:
            if delta < 0:
                self.reader_action = -1
                self.status = "Post content focused."
            return
        previous_source, previous_item = self.source_selected, self.item_selected
        self.source_selected, self.item_selected, self.preview_scroll = self.navigate(delta)
        if self.focus == "items":
            self.item_selected = self.leave_item(previous_item, self.item_selected)
        if self.source_selected != previous_source or self.item_selected != previous_item:
            self.preview_mode = "post"
            self.reader_action = -1

    def toggle_group(self):
        self.sidebar.toggle(self.source_selected, self.source_selected)
        self.status = 'Individual sources expanded.' if self.source_selected in self.sidebar.expanded else 'Individual sources collapsed. Enter reads the combined feed.'

    def page_down(self, key):
        self.reader_action = -1
        self.preview_scroll = min(self.max_scroll, self.preview_scroll + max(1, self.stdscr.getmaxyx()[0] - 6))

    def page_up(self, key):
        self.reader_action = -1
        self.preview_scroll = max(0, self.preview_scroll - max(1, self.stdscr.getmaxyx()[0] - 6))

    def go_first(self, key):
        if self.focus == "sources":
            self.sources_top = None
            self.source_selected = self.sidebar.edge() if self.sidebar else 0
            self.item_selected, self.preview_scroll = 0, 0
        elif self.focus == "items":
            self.items_top = None
            self.item_selected = self.leave_item(self.item_selected, 0)
        else:
            self.preview_scroll = 0
        self.preview_mode = "post"
        self.reader_action = -1

    def go_last(self, key):
        if self.focus == "sources":
            self.sources_top = None
            self.source_selected = self.sidebar.edge(last=True) if self.sidebar else len(self.sources) - 1
            self.item_selected = 0
        elif self.focus == "items":
            self.items_top = None
            self.item_selected = self.leave_item(self.item_selected, max(0, len(self.items) - 1))
        else:
            self.preview_scroll = self.max_scroll
        self.preview_mode = "post"
        self.reader_action = -1

    def next_pane(self, key):
        backward = key == getattr(curses, "KEY_BTAB", -1)
        self.focus, self.preview_mode = tab_target(self.focus, self.preview_mode, backward, bool(self.post_id))
        self.preview_scroll = 0
        self.reader_action = -1

    def enter(self, key):
        if self.focus == "preview" and self.reader_action >= 0:
            return self.activate(self.reader_action)
        if self.focus == "sources":
            self.focus, self.status = "items", "Items focused. ↑/↓ selects an item."
            return
        if not self.items:
            self.status = "No items. Press r to refresh this source."
            return
        video = self.item.get("video")
        if video:
            self.play(video, self.renderer)
        else:
            self.focus, self.preview_mode, self.preview_scroll = "preview", "post", 0
            self.status = "Reading source diagnostics. r retries this source; i returns." if self.item.get("_kind") == "health" else "Reading in the reader pane. Tab opens comments when available."

    def toggle_read(self, key):
        if not self.items:
            return
        mark_read = self.item.get("_read") != "1"
        if self.change_flag('read', mark_read):
            self.status = "Marked read." if mark_read else "Marked unread."

    def mark_all_read(self, key):
        # Two presses: the first freezes and counts the rows now listed,
        # so posts that arrive before the second are never marked unseen.
        scope = self.source['id'], self.search_query, self.include_filtered
        if not self.writes or not hasattr(self.items, 'unread_targets'):
            self.status = 'Mark all read works in feed lists. Open a feed, topic or Unread first.'
        elif self.read_all is not None and (self.read_all[0], self.read_all[2]) == (scope, self.status):
            self.pending_action(cache_jobs.ReadAll(self.read_all[1]))
            self.read_all = None
        elif targets := self.items.unread_targets():
            stories = len({(target[2] or target[:2]) for target in targets})
            where = self.source['title'] + (f' matching /{self.search_query}' if self.search_query else '')
            self.status = (f"M again marks {stories:,} post{'s' if stories != 1 else ''} read in {where}. Any other key cancels."
                      if self.stdscr.getmaxyx()[1] >= WIDE_COLUMNS else f"M again marks {stories:,} read; other keys cancel.")
            # A later status message replaces the question, so M must ask again.
            self.read_all = scope, targets, self.status
        else:
            self.status = 'Nothing unread here.'

    def toggle_saved(self, key):
        if not self.items:
            return
        saved = self.item.get("_saved") != "1"
        if self.change_flag('saved', saved):
            self.status = "Saved." if saved else "Removed from saved."

    def hide(self, key):
        if not self.items:
            return
        if self.change_flag('hidden', True):
            if not self.queues:
                for candidate in self.sources:
                    candidate["_items"] = [visible for visible in candidate.get("_items", []) if visible is not self.item]
            self.status = "Hidden · z Undo hide"

    def undo(self, key):
        if self.writes:
            if self.writes.hide_pending:self.status='Wait for the hide to finish, then z to undo.'
            elif self.hide_undo.targets:self.pending_action(cache_jobs.Undo(self.hide_undo.targets,self.hide_undo.flag))
            else:self.status='Nothing to undo. z restores the last hide or mark-all-read in this session.'
            return
        if not self.hide_undo.targets:
            self.status = "Nothing to undo. z restores the last hide in this session."
            return
        try:
            restored = self.hide_undo.restore(self.connection)
        except (sqlite3.Error, OSError) as error:
            self.flag_failure(error)
            return
        if self.queues:
            self.queues.invalidate(content=False)
        else:
            for candidate in self.sources:
                if candidate.get('type') != 'combined' and candidate['id'] in restored.sources:
                    candidate['_items'] = cached_items(self.connection, candidate['id'], body_store=self.body_store)
        self.search_results.clear()  # Undo can reintroduce a formerly removed match.
        self.selection_to_restore, self.view_revision = restored.bookmark, -1
        self.preview_mode, self.preview_scroll, self.reader_action = 'post', 0, -1
        self.status = 'Hide undone. Existing filters still apply.' if restored.count else 'Nothing left to restore from that hide.'

    def open_original(self, key):
        self.activate(0)

    def copy_link(self, key):
        self.activate(1)

    def play_item(self, key):
        video = self.item.get("video")
        if video:
            self.play(video, "native" if key == ord("V") else self.renderer)
        else:
            self.status = "This item has no video."

    def next_renderer(self, key):
        renderers = ("kitty", "tct", "native")
        self.renderer = renderers[(renderers.index(self.renderer) + 1) % len(renderers)]
        self.status = ("GPU window selected. Enter or v plays; q closes video and returns."
                  if self.renderer == "native" else f"{self.renderer.upper()} video rendering selected.")

    def pick_renderer(self, key):
        self.renderer, self.status = {
            ord("1"): ("kitty", "Kitty raster rendering selected."),
            ord("2"): ("tct", "TCT half-block character rendering selected."),
            ord("3"): ("native", "GPU window selected. Enter or v plays; q closes video and returns."),
        }[key]

    def search(self, key):
        self.frame_stack.close()
        self.inline_image.clear()
        query = prompt_search(self.stdscr)
        if query is None:
            return
        self.search_query = query
        self.items_top = None
        self.selection_to_restore = None
        self.item_selected, self.preview_scroll, self.reader_action = 0, 0, -1
        self.status = f"Filtered by /{self.search_query}." if self.search_query else "Search cleared."

    def toggle_filters(self, key):
        self.selection_to_restore = self.item
        self.include_filtered = not self.include_filtered
        if self.writes:
            self.writes.want(self.include_filtered,time.time()-86400)
        elif self.queues:
            self.queues.set_include_filtered(self.include_filtered)
        self.view_revision = -1
        self.status = "All posts shown. f restores noise filters; no read/save/hide flags changed." if self.include_filtered else "Balanced noise filters active. Unknown posts stay visible; f shows matches."

    def toggle_health(self, key):
        if self.source.get("view") == "health":
            if self.health_bookmark:
                identity, self.selection_to_restore, self.preview_scroll, self.focus, self.preview_mode, self.reader_action, self.search_query = self.health_bookmark
                self.source_selected = next((index for index, candidate in enumerate(self.sources) if candidate['id'] == identity), 0)
                self.search_source_id = self.sources[self.source_selected]['id']
                self.health_bookmark = None
            else:
                self.source_selected, self.item_selected, self.preview_scroll, self.focus, self.preview_mode, self.reader_action = 0, 0, 0, "sources", "post", -1
            self.status = "Returned from source health."
        else:
            self.health_bookmark = (self.source['id'], self.item, self.preview_scroll, self.focus, self.preview_mode, self.reader_action, self.search_query)
            origin = self.item.get('_source_id', '') if self.source.get('type') == 'combined' else self.source['id']
            self.source_selected = next(index for index, candidate in enumerate(self.sources) if candidate.get('view') == 'health')
            self.item_selected = next((index for index, row in enumerate(self.sources[self.source_selected].get('_items', [])) if row.get('_health_source_id') == origin), 0)
            self.preview_scroll, self.focus, self.preview_mode, self.reader_action = 0, "items", "post", -1
            self.search_query, self.search_source_id = "", self.sources[self.source_selected]['id']
            self.status = "Source health. ↑/↓ selects a source; r retries it; i returns."

    def help(self, key):
        self.frame_stack.close()
        self.inline_image.clear()
        show_help(self.stdscr, self.renderer, input_reader=self.input_reader)

    def reload(self, key):
        if self.metadata is not None and self.metadata_error:self.metadata.cancel()
        if not self.reader_layout.readable and not self.reader_layout.pending:
            self.reader_layout.clear()  # Retry failed preparation even after an unchanged source response.
        self.frame_stack.close()
        if not self.writes:self.inline_image.clear()
        self.comment_errors.pop(self.post_id, None)
        self.image_errors.pop(current_media_url(self.item), None)
        targets = [self.sources_by_id[self.item['_health_source_id']]] if self.item.get('_health_source_id') else source_groups.refresh_members(self.source, self.sources)
        submitted = sum(self.refresh.request(self.worker, target["id"], force=True) for target in targets)
        queued = sum(bool(target.get('_refresh_queued')) for target in targets)
        if submitted or queued:
            if not self.writes:self.view_revision = -1
            self.status = ((f"Refreshing {len(self.refresh_batch.members)} sources; results appear together. Cached posts stay readable."
                       if submitted else f"Queued {queued} source{'s' if queued != 1 else ''} for full refresh; results appear together.")
                      if self.writes else f"Refreshing {submitted} source{'s' if submitted != 1 else ''}; {queued} queued for full refresh."
                      if submitted else f"Queued {queued} source{'s' if queued != 1 else ''} for full refresh; cached posts stay readable.")
        else:
            self.status = ("Source paused: cached posts only. Set paused = false in config and restart to resume."
                      if targets and all(source_groups.paused(target) for target in targets)
                      else f"{self.source['title']} is already refreshing.")

    KEYS = {
        ord("h"): move_sideways, curses.KEY_LEFT: move_sideways, ord("l"): move_sideways, curses.KEY_RIGHT: move_sideways,
        ord("j"): move_vertically, curses.KEY_DOWN: move_vertically, ord("k"): move_vertically, curses.KEY_UP: move_vertically,
        ord("d"): page_down, ord(" "): page_down, ord("u"): page_up, ord("b"): page_up,
        ord("g"): go_first, ord("G"): go_last,
        ord("\t"): next_pane, getattr(curses, "KEY_BTAB", -1): next_pane,
        10: enter, 13: enter, curses.KEY_ENTER: enter,
        ord("m"): toggle_read, ord("M"): mark_all_read, ord("s"): toggle_saved, ord("x"): hide, ord("z"): undo,
        ord("o"): open_original, ord("y"): copy_link,
        ord("e"): toggle_media_size, ord("["): change_image, ord("]"): change_image,
        ord("v"): play_item, ord("V"): play_item, ord("t"): next_renderer,
        ord("1"): pick_renderer, ord("2"): pick_renderer, ord("3"): pick_renderer,
        ord("/"): search, ord("f"): toggle_filters, ord("i"): toggle_health, ord("?"): help, ord("r"): reload,
    }


def self_test() -> None:
    class FakeWindow:
        def __init__(self, keys: list[int]) -> None:
            self.keys = keys

        def getch(self) -> int:
            return self.keys.pop(0) if self.keys else -1

        def timeout(self, _: int) -> None:
            pass

    assert html_to_text("<h1>Hello</h1><p>A &amp; B</p>") == "Hello\nA & B"
    assert html_to_text("<script>x()</script><p>Visible</p>") == "Visible"
    assert html_images('<p>Caption</p><img src="https://example.com/a.jpg?x=1&amp;y=2">') == ("https://example.com/a.jpg?x=1&y=2",)
    assert clean_reddit_body("before<!-- SC_OFF --><p>Actual</p><!-- SC_ON -->after") == "<p>Actual</p>"
    now = datetime.fromisoformat("2026-08-22T16:30:00+00:00")
    timestamp_seconds.cache_clear()
    assert relative_timestamp("2026-08-22T15:29:00Z", now) == "1h"
    assert relative_timestamp("2026-08-22T15:29:00Z", now) == "1h"
    assert timestamp_seconds.cache_info().hits == 1
    assert relative_timestamp("2026-08-21T16:29:00Z", now) == "1d"
    gmail = gmail_items(
        {
            "messages": [
                {
                    "id": "abc123",
                    "subject": "Review",
                    "from": "Ada <ada@example.com>",
                    "date": "2026-08-22T15:29:00Z",
                    "body": "Can you review this?",
                }
            ]
        },
        "Gmail",
    )
    assert gmail == [
        {
            "source": "Gmail",
            "sender": "Ada <ada@example.com>",
            "title": "Review",
            "body": "Can you review this?",
            "published": "2026-08-22T15:29:00Z",
            "url": "https://mail.google.com/mail/u/0/#all/abc123",
            "_kind": "gmail",
        }
    ]
    assert reader_tabs({"_reddit_id": "abc"}, "post") == "[POST]  COMMENTS"
    assert reader_tabs({"_reddit_id": "abc"}, "comments") == " POST  [COMMENTS]"
    assert reader_tabs({"_kind": "release-note"}, "post") == "[API UPDATE]"
    assert reader_tabs({"_kind": "gmail"}, "post") == "[EMAIL]"
    assert reader_tabs({}, "post", "gmail") == "[EMAIL]"
    assert reader_tabs({"video": "test.mp4"}, "post") == "[VIDEO]"
    sources_end, items_end = pane_layout(180)
    assert pane_for_x(0, 180) == "sources"
    assert pane_for_x(sources_end + 1, 180) == "items"
    assert pane_for_x(items_end + 1, 180) == "preview"
    action_item = {"source": "Test", "title": "Actions", "body": "Body", "url": "https://example.com", "image": "image.jpg"}
    formatted_preview_lines.cache_clear()
    action_lines = preview_lines(action_item, 80)
    assert action_lines is preview_lines(action_item, 80)
    assert not any(line[0] == "[ VIEW IMAGE ]" for line in action_lines)
    assert not any(line[0] in {label for _, label in READER_ACTIONS} for line in action_lines)
    assert action_lines[preview_image_row(action_item, 80)][0] == ""
    assert reader_action_at(73, 73) == 0
    assert reader_action_at(73 + len(READER_ACTIONS[0][1]) + 2, 73) == 1
    assert reader_action_at(72, 73) == -1
    assert parse_sgr_mouse("<64;10;5M") == MouseEvent(9, 4, -3)
    assert parse_sgr_mouse("<65;10;5M") == MouseEvent(9, 4, 3)
    assert parse_sgr_mouse("<0;10;5M") == MouseEvent(9, 4, 0, True)
    assert parse_sgr_mouse("<4;10;5M") == MouseEvent(9, 4, 0, True, True)
    assert parse_sgr_mouse("<0;10;5m") == MouseEvent(9, 4)
    assert parse_sgr_mouse("broken") is None
    input_clock = [0.0]
    escape_reader = InputReader(FakeWindow([27]), clock=lambda: input_clock[0])
    assert escape_reader.read(0) == -1
    input_clock[0] = .050
    assert escape_reader.read(0) == 27
    assert InputReader(FakeWindow([27, ord("["), ord("A")])).read(0) == curses.KEY_UP
    assert InputReader(FakeWindow([27, *map(ord, "[<65;10;5M")])).read(0) == MouseEvent(9, 4, 3)
    wheel_window = FakeWindow([27, *map(ord, "[<65;10;5M"), ord("x")])
    assert coalesce_sgr_wheel(InputReader(wheel_window), MouseEvent(9, 4, 3)) == (6, ord("x"))
    pane = inline_image_pane(action_item, 106, 0, 36, 180, 40, 3600, 2000, 73)
    assert pane == MediaPane(73, 8, 180, 40, 1040, 800, 52, 16)
    assert inline_image_pane(action_item, 106, 1, 36, 180, 40, 3600, 2000, 73) is None
    kitty = video_command("test.mp4", "kitty", pane)
    assert "--vo=kitty" in kitty and "--vo-kitty-use-shm=no" in kitty and "--vo-kitty-width=640" in kitty
    assert "--vo=tct" in video_command("test.mp4", "tct")
    assert kitty_image_constraint(1600, 900, pane) == "c=52"
    assert kitty_image_constraint(900, 1600, pane) == "r=16"
    assert move_vertical("sources", 1, 4, 9, 1, 3, 5, 20) == (2, 0, 0)
    assert move_vertical("items", 1, 4, 9, 1, 3, 5, 20) == (1, 4, 0)
    assert move_vertical("preview", 1, 4, 9, 1, 3, 5, 10) == (1, 4, 10)
    assert tab_target("sources", "post", False, True) == ("items", "post")
    assert tab_target("items", "post", False, True) == ("preview", "post")
    assert tab_target("preview", "post", False, True) == ("preview", "comments")
    assert tab_target("preview", "comments", False, True) == ("sources", "post")
    assert tab_target("sources", "post", True, True) == ("preview", "comments")
    assert tab_target("sources", "post", True, False) == ("preview", "post")
    assert horizontal_target("items", -1, 1, True) == ("preview", -1)
    assert horizontal_target("preview", -1, 1, True) == ("preview", 0)
    assert horizontal_target("preview", 0, 1, True) == ("preview", 1)
    assert horizontal_target("preview", 1, -1, True) == ("preview", 0)
    assert horizontal_target("preview", 0, -1, True) == ("preview", -1)
    assert horizontal_target("preview", -1, -1, True) == ("items", -1)
    assert reddit_post_id("https://www.reddit.com/r/test/comments/abc123/title/") == "abc123"
    feed = b'''<feed xmlns="http://www.w3.org/2005/Atom">
      <entry><link href="https://reddit.com/r/test/comments/abc123/title/"/><content>post</content></entry>
      <entry><author><name>/u/alice</name></author><link href="https://reddit.com/r/test/comments/abc123/title/def456/"/><content>&lt;p&gt;reply&lt;/p&gt;</content></entry>
    </feed>'''
    assert parse_comment_feed(feed) == [
        {"author": "/u/alice", "body": "reply", "depth": 0, "url": "https://reddit.com/r/test/comments/abc123/title/def456/"}
    ]
    parsed = parse_comments(
        [{"kind": "t1", "data": {"author": "alice", "body": "parent", "score": 4, "replies": ""}}]
    )
    assert parsed == [{"author": "alice", "body": "parent", "score": 4, "depth": 0}]
    formatted_comment_lines.cache_clear()
    assert comment_lines(parsed, 80) is comment_lines(parsed, 80)
    worker = BackgroundWorker()
    assert worker.submit(("test", "one"), lambda value: value + 1, 1)
    assert not worker.submit(("test", "one"), lambda: None)
    deadline = time.monotonic() + 1
    results: list[WorkResult] = []
    while not results and time.monotonic() < deadline:
        time.sleep(0.005)
        results = worker.poll()
    assert results == [WorkResult(("test", "one"), 2, "")]
    worker.close()
    assert not worker.submit(("test", "two"), lambda: None)
    try:
        fetch_url("data:text/plain,abcdef", max_bytes=3)
        raise AssertionError("oversized response was accepted")
    except ValueError:
        pass
    with tempfile.TemporaryDirectory() as directory:
        source_path = Path(directory) / "source.png"
        staging_path = Path(directory) / "staging"
        staging_path.mkdir()
        source_path.write_bytes(
            base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        )
        materialized = Path(materialize_image(str(source_path), staging_path))
        assert materialized != source_path and materialized.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert png_dimensions(str(materialized)) == (1, 1)
        image_command = kitty_image_command(str(materialized), pane)
        assert image_command.startswith("\0337\033[9;74H\033_G")
        assert "a=T,f=100,t=f,r=16,C=1,q=2" in image_command
        assert base64.standard_b64encode(os.fsencode(materialized)).decode() in image_command
    cache = open_cache(Path(":memory:"))
    cached_source = {"title": "One", "url": "https://example.com/1", "body": "Body"}
    cache_items(cache, "test", [cached_source])
    cached = cached_items(cache, "test")
    assert len(cached) == 1 and cached[0]["_read"] == "0"
    set_item_flag(cache, "test", cached[0], "read", True)
    cache_items(cache, "test", [cached_source])
    assert cached_items(cache, "test")[0]["_read"] == "1"
    cache.close()
    print("self-test passed")


def add_combined_views(sources, queues=None):
    """Prepend descriptors without changing physical source IDs or item state."""
    occupied = {source['id'] for source in sources}
    views = []
    definitions = (VIRTUAL_VIEWS[0], (brief.VIEW, 'Brief'), *VIRTUAL_VIEWS[1:3],
                   *source_groups.update_views(sources), *VIRTUAL_VIEWS[3:],
                   *((view, label) for view, label, _ in source_groups.topics(sources)))
    for view, title in definitions:
        identity = f'__{view}__'
        while identity in occupied:
            identity += '_'
        occupied.add(identity)
        rows = (() if view == brief.VIEW else queues.rows(view=view)) if queues and view != 'health' else view_items(view, sources)
        views.append({'id': identity, 'title': title, 'type': 'combined', 'view': view, '_items': rows})
    sources[:0] = views


def run_cached_ui(sources: list[dict[str, str]], cache: Path, restart_notice: RestartNotice | None = None, *, lease=None) -> None:
    if lease is None:
        with CacheLease(cache) as owned:
            return run_cached_ui(sources,cache,restart_notice,lease=owned)
    try:
        catalog = load_sources(Path(__file__).with_name('dashboard.toml'))
    except (OSError, ValueError):
        catalog = []  # Grouping is cosmetic; an unavailable catalog is not a fetch failure.
    source_groups.assign_groups(sources, catalog)
    del catalog
    connection = open_cache(cache)
    body_store = None
    queues = None
    checkpoints = None
    writes = None
    status = "Loaded cached content. Press r to refresh the selected source."
    try:
        body_store = BodyStore(connection)
        for source in sources:
            author_mutes.apply(connection, source)
        backend = cache_backend.describe(connection)
        readonly=bool(connection.execute('PRAGMA query_only').fetchone()[0])
        # Paused, failing and unchanged sources never import, so also expire at
        # launch, before the first unread counts are taken.
        expired = 0
        if not readonly:
            with connection:
                now = time.time()
                expired = sum(expire_unread(connection, source['id'], unread_day_limit(source), now) for source in sources)
        checkpoints = cache_backend.Checkpoints(connection) if not body_store.readonly_uri or readonly else None
        # Private :memory: caches have no thread-owned read-only URI. Preserve
        # their existing bounded-fixture search path; normal disk caches page.
        if body_store.readonly_uri:
            queues = make_queue_store(connection, sources, body_store, repair=readonly)
        for source in sources:
            source.update(_cache_journal=backend['journal'], _cache_sqlite=backend['sqlite'],
                          _cache_notice=(checkpoints.notice if checkpoints else '') or backend['notice'])
            local_failure = ''
            if source['type'] == 'local' and not source_groups.paused(source):
                # Local config is the source of truth, not a cached old media
                # path. This is a single static record; no media is opened or
                # downloaded, and the existing cache upsert preserves flags.
                try:
                    commit_source_refresh(connection, source, SourceRefresh(source_items(source)))
                except (sqlite3.Error, ValueError, TypeError, OSError) as error:
                    local_failure = cache_error_message(error)
            items = queues.rows(source_id=source['id'], raw=True) if queues else cached_items(connection, source["id"], body_store=body_store)
            load_source_state(connection, source)
            if local_failure:
                record_refresh_failure(connection, source, local_failure)
            has_items = bool(connection.execute('SELECT 1 FROM items WHERE source_id = ? AND hidden = 0 LIMIT 1', (source['id'],)).fetchone()) if queues else bool(items)
            if not has_items:
                source["_needs_refresh"] = "1"
            source["_items"] = items
            if queues:
                source['_display_items'] = queues.rows(source_id=source['id'])
            else:
                apply_source_filters(source)
        add_combined_views(sources, queues)
        sidebar = source_groups.Sidebar(sources)
        if queues and not readonly:
            catalog=cache_jobs.Catalog.freeze(sources,queues.settings,filter_values)
            helpers=cache_jobs.Helpers(commit_source_refresh,SourceRefresh,record_source_error,load_source_state)
            source_ids=tuple(source.policy.identity for source in catalog.sources)
            def prepare(connection,check):
                for identity in source_ids:
                    ensure_item_summaries(connection,identity,check=check)
                check()
            writes=ui_writes.Writes(cache,catalog,helpers,queues,sources,
                cache_jobs.View(False,queues.cutoff),pin=lease.pin(),prepare=prepare)
        failed = sum(bool(source.get("_error")) for source in sources if not source_groups.paused(source))
        status = (
            f"Cached content ready. {failed} source{'s' if failed != 1 else ''} unavailable."
            if failed
            else "Cached content ready. Press r to refresh the selected source."
        )
        if expired:
            status = f"Marked {expired:,} old unread post{'s' if expired != 1 else ''} read (unread_days). " + status
        curses.wrapper(run_ui, sources, connection, status, body_store, queues, checkpoints, sidebar, restart_notice, writes)
    finally:
        if writes is not None:writes.close(2)
        if checkpoints is not None:
            checkpoints.close()
        if queues is not None:
            queues.close()
        if body_store is not None:
            body_store.close()
        connection.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="TOML source configuration")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="SQLite cache path")
    parser.add_argument("--json", type=Path, help="List of {source,title,body,url,image,video} objects")
    parser.add_argument("--feed", action="append", default=[], help="RSS/Atom URL; repeat for multiple feeds")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--diagnose-input", action="store_true", help="show raw keyboard and mouse events")
    parser.add_argument("--check-sources", action="store_true", help="compare configured sources with shared defaults; no network or cache access")
    parser.add_argument("--check-cache", action="store_true", help="inspect existing cache journal/SQLite safety; no sources, migration, or content")
    parser.add_argument("--refresh-once", action="store_true", help="collect due non-mail feeds into the cache, then exit; no UI or media")
    parser.add_argument("--source", action="append", default=[], help="source id for --refresh-once; repeat to collect a subset")
    args = parser.parse_args()
    if args.source and not args.refresh_once:
        parser.error("--source requires --refresh-once")
    if args.check_cache:
        if args.json or args.feed or args.self_test or args.diagnose_input or args.check_sources or args.refresh_once:
            parser.error("--check-cache cannot be combined with collection, input diagnostics, source checks, or input overrides")
        try:
            report = cache_backend.inspect(args.cache)
        except (OSError, sqlite3.Error):
            print(json.dumps({'mode': 'check-cache', 'status': 'error', 'reason': 'cache_unavailable'}))
            raise SystemExit(2) from None
        print(json.dumps({'mode': 'check-cache', 'status': 'ok', **report}, indent=2))
        return
    if args.refresh_once and (args.json or args.feed or args.self_test or args.diagnose_input or args.check_sources):
        parser.error("--refresh-once cannot be combined with --json, --feed, --self-test, --diagnose-input, or --check-sources")
    if args.check_sources:
        if args.json or args.feed or args.self_test or args.diagnose_input:
            parser.error("--check-sources cannot be combined with --json, --feed, --self-test, or --diagnose-input")
        configured = load_sources(args.config)
        shared = load_sources(Path(__file__).with_name("dashboard.toml"))
        print(json.dumps(source_audit.audit_sources(configured, shared), indent=2))
        return
    if args.self_test:
        self_test()
        return
    if args.diagnose_input:
        curses.wrapper(diagnose_terminal)
        return

    restart_notice = (None if args.refresh_once else RestartNotice.for_session(
        Path(__file__).parent, config=None if args.json or args.feed else args.config))
    if args.json:
        sources = [{"id": "json", "title": args.json.stem, "type": "json", "path": str(args.json)}]
    elif args.feed:
        sources = [
            {
                "id": f"feed-{index + 1}",
                "title": urllib.parse.urlparse(url).netloc or f"Feed {index + 1}",
                "type": "rss",
                "url": url,
            }
            for index, url in enumerate(args.feed)
        ]
    else:
        try:
            sources = load_sources(args.config)
        except (OSError, ValueError, TypeError):
            if not args.refresh_once:
                raise
            print(json.dumps({"mode": "refresh-once", "status": "error", "reason": "configuration_unavailable"}))
            raise SystemExit(2) from None

    if args.refresh_once:
        if str(args.cache) == ":memory:":
            parser.error("--refresh-once requires a disk-backed cache")
        if args.source:
            selected = set(args.source)
            if selected - {source["id"] for source in sources}:
                parser.error("unknown --source id; use an id from your configuration")
            sources = [source for source in sources if source["id"] in selected]
            if any(source["type"] not in HISTORY_SOURCE_TYPES for source in sources):
                parser.error("--refresh-once --source supports only rss, index, huggingface, and sec sources")
    try:
        with CacheLease(args.cache) as lease:
            if not args.refresh_once:
                run_cached_ui(sources, args.cache, restart_notice,lease=lease)
                return
            connection = open_cache(args.cache)
            try:
                report = refresh_once(connection, sources)
            finally:
                connection.close()
            print(json.dumps(report))
            if report["status"] != "ok":
                raise SystemExit(1)
    except CacheBusy:
        if args.refresh_once:
            print(json.dumps({"mode": "refresh-once", "status": "busy", "attempted": 0}))
            raise SystemExit(3) from None
        parser.exit(3, "Cache is in use by another dashboard or collector. Retry after it exits, or use a separate --cache.\n")
    except (OSError, sqlite3.Error):
        if not args.refresh_once:
            raise
        print(json.dumps({"mode": "refresh-once", "status": "error", "reason": "cache_unavailable"}))
        raise SystemExit(2) from None
    except KeyboardInterrupt:
        if not args.refresh_once:
            raise
        print(json.dumps({"mode": "refresh-once", "status": "interrupted"}))
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
