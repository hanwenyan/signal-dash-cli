#!/usr/bin/env python3
"""Small Ghostty dashboard spike. No Python packages required."""

from __future__ import annotations

import argparse
import atexit
import base64
from collections import OrderedDict
from collections.abc import Callable
import curses
from datetime import datetime
from email.utils import parsedate_to_datetime
import fcntl
from functools import lru_cache
import hashlib
import html
from html.parser import HTMLParser
import ipaddress
import json
import os
from pathlib import Path
import queue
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

DEFAULT_FEED = "https://www.reddit.com/r/accelerate/.rss"


def default_config(directory: Path) -> Path:
    local = directory / "dashboard.local.toml"
    return local if local.exists() else directory / "dashboard.toml"


DEFAULT_CONFIG = default_config(Path(__file__).parent)
DEFAULT_CACHE = Path(__file__).with_name("dashboard.sqlite3")
_reddit_token: tuple[str, float] | None = None
INLINE_IMAGE_COLS = 52
INLINE_IMAGE_ROWS = 16
READER_ACTIONS = (("open", "[ OPEN ORIGINAL ]"), ("copy", "[ COPY LINK ]"))
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_COMMENTS_CACHED = 12
MAX_IMAGES_CACHED = 8
MAX_IMAGES_PREFETCHED = 3
TODAY_SECONDS = 24 * 60 * 60
VIRTUAL_VIEWS = (("today", "Today"), ("unread", "Unread"), ("saved", "Saved"), ("media", "Media"), ("mail", "Mail"))
TRACKING_QUERY_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "ref_src", "ref_url", "source"}


class MediaPane(NamedTuple):
    left: int
    top: int
    terminal_cols: int
    terminal_rows: int
    width_px: int
    height_px: int
    display_cols: int
    display_rows: int


class MouseEvent(NamedTuple):
    x: int
    y: int
    wheel: int = 0
    left_click: bool = False
    shift: bool = False


class WorkResult(NamedTuple):
    key: tuple[str, str]
    value: object | None
    error: str


class BackgroundWorker:
    def __init__(self) -> None:
        self.requests: queue.Queue[tuple[tuple[str, str], Callable[..., object], tuple[object, ...]] | None] = queue.Queue()
        self.results: queue.SimpleQueue[WorkResult] = queue.SimpleQueue()
        self.pending: set[tuple[str, str]] = set()
        self.closed = False
        self.thread = threading.Thread(target=self._run, daemon=True, name="dashboard-io")
        self.thread.start()

    def submit(self, key: tuple[str, str], function: Callable[..., object], *args: object) -> bool:
        if self.closed or key in self.pending:
            return False
        self.pending.add(key)
        self.requests.put((key, function, args))
        return True

    def poll(self) -> list[WorkResult]:
        completed: list[WorkResult] = []
        while True:
            try:
                result = self.results.get_nowait()
            except queue.Empty:
                break
            self.pending.discard(result.key)
            completed.append(result)
        return completed

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        while True:
            try:
                self.requests.get_nowait()
            except queue.Empty:
                break
        self.pending.clear()
        self.requests.put(None)

    def _run(self) -> None:
        while request := self.requests.get():
            key, function, args = request
            try:
                value, error = function(*args), ""
            except Exception as exc:
                value, error = None, f"{type(exc).__name__}: {exc}"
            self.results.put(WorkResult(key, value, error))


class TextExtractor(HTMLParser):
    BLOCKS = {"article", "blockquote", "br", "div", "h1", "h2", "h3", "li", "p", "section", "tr"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.images: list[str] = []
        self.links: list[str] = []
        self.hidden_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "img":
            width, height = (values.get("width") or "").strip(), (values.get("height") or "").strip()
            tiny = width.isdecimal() and height.isdecimal() and int(width) <= 16 and int(height) <= 16
            if values.get("src") and not tiny:
                self.images.append(html.unescape(values["src"] or ""))
        elif tag == "a" and values.get("href"):
            self.links.append(html.unescape(values["href"] or ""))
        if tag in {"script", "style"}:
            self.hidden_depth += 1
        elif not self.hidden_depth and tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self.hidden_depth = max(0, self.hidden_depth - 1)
        elif not self.hidden_depth and tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden_depth:
            self.parts.append(data)


@lru_cache(maxsize=128)
def html_to_text(value: str) -> str:
    parser = TextExtractor()
    parser.feed(value)
    lines = (" ".join(line.split()) for line in html.unescape("".join(parser.parts)).splitlines())
    return "\n".join(line for line in lines if line)


@lru_cache(maxsize=128)
def html_images(value: str) -> tuple[str, ...]:
    parser = TextExtractor()
    parser.feed(value)
    return tuple(dict.fromkeys(parser.images))


@lru_cache(maxsize=128)
def html_links(value: str) -> tuple[str, ...]:
    parser = TextExtractor()
    parser.feed(value)
    return tuple(dict.fromkeys(parser.links))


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
    return list(dict.fromkeys(values))


def image_prefetch_urls(
    items: list[dict[str, str]], start: int, excluded: set[str], limit: int
) -> list[str]:
    selected: list[str] = []
    for item in items[start : start + limit]:
        url = current_media_url(item)
        if url and url not in excluded and url not in selected:
            selected.append(url)
    return selected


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


def item_status_icons(item: dict[str, str]) -> str:
    read = "·" if item.get("_read") == "1" else "●"
    saved = "★" if item.get("_saved") == "1" else " "
    media = "▶" if item.get("video") else ("▣" if item_images(item) else " ")
    return read + saved + media


def enrich_media(item: dict[str, str]) -> None:
    images = list(dict.fromkeys([*item_images(item), *html_images(item.get("body", ""))]))
    if images:
        item["images"] = json.dumps(images)
        item["image"] = images[0]
    if not item.get("video"):
        item["video"] = next(
            (link for link in html_links(item.get("body", "")) if urllib.parse.urlparse(link).netloc == "v.redd.it"),
            "",
        )
    if item.get("video") and not images:
        item["image"] = f"poster:{item['video']}"


def clean_reddit_body(value: str) -> str:
    start, end = "<!-- SC_OFF -->", "<!-- SC_ON -->"
    if start in value and end in value:
        return value.split(start, 1)[1].split(end, 1)[0]
    return value


@lru_cache(maxsize=4096)
def timestamp_seconds(value: str) -> float | None:
    if not value:
        return None
    try:
        timestamp = parsedate_to_datetime(value) if "," in value else datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return timestamp.timestamp()


def relative_timestamp(value: str, now: datetime | None = None) -> str:
    if not value:
        return ""
    timestamp = timestamp_seconds(value)
    if timestamp is None:
        return value
    elapsed = max(0, int((now.timestamp() if now else time.time()) - timestamp))
    if elapsed < 60:
        return "now"
    if elapsed < 3600:
        return f"{elapsed // 60}m"
    if elapsed < 86400:
        return f"{elapsed // 3600}h"
    return f"{elapsed // 86400}d"


def story_url(item: dict[str, str]) -> str:
    if item.get("_kind") not in {None, "", "feed"}:
        return ""
    url = item.get("url", "")
    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return ""
    platform = next((domain for domain in ("reddit.com", "techmeme.com") if host == domain or host.endswith("." + domain)), "")
    if platform:
        for link in html_links(item.get("body", "")):
            try:
                candidate = urllib.parse.urlsplit(link)
                candidate_host = (candidate.hostname or "").lower()
            except ValueError:
                continue
            if candidate.scheme in {"http", "https"} and not (
                candidate_host == platform or candidate_host.endswith("." + platform)
            ):
                parsed, host = candidate, candidate_host
                break
    if parsed.scheme not in {"http", "https"} or not host:
        return ""
    host = host.removeprefix("www.")
    try:
        port = parsed.port
    except ValueError:
        return ""
    if port and port not in {80, 443}:
        host += f":{port}"
    path = parsed.path.rstrip("/") or "/"
    query = sorted(
        (key, value)
        for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in TRACKING_QUERY_KEYS
    )
    return urllib.parse.urlunsplit(("https", host, path, urllib.parse.urlencode(query), ""))


def deduplicate_items(items: list[dict[str, str]]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    positions: dict[str, int] = {}
    for item in items:
        key = story_url(item)
        if not key or key not in positions:
            if key:
                positions[key] = len(result)
            result.append(item)
            continue
        index = positions[key]
        current = result[index]
        grouped = current.get("_group_items")
        members = list(grouped) if isinstance(grouped, list) else [current]
        members.append(item)
        group = dict(current)
        group["_group_items"] = members  # type: ignore[assignment]
        group["_dedupe_count"] = str(len(members))
        group["_source_links"] = json.dumps(
            [{"source": member.get("source", ""), "url": member.get("url", "")} for member in members]
        )
        group["source"] = " + ".join(dict.fromkeys(member.get("source", "") for member in members if member.get("source")))
        group["url"] = key
        group["_read"] = "1" if all(member.get("_read") == "1" for member in members) else "0"
        group["_saved"] = "1" if any(member.get("_saved") == "1" for member in members) else "0"
        for field in ("_reddit_id", "image", "images", "video"):
            if not group.get(field):
                group[field] = next((member.get(field, "") for member in members if member.get(field)), "")
        result[index] = group
    return result


def view_items(view: str, sources: list[dict[str, object]], now: float | None = None) -> list[dict[str, str]]:
    cutoff = (time.time() if now is None else now) - TODAY_SECONDS
    items: list[dict[str, str]] = []
    for source in sources:
        if source.get("type") == "combined":
            continue
        for item in source.get("_items", []):
            if not isinstance(item, dict) or item.get("_hidden") == "1":
                continue
            published = timestamp_seconds(str(item.get("published", "")))
            if view == "today" and (source.get("type") == "local" or (published is not None and published < cutoff)):
                continue
            if view == "unread" and item.get("_read") == "1":
                continue
            if view == "saved" and item.get("_saved") != "1":
                continue
            if view == "media" and not (item_images(item) or item.get("video")):
                continue
            if view == "mail" and source.get("type") != "gmail":
                continue
            items.append(item)
    return deduplicate_items(sorted(items, key=lambda item: timestamp_seconds(item.get("published", "")) or 0, reverse=True))


def search_items(items: list[dict[str, str]], query: str) -> list[dict[str, str]]:
    items = [item for item in items if item.get("_hidden") != "1"]
    terms = query.casefold().split()
    if not terms:
        return items
    return [
        item
        for item in items
        if all(
            term
            in " ".join(
                (item.get("title", ""), item.get("sender", ""), item.get("source", ""), html_to_text(item.get("body", "")))
            ).casefold()
            for term in terms
        )
    ]


def load_sources(path: Path) -> list[dict[str, str]]:
    data = tomllib.loads(path.read_text())
    configured = data.get("sources")
    if not isinstance(configured, list) or not configured:
        raise ValueError("dashboard.toml must contain at least one [[sources]] entry")
    sources: list[dict[str, str]] = []
    source_ids: set[str] = set()
    for index, value in enumerate(configured):
        if not isinstance(value, dict):
            raise ValueError("each source must be a TOML table")
        source = {str(key): str(item) for key, item in value.items()}
        source.setdefault("id", f"source-{index + 1}")
        source.setdefault("title", source["id"])
        if source["id"] in source_ids:
            raise ValueError(f"duplicate source id: {source['id']}")
        source_ids.add(source["id"])
        if source.get("type") not in {"rss", "gmail", "local"}:
            raise ValueError(f"source {source['id']} must use type 'rss', 'gmail', or 'local'")
        if source["type"] == "rss" and not source.get("url"):
            raise ValueError(f"RSS source {source['id']} requires a url")
        sources.append(source)
    return sources


def source_items(source: dict[str, str]) -> list[dict[str, str]]:
    if source["type"] == "rss":
        items = load_feed(source["url"])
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


def item_id(source_id: str, item: dict[str, str]) -> str:
    identity = "\0".join((source_id, item.get("url", ""), item.get("title", ""), item.get("video", "")))
    return hashlib.sha256(identity.encode()).hexdigest()[:20]


def open_cache(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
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
            error TEXT NOT NULL DEFAULT ''
        )"""
    )
    if "hidden" not in {row[1] for row in connection.execute("PRAGMA table_info(items)")}:
        connection.execute("ALTER TABLE items ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
    connection.commit()
    return connection


def cache_items(connection: sqlite3.Connection, source_id: str, items: list[dict[str, str]]) -> None:
    with connection:
        states = {
            stable_id: (read, saved, hidden)
            for stable_id, read, saved, hidden in connection.execute(
                "SELECT item_id, read, saved, hidden FROM items WHERE source_id = ?", (source_id,)
            )
        }
        connection.execute("DELETE FROM items WHERE source_id = ? AND saved = 0 AND hidden = 0", (source_id,))
        for position, item in enumerate(items):
            stable_id = item_id(source_id, item)
            read, saved, hidden = states.get(stable_id, (0, 0, 0))
            connection.execute(
                """INSERT INTO items (source_id, item_id, position, data, read, saved, hidden, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(source_id, item_id) DO UPDATE SET
                     position = excluded.position, data = excluded.data, updated_at = excluded.updated_at""",
                (source_id, stable_id, position, json.dumps(item), read, saved, hidden, time.time()),
            )
        connection.execute(
            """INSERT INTO source_state (source_id, refreshed_at, error) VALUES (?, ?, '')
               ON CONFLICT(source_id) DO UPDATE SET refreshed_at = excluded.refreshed_at, error = ''""",
            (source_id, time.time()),
        )


def cached_items(connection: sqlite3.Connection, source_id: str) -> list[dict[str, str]]:
    rows = connection.execute(
        "SELECT item_id, data, read, saved, hidden FROM items WHERE source_id = ? AND hidden = 0 ORDER BY position",
        (source_id,),
    ).fetchall()
    items: list[dict[str, str]] = []
    for stable_id, payload, read, saved, hidden in rows:
        item = {str(key): str(value) for key, value in json.loads(payload).items()}
        enrich_media(item)
        item.update(
            {"_item_id": stable_id, "_source_id": source_id, "_read": str(read), "_saved": str(saved), "_hidden": str(hidden)}
        )
        items.append(item)
    return items


def set_item_flag(
    connection: sqlite3.Connection, source_id: str, item: dict[str, str], flag: str, value: bool
) -> None:
    if flag not in {"read", "saved", "hidden"}:
        raise ValueError("invalid item flag")
    grouped = item.get("_group_items")
    targets = grouped if isinstance(grouped, list) else [item]
    with connection:
        for target in targets:
            target_source = target.get("_source_id", source_id)
            stable_id = target.get("_item_id") or item_id(target_source, target)
            connection.execute(
                f"UPDATE items SET {flag} = ? WHERE source_id = ? AND item_id = ?", (value, target_source, stable_id)
            )
            target[f"_{flag}"] = "1" if value else "0"
    item[f"_{flag}"] = "1" if value else "0"


def mark_item_read_on_leave(
    connection: sqlite3.Connection,
    source: dict[str, str],
    item: dict[str, str],
    previous_index: int,
    next_index: int,
) -> int:
    if next_index == previous_index:
        return next_index
    set_item_flag(connection, source["id"], item, "read", True)
    return next_index - 1 if source.get("view") == "unread" and next_index > previous_index else next_index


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
) -> bytes:
    validate_public_http_url(url)
    request_headers = {"User-Agent": os.getenv("REDDIT_USER_AGENT", "GhosttyDashboard/0.1 (personal reader)")}
    request_headers.update(headers or {})
    request = urllib.request.Request(url, headers=request_headers, data=data)
    macos_ca = Path("/etc/ssl/cert.pem")
    context = ssl.create_default_context(cafile=macos_ca if macos_ca.exists() else None)
    opener = urllib.request.build_opener(PublicRedirectHandler(), urllib.request.HTTPSHandler(context=context))
    with opener.open(request, timeout=15) as response:
        length = response.headers.get("Content-Length")
        if length and length.isdecimal() and int(length) > max_bytes:
            raise ValueError(f"response exceeds {max_bytes // (1024 * 1024)} MiB limit")
        payload = response.read(max_bytes + 1)
    if len(payload) > max_bytes:
        raise ValueError(f"response exceeds {max_bytes // (1024 * 1024)} MiB limit")
    return payload


def validate_public_http_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("URL must use HTTP(S)")
    try:
        addresses = [ipaddress.ip_address(parsed.hostname)]
    except ValueError:
        addresses = {
            ipaddress.ip_address(result[4][0])
            for result in socket.getaddrinfo(
                parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM
            )
        }
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError("URL resolves to a non-public address")


class PublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: object, fp: object, code: int, msg: str, headers: object, newurl: str) -> object:
        validate_public_http_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def materialize_image(url: str, directory: Path) -> str:
    if url.startswith("poster:"):
        return materialize_video_thumbnail(url.removeprefix("poster:"), directory)
    local = Path(urllib.request.url2pathname(urllib.parse.urlparse(url).path)) if url.startswith("file:") else Path(url)
    digest = hashlib.sha256(url.encode()).hexdigest()
    source = directory / f"{digest}.source"
    target = directory / f"{digest}.png"
    if local.is_file():
        if local.stat().st_size > MAX_RESPONSE_BYTES:
            raise ValueError("image exceeds 8 MiB limit")
        shutil.copyfile(local, source)
    else:
        if urllib.parse.urlparse(url).scheme not in {"http", "https"}:
            raise ValueError("image must be a local file or HTTP(S) URL")
        source.write_bytes(fetch_url(url))
    try:
        result = subprocess.run(
            ["sips", "-s", "format", "png", str(source), "--out", str(target)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
            check=False,
        )
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "image conversion failed")
    finally:
        source.unlink(missing_ok=True)
    return str(target)


def video_thumbnail_command(url: str, output: Path) -> list[str]:
    return [
        "yt-dlp",
        "--no-playlist",
        "--no-progress",
        "--skip-download",
        "--write-thumbnail",
        "--convert-thumbnails",
        "png",
        "--output",
        str(output),
        url,
    ]


def materialize_video_thumbnail(url: str, directory: Path) -> str:
    digest = hashlib.sha256(url.encode()).hexdigest()
    target = directory / f"{digest}.png"
    result = subprocess.run(
        video_thumbnail_command(url, directory / f"{digest}.%(ext)s"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        timeout=20,
        check=False,
    )
    if result.returncode or not target.is_file():
        target.unlink(missing_ok=True)
        raise RuntimeError(result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "video thumbnail unavailable")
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


def load_feed(url: str) -> list[dict[str, str]]:
    root = ET.fromstring(fetch_url(url))

    entries = root.findall(".//item") or root.findall("{http://www.w3.org/2005/Atom}entry")
    items: list[dict[str, str]] = []
    for entry in entries[:50]:
        atom = "{http://www.w3.org/2005/Atom}"
        title = child_text(entry, "title") or child_text(entry, atom + "title")
        body = child_text(entry, "description") or child_text(entry, atom + "content") or child_text(entry, atom + "summary")
        published = (
            child_text(entry, "pubDate")
            or child_text(entry, atom + "published")
            or child_text(entry, atom + "updated")
        )
        link = child_text(entry, "link")
        if not link:
            link_node = entry.find(atom + "link")
            link = "" if link_node is None else link_node.attrib.get("href", "")
        source = "r/accelerate · live RSS" if url == DEFAULT_FEED else url
        cleaned_body = clean_reddit_body(body) if reddit_post_id(link) else body
        item = {
            "source": source,
            "title": title or "Untitled",
            "body": cleaned_body,
            "url": link,
            "published": published,
            "_kind": "feed",
        }
        enrich_media(item)
        if post_id := reddit_post_id(link):
            item["_reddit_id"] = post_id
        items.append(item)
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
        if exc.code in {403, 429}:
            raise RuntimeError("Reddit blocked anonymous comments; configure Reddit OAuth") from exc
        raise


def video_command(
    path: str,
    renderer: str,
    pane: MediaPane | None = None,
) -> list[str]:
    if renderer == "kitty":
        output = ["--vo=kitty", "--vo-kitty-use-shm=no", "--vf=fps=30", "--framedrop=vo"]
        if pane:
            output.extend(
                [
                    f"--vo-kitty-left={pane.left}",
                    f"--vo-kitty-top={pane.top}",
                    f"--vo-kitty-cols={pane.terminal_cols}",
                    f"--vo-kitty-rows={pane.terminal_rows}",
                    f"--vo-kitty-width={pane.width_px}",
                    f"--vo-kitty-height={pane.height_px}",
                    "--vo-kitty-alt-screen=no",
                    "--vo-kitty-config-clear=no",
                    "--really-quiet",
                ]
            )
    else:
        output = ["--vo=tct", "--vo-tct-algo=half-blocks"]
    return ["mpv", "--no-config", "--profile=sw-fast", "--cache=yes", "--cache-secs=8", *output, path]


def pane_layout(width: int) -> tuple[int, int]:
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
) -> None:
    height, width = stdscr.getmaxyx()
    _, items_end = pane_layout(width)
    pixel_width, pixel_height = terminal_pixel_size(sys.stdout.fileno(), width, height)
    pane = media_pane(width, height, pixel_width, pixel_height, items_end + 3, 3, width - items_end - 4, height - 4)
    if renderer == "kitty":
        stdscr.addnstr(height - 2, 1, "Playing inline · Kitty raster", width - 2, curses.A_DIM)
        controls = " Space Pause/Resume   ←/→ Seek   q Stop and return "
        stdscr.addnstr(height - 1, 0, controls.ljust(width - 1), width - 1, curses.A_REVERSE)
        stdscr.refresh()
        curses.def_prog_mode()
        subprocess.run(video_command(path, renderer, pane), check=False)
        clear_terminal_graphics()
        curses.reset_prog_mode()
        stdscr.clearok(True)
        stdscr.clear()
    else:
        curses.endwin()
        try:
            subprocess.run(video_command(path, renderer), check=False)
        finally:
            curses.doupdate()
            stdscr.clearok(True)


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


def png_dimensions(path: str) -> tuple[int, int]:
    with open(path, "rb") as image:
        header = image.read(24)
    if len(header) != 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        raise ValueError("image renderer produced an invalid PNG")
    return struct.unpack(">II", header[16:24])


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


@lru_cache(maxsize=64)
def formatted_preview_lines(
    source: str, sender: str, age: str, title: str, body: str, media: str, width: int
) -> tuple[tuple[str, int], ...]:
    metadata = " · ".join(filter(None, (source, sender, age)))
    lines: list[tuple[str, int]] = [(metadata, curses.A_DIM), ("", curses.A_NORMAL)]
    lines.extend((line, curses.A_BOLD) for line in textwrap.wrap(title, width))
    if media:
        lines.append((media, curses.A_DIM | curses.A_BOLD))
        lines.extend([("", curses.A_NORMAL)] * (INLINE_IMAGE_ROWS + 1))
    lines.extend([("", curses.A_NORMAL), ("─" * width, curses.A_DIM), ("", curses.A_NORMAL)])
    for paragraph in html_to_text(body).splitlines():
        lines.extend((line, curses.A_NORMAL) for line in (textwrap.wrap(paragraph, width) or [""]))
        lines.append(("", curses.A_NORMAL))
    return tuple(lines)


def preview_lines(item: dict[str, str], width: int) -> tuple[tuple[str, int], ...]:
    return formatted_preview_lines(
        item.get("source", ""),
        item.get("sender", ""),
        relative_timestamp(item.get("published", "")),
        item.get("title", "Untitled"),
        item.get("body", ""),
        media_label(item),
        width,
    )


def preview_image_row(item: dict[str, str], width: int) -> int:
    return 4 + len(textwrap.wrap(item.get("title", "Untitled"), width))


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
        return "Opened the original link." if webbrowser.open(url) else "Could not open the link."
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
) -> MediaPane | None:
    row = preview_image_row(item, preview_width) - preview_scroll
    if not current_media_url(item) or preview_scroll or row + INLINE_IMAGE_ROWS > visible_rows:
        return None
    return media_pane(
        terminal_cols,
        terminal_rows,
        pixel_width,
        pixel_height,
        preview_left,
        row + 3,
        min(INLINE_IMAGE_COLS, preview_width),
        INLINE_IMAGE_ROWS,
    )


def reader_tabs(item: dict[str, str], preview_mode: str, source_type: str = "") -> str:
    if item.get("_reddit_id"):
        return "[POST]  COMMENTS" if preview_mode == "post" else " POST  [COMMENTS]"
    if source_type == "gmail" or item.get("_kind") == "gmail":
        return "[EMAIL]"
    if source_type == "local" or item.get("video"):
        return "[VIDEO]"
    return "[ARTICLE]" if item.get("_kind") == "feed" else "[ITEM]"


def pane_for_x(x: int, width: int) -> str:
    sources_end, items_end = pane_layout(width)
    if x <= sources_end:
        return "sources"
    if x <= items_end:
        return "items"
    return "preview"


def parse_sgr_mouse(value: str) -> MouseEvent | None:
    if not value.startswith("<") or value[-1:] not in {"M", "m"}:
        return None
    try:
        button, x, y = (int(part) for part in value[1:-1].split(";"))
    except (TypeError, ValueError):
        return None
    if x < 1 or y < 1:
        return None
    wheel = 0
    if button & 64:
        wheel = -3 if button & 3 == 0 else 3 if button & 3 == 1 else 0
    return MouseEvent(
        x - 1,
        y - 1,
        wheel,
        value[-1] == "M" and button & 3 == 0 and not button & (32 | 64),
        bool(button & 4),
    )


def coalesce_sgr_wheel(
    window: curses.window, initial: MouseEvent
) -> tuple[int, int | MouseEvent | None]:
    total = initial.wheel
    window.timeout(0)
    try:
        for _ in range(8):
            key = read_key(window, 0)
            if key == -1:
                break
            if not isinstance(key, MouseEvent) or not key.wheel or key.wheel * total < 0:
                return max(-18, min(18, total)), key
            total += key.wheel
    finally:
        window.timeout(-1)
    return max(-18, min(18, total)), None


@lru_cache(maxsize=16)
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


def comment_lines(comments: list[dict[str, object]], width: int) -> tuple[tuple[str, int], ...]:
    signature = tuple(
        (
            str(comment.get("author", "[deleted]")),
            str(comment.get("body", "")),
            int(comment["score"]) if "score" in comment else None,
            int(comment.get("depth", 0)),
            int(comment["more"]) if "more" in comment else None,
        )
        for comment in comments
    )
    return formatted_comment_lines(signature, width)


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


def read_key(window: curses.window, idle_timeout: int = -1) -> int | MouseEvent:
    key = window.getch()
    if key != 27:
        return key
    window.timeout(40)
    try:
        prefix, code = window.getch(), window.getch()
    finally:
        window.timeout(idle_timeout)
    if prefix == -1:
        return 27
    if prefix in (ord("["), ord("O")):
        if prefix == ord("[") and code == ord("<"):
            sequence = "<"
            window.timeout(5)
            try:
                for _ in range(30):
                    code = window.getch()
                    if code == -1:
                        return -1
                    sequence += chr(code)
                    if chr(code) in {"M", "m"}:
                        return parse_sgr_mouse(sequence) or -1
            finally:
                window.timeout(idle_timeout)
            return -1
        mapped = {
            ord("A"): curses.KEY_UP,
            ord("B"): curses.KEY_DOWN,
            ord("C"): curses.KEY_RIGHT,
            ord("D"): curses.KEY_LEFT,
            ord("Z"): getattr(curses, "KEY_BTAB", 353),
        }.get(code)
        if mapped is not None:
            return mapped
        if prefix == ord("[") and not 0x40 <= code <= 0x7E:
            window.timeout(5)
            try:
                for _ in range(30):
                    code = window.getch()
                    if code == -1 or 0x40 <= code <= 0x7E:
                        break
            finally:
                window.timeout(idle_timeout)
        return -1
    return -1


def prompt_search(stdscr: curses.window) -> str:
    height, width = stdscr.getmaxyx()
    label = " Search / "
    stdscr.addnstr(height - 2, 0, label.ljust(width - 1), width - 1, curses.A_REVERSE)
    stdscr.move(height - 2, len(label))
    stdscr.refresh()
    try:
        curses.curs_set(1)
        curses.echo()
        return stdscr.getstr(height - 2, len(label), width - len(label) - 2).decode(errors="replace").strip()
    finally:
        curses.noecho()
        try:
            curses.curs_set(0)
        except curses.error:
            pass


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
) -> int:
    stdscr.erase()
    height, width = stdscr.getmaxyx()
    if height < 12 or width < 96:
        message = "Resize Ghostty to at least 96×12"
        stdscr.addnstr(max(0, height // 2), max(0, (width - len(message)) // 2), message, width - 1, curses.A_BOLD)
        stdscr.refresh()
        return 0

    sources_end, items_end = pane_layout(width)
    source = sources[source_selected]
    selected_item = items[item_selected] if items else {}
    tabs = reader_tabs(selected_item, preview_mode, source.get("type", ""))
    headers = [
        (1, sources_end - 2, " SOURCES ", "sources"),
        (
            sources_end + 2,
            items_end - sources_end - 3,
            f" {source['title'].upper()}{f' /{search_query}' if search_query else ''} ",
            "items",
        ),
        (items_end + 2, width - items_end - 3, f" {tabs} ", "preview"),
    ]
    for left, size, label, pane_focus in headers:
        stdscr.addnstr(
            0,
            left,
            label.ljust(size),
            size,
            curses.A_BOLD | (curses.A_REVERSE if focus == pane_focus else 0),
        )
    stdscr.hline(1, 0, curses.ACS_HLINE, width - 1)
    stdscr.vline(2, sources_end, curses.ACS_VLINE, height - 4)
    stdscr.vline(2, items_end, curses.ACS_VLINE, height - 4)

    visible = height - 4
    source_start = max(0, source_selected - visible + 1)
    for row, listed_source in enumerate(sources[source_start : source_start + visible], start=2):
        index = source_start + row - 2
        listed_items = listed_source.get("_items", [])
        if listed_source.get("type") != "combined":
            listed_items = deduplicate_items(listed_items)
        unread = sum(item.get("_read") != "1" for item in listed_items)
        suffix = str(unread) if unread else ""
        label = ("! " if listed_source.get("_error") else "") + listed_source["title"]
        label = label[: max(1, sources_end - len(suffix) - 4)]
        line = f" {label}{suffix.rjust(max(1, sources_end - len(label) - 3))} "
        style = (curses.A_REVERSE if focus == "sources" else curses.A_BOLD) if index == source_selected else curses.A_NORMAL
        stdscr.addnstr(row, 1, line.ljust(sources_end - 2), sources_end - 2, style)

    item_width = items_end - sources_end - 3
    item_start = max(0, item_selected - visible + 1)
    for row, item in enumerate(items[item_start : item_start + visible], start=2):
        index = item_start + row - 2
        icons = item_status_icons(item)
        timestamp = relative_timestamp(item.get("published", ""))
        title_width = max(1, item_width - len(icons) - len(timestamp) - (2 if timestamp else 1))
        label = f"{icons} {item.get('title', 'Untitled')[:title_width]}"
        if timestamp:
            label = label[: item_width - len(timestamp) - 1].ljust(item_width - len(timestamp) - 1) + " " + timestamp
        style = (curses.A_REVERSE if focus == "items" else curses.A_BOLD) if index == item_selected else curses.A_NORMAL
        stdscr.addnstr(row, sources_end + 2, label.ljust(item_width), item_width, style)

    preview_width = width - items_end - 4
    item = items[item_selected] if items else {"source": source["title"], "title": "No items", "body": "Press r to refresh this source."}
    lines = comment_lines(comments or [], preview_width) if preview_mode == "comments" else preview_lines(item, preview_width)
    preview_visible = visible - 2 if item.get("url") else visible
    max_scroll = max(0, len(lines) - preview_visible)
    preview_scroll = min(preview_scroll, max_scroll)
    for row, (line, style) in enumerate(lines[preview_scroll : preview_scroll + preview_visible], start=2):
        stdscr.addnstr(row, items_end + 2, line, preview_width, style)
    if item.get("url"):
        left = items_end + 2
        for index, (_, label) in enumerate(READER_ACTIONS):
            style = curses.A_BOLD | (curses.A_REVERSE if focus == "preview" and reader_action == index else 0)
            stdscr.addnstr(height - 3, left, label, min(len(label), width - left - 1), style)
            left += len(label) + 2

    position = f"{item_selected + 1}/{len(items)}" if items else "0/0"
    stdscr.addnstr(height - 2, 1, status, width - len(position) - 3, curses.A_DIM)
    stdscr.addnstr(height - 2, width - len(position) - 1, position, len(position), curses.A_DIM)
    action = {"sources": "Source", "items": "Select", "preview": "Scroll"}[focus]
    contextual = ""
    if item.get("url"):
        contextual += "   → Actions   o Open   y Copy"
    if len(item_images(item)) > 1:
        contextual += "   ←/→ Gallery"
    if item.get("video"):
        contextual += "   v Video"
    controls = (
        f" Tab/⇧Tab Pane   ↑↓/jk {action}   Enter Open{contextual}   / Search   m Read   s Save   x Hide   r Refresh   ? Help   q Quit "
        if width >= 120
        else f" Tab/⇧Tab Pane  ↑↓ {action}  Enter Open{contextual}  / Search  r Refresh  ? Help  q Quit "
    )
    stdscr.addnstr(height - 1, 0, controls.ljust(width - 1), width - 1, curses.A_REVERSE)
    stdscr.refresh()
    return max_scroll


def show_help(stdscr: curses.window, renderer: str) -> None:
    height, width = stdscr.getmaxyx()
    lines = [
        "KEYBOARD",
        "",
        "Click              Focus/select or activate reader buttons",
        "Double-click item  Focus the selected item or play its video",
        "Mouse wheel        Move or scroll the pane under the pointer",
        "Shift-drag         Native Ghostty text selection",
        "← / → or h / l    Focus sources / items / reader",
        "→ in reader       Select Open / Copy; ← moves back",
        "Tab / Shift-Tab   Move forward / backward through panes",
        "↑ / ↓ or j / k    Move within the focused pane",
        "/                  Search the selected source; empty clears",
        "u / d             Page preview up / down",
        "Tab               Switch Post / Comments",
        "Enter             Focus, play, or activate selected action",
        "Select next item  Mark the previous item read",
        "● unread   · read   ★ saved",
        "▣ image    ▶ video",
        "m                 Toggle read / unread",
        "s                 Toggle saved",
        "x                 Hide from the dashboard",
        "o                 Always open the original link",
        "y                 Copy the complete original URL",
        "Images            Render automatically in the reader",
        "v                 Play the selected video",
        "t                 Toggle Kitty / TCT video",
        "1 / 2             Select Kitty / TCT directly",
        "r                 Refresh the selected source",
        "g / G             Jump to first / last item",
        "q                 Quit",
        "",
        f"Current video renderer: {renderer.upper()}",
        "Press ? or Esc to close",
    ]
    if len(lines) + 2 > height:
        lines = lines[: max(1, height - 4)] + ["? / Esc closes help"]
    box_height = len(lines) + 2
    box_width = min(58, width - 4)
    top, left = max(0, (height - box_height) // 2), max(0, (width - box_width) // 2)
    window = stdscr.derwin(box_height, box_width, top, left)
    window.timeout(-1)
    window.erase()
    window.border()
    for row, line in enumerate(lines, start=1):
        style = curses.A_BOLD if row == 1 else curses.A_NORMAL
        window.addnstr(row, 2, line, box_width - 4, style)
    window.refresh()
    while window.getch() not in (ord("?"), 27):
        pass


def run_ui(
    stdscr: curses.window,
    sources: list[dict[str, str]],
    connection: sqlite3.Connection,
    initial_status: str,
) -> None:
    set_terminal_mouse(True)
    try:
        _run_ui(stdscr, sources, connection, initial_status)
    finally:
        set_terminal_mouse(False)
        clear_terminal_graphics()


def diagnose_terminal(stdscr: curses.window) -> None:
    stdscr.keypad(False)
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
            key = read_key(stdscr)
            if key in (ord("q"), 27):
                return
            last_event = repr(key)
    finally:
        set_terminal_mouse(False)


def _run_ui(
    stdscr: curses.window,
    sources: list[dict[str, str]],
    connection: sqlite3.Connection,
    initial_status: str,
) -> None:
    try:
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, -1, -1)
        stdscr.bkgd(" ", curses.color_pair(1))
    except curses.error:
        pass
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    # Read escape sequences ourselves. macOS ships an old ncurses that cannot
    # report wheel-down reliably, while Ghostty emits standard SGR mouse input.
    stdscr.keypad(False)
    clear_terminal_graphics()
    stdscr.clearok(True)
    source_selected, item_selected, preview_scroll = 0, 0, 0
    status, renderer, focus = initial_status, "kitty", "sources"
    inline_image = InlineImage()
    mpv_available = bool(shutil.which("mpv"))
    worker = BackgroundWorker()
    image_worker = BackgroundWorker()
    image_temp = tempfile.TemporaryDirectory(prefix="ghostty-dashboard-")

    def cleanup() -> None:
        inline_image.clear()
        worker.close()
        image_worker.close()
        image_temp.cleanup()

    atexit.register(cleanup)
    last_click_at = 0.0
    last_click_position = (-1, -1)
    reader_action = -1
    preview_mode = "post"
    search_query = ""
    search_source_id = sources[source_selected]["id"]
    comments_cache: OrderedDict[str, list[dict[str, object]]] = OrderedDict()
    image_cache: OrderedDict[str, str] = OrderedDict()
    comment_errors: dict[str, str] = {}
    image_errors: dict[str, str] = {}
    sources_by_id = {source["id"]: source for source in sources}
    for source in sources:
        if source.pop("_needs_refresh", ""):
            worker.submit(("refresh", source["id"]), source_items, dict(source))
    if worker.pending:
        status = "Loading uncached sources in the background…"
    ready_results: list[WorkResult] = []
    ready_image_results: list[WorkResult] = []
    pending_key: int | MouseEvent | None = None
    last_content_key: tuple[str, str, str, str, str] | None = None
    while True:
        for result in ready_results or worker.poll():
            kind, identity = result.key
            if kind == "refresh":
                target = sources_by_id.get(identity)
                if not target:
                    continue
                if result.error:
                    target["_error"] = result.error
                    with connection:
                        connection.execute(
                            """INSERT INTO source_state (source_id, error) VALUES (?, ?)
                               ON CONFLICT(source_id) DO UPDATE SET error = excluded.error""",
                            (identity, result.error),
                        )
                    status = f"{target['title']} refresh failed: {result.error}"
                else:
                    fetched = result.value if isinstance(result.value, list) else []
                    cache_items(connection, identity, fetched)
                    target["_items"] = cached_items(connection, identity)
                    target["_error"] = ""
                    status = f"Refreshed {target['title']}: {len(fetched)} items."
                    if sources[source_selected] is target:
                        item_selected, preview_scroll = 0, 0
            elif kind == "comments":
                if result.error:
                    comment_errors[identity] = result.error
                    status = f"Comments unavailable: {result.error}"
                else:
                    comments_cache[identity] = result.value if isinstance(result.value, list) else []
                    comments_cache.move_to_end(identity)
                    while len(comments_cache) > MAX_COMMENTS_CACHED:
                        comments_cache.popitem(last=False)
                    status = f"Loaded {len(comments_cache[identity])} comments."
        ready_results = []
        for result in ready_image_results or image_worker.poll():
            _, identity = result.key
            if result.error or not isinstance(result.value, str):
                image_errors[identity] = result.error or "image download failed"
            else:
                image_cache[identity] = result.value
                image_cache.move_to_end(identity)
                while len(image_cache) > MAX_IMAGES_CACHED:
                    _, evicted = image_cache.popitem(last=False)
                    Path(evicted).unlink(missing_ok=True)
        ready_image_results = []
        for combined in (candidate for candidate in sources if candidate.get("type") == "combined"):
            combined["_items"] = view_items(combined.get("view", "today"), sources)
        source = sources[source_selected]
        if source["id"] != search_source_id:
            search_query, search_source_id = "", source["id"]
        items = search_items(source.get("_items", []), search_query)
        if source.get("type") != "combined":
            items = deduplicate_items(items)
        item_selected = min(item_selected, max(0, len(items) - 1))
        item = items[item_selected] if items else {}
        post_id = item.get("_reddit_id", "")
        content_key = (
            source["id"],
            item.get("_item_id", ""),
            item.get("title", ""),
            item.get("body", ""),
            preview_mode,
        )
        if content_key != last_content_key:
            inline_image.clear()
            stdscr.clearok(True)
            last_content_key = content_key
        if preview_mode == "comments" and post_id and post_id not in comments_cache:
            inline_image.clear()
            if post_id in comment_errors:
                status = f"Comments unavailable: {comment_errors[post_id]}"
            elif worker.submit(("comments", post_id), load_comments, post_id):
                status = "Loading Reddit comments in the background…"
        comments = comments_cache.get(post_id)
        if post_id in comments_cache:
            comments_cache.move_to_end(post_id)
        max_scroll = draw(
            stdscr,
            sources,
            source_selected,
            items,
            item_selected,
            preview_scroll,
            status,
            focus,
            preview_mode,
            comments,
            reader_action,
            search_query,
        )
        height, width = stdscr.getmaxyx()
        _, items_end = pane_layout(width)
        pixel_width, pixel_height = terminal_pixel_size(sys.stdout.fileno(), width, height)
        if preview_mode == "post" and current_media_url(item):
            pane = inline_image_pane(
                item,
                width - items_end - 4,
                preview_scroll,
                height - (6 if item.get("url") else 4),
                width,
                height,
                pixel_width,
                pixel_height,
                items_end + 3,
            )
            if pane:
                image_url = current_media_url(item)
                if image_url in image_errors:
                    inline_image.clear()
                    status = f"Image unavailable: {image_errors[image_url]}"
                elif local_image := image_cache.get(image_url):
                    image_cache.move_to_end(image_url)
                    if not inline_image.show(local_image, pane):
                        image_errors[image_url] = "terminal graphics failed"
                        status = "Image unavailable: terminal graphics failed."
                else:
                    inline_image.clear()
                    if image_worker.submit(("image", image_url), materialize_image, image_url, Path(image_temp.name)):
                        status = "Loading image in the background…"
            else:
                inline_image.clear()
        else:
            inline_image.clear()
        pending_images = {identity for kind, identity in image_worker.pending if kind == "image"}
        available = MAX_IMAGES_PREFETCHED - len(pending_images)
        if available > 0:
            excluded = set(image_cache) | set(image_errors) | pending_images
            for image_url in image_prefetch_urls(items, item_selected, excluded, available):
                image_worker.submit(("image", image_url), materialize_image, image_url, Path(image_temp.name))
        while True:
            idle_timeout = 100 if worker.pending or image_worker.pending else -1
            stdscr.timeout(idle_timeout)
            if pending_key is not None:
                key, pending_key = pending_key, None
            else:
                key = read_key(stdscr, idle_timeout)
            if key != -1:
                break
            ready_results.extend(worker.poll())
            ready_image_results.extend(image_worker.poll())
            if ready_results or ready_image_results:
                break
        if ready_results or ready_image_results:
            continue
        if key in (ord("q"), 27):
            cleanup()
            atexit.unregister(cleanup)
            return
        if isinstance(key, MouseEvent):
            mouse_x, mouse_y = key.x, key.y
            mouse_focus = pane_for_x(mouse_x, stdscr.getmaxyx()[1])
            if key.wheel:
                wheel, pending_key = coalesce_sgr_wheel(stdscr, key)
                previous_source, previous_item = source_selected, item_selected
                focus = mouse_focus
                source_selected, item_selected, preview_scroll = move_vertical(
                    focus,
                    source_selected,
                    item_selected,
                    preview_scroll,
                    wheel,
                    len(sources),
                    len(items),
                    max_scroll,
                )
                if focus == "items":
                    item_selected = mark_item_read_on_leave(
                        connection, source, item, previous_item, item_selected
                    )
                if source_selected != previous_source or item_selected != previous_item:
                    preview_mode = "post"
                reader_action = -1
                continue
            if not key.left_click or key.shift:
                continue
            clicked_at = time.monotonic()
            double_clicked = last_click_position == (mouse_x, mouse_y) and clicked_at - last_click_at <= 0.35
            last_click_at, last_click_position = clicked_at, (mouse_x, mouse_y)
            focus = mouse_focus
            if focus != "preview":
                reader_action = -1
            height, width = stdscr.getmaxyx()
            sources_end, items_end = pane_layout(width)
            visible = height - 4
            if mouse_y == 0 and focus == "preview" and post_id:
                comments_left = items_end + 11
                preview_mode = "comments" if comments_left <= mouse_x < comments_left + 8 else "post"
                preview_scroll = 0
                reader_action = -1
            elif 2 <= mouse_y < height - 2 and focus == "sources":
                source_start = max(0, source_selected - visible + 1)
                selected = source_start + mouse_y - 2
                if selected < len(sources):
                    source_selected, item_selected, preview_scroll, preview_mode = selected, 0, 0, "post"
            elif 2 <= mouse_y < height - 2 and focus == "items":
                item_start = max(0, item_selected - visible + 1)
                selected = item_start + mouse_y - 2
                if selected < len(items):
                    item_selected = mark_item_read_on_leave(connection, source, item, item_selected, selected)
                    preview_scroll, preview_mode = 0, "post"
            elif focus == "preview" and mouse_y == height - 3 and item.get("url"):
                reader_action = reader_action_at(mouse_x, items_end + 2)
                if reader_action >= 0:
                    status = activate_reader_action(item, reader_action)
            elif 2 <= mouse_y < height - 3 and focus == "preview":
                reader_action = -1
            if double_clicked:
                if focus == "sources":
                    focus, status = "items", "Items focused."
                elif focus == "items" and items:
                    item = items[item_selected]
                    if item.get("video") and mpv_available:
                        inline_image.clear()
                        play_video(stdscr, item["video"], renderer)
                    else:
                        focus, preview_mode, preview_scroll = "preview", "post", 0
            continue
        if key in (ord("h"), curses.KEY_LEFT, ord("l"), curses.KEY_RIGHT):
            delta = -1 if key in (ord("h"), curses.KEY_LEFT) else 1
            images = item_images(item)
            index = media_index(item)
            if focus == "preview" and reader_action < 0 and images and (
                (delta < 0 and index > 0) or (delta > 0 and index < len(images) - 1)
            ):
                item["_media_index"] = str(index + delta)
                status = media_label(item)
                continue
            focus, reader_action = horizontal_target(focus, reader_action, delta, bool(item.get("url")))
            status = (
                f"{READER_ACTIONS[reader_action][1].strip('[] ')} selected. Enter activates."
                if reader_action >= 0
                else f"{focus.title()} focused."
            )
        elif key in (ord("j"), curses.KEY_DOWN):
            if focus == "preview" and reader_action >= 0:
                continue
            previous_source, previous_item = source_selected, item_selected
            source_selected, item_selected, preview_scroll = move_vertical(
                focus, source_selected, item_selected, preview_scroll, 1, len(sources), len(items), max_scroll
            )
            if focus == "items":
                item_selected = mark_item_read_on_leave(connection, source, item, previous_item, item_selected)
            if source_selected != previous_source or item_selected != previous_item:
                preview_mode = "post"
                reader_action = -1
        elif key in (ord("k"), curses.KEY_UP):
            if focus == "preview" and reader_action >= 0:
                reader_action = -1
                status = "Post content focused."
                continue
            previous_source, previous_item = source_selected, item_selected
            source_selected, item_selected, preview_scroll = move_vertical(
                focus, source_selected, item_selected, preview_scroll, -1, len(sources), len(items), max_scroll
            )
            if focus == "items":
                item_selected = mark_item_read_on_leave(connection, source, item, previous_item, item_selected)
            if source_selected != previous_source or item_selected != previous_item:
                preview_mode = "post"
                reader_action = -1
        elif key in (ord("d"), ord(" ")):
            reader_action = -1
            preview_scroll = min(max_scroll, preview_scroll + max(1, stdscr.getmaxyx()[0] - 6))
        elif key in (ord("u"), ord("b")):
            reader_action = -1
            preview_scroll = max(0, preview_scroll - max(1, stdscr.getmaxyx()[0] - 6))
        elif key == ord("g"):
            if focus == "sources":
                source_selected = 0
            elif focus == "items":
                item_selected = mark_item_read_on_leave(connection, source, item, item_selected, 0)
            else:
                preview_scroll = 0
            preview_mode = "post"
            reader_action = -1
        elif key == ord("G"):
            if focus == "sources":
                source_selected = len(sources) - 1
                item_selected = 0
            elif focus == "items":
                item_selected = mark_item_read_on_leave(
                    connection, source, item, item_selected, max(0, len(items) - 1)
                )
            else:
                preview_scroll = max_scroll
            preview_mode = "post"
            reader_action = -1
        elif key in (ord("\t"), getattr(curses, "KEY_BTAB", -1)):
            backward = key == getattr(curses, "KEY_BTAB", -1)
            focus, preview_mode = tab_target(focus, preview_mode, backward, bool(post_id))
            preview_scroll = 0
            reader_action = -1
        elif key in (10, 13, curses.KEY_ENTER):
            if focus == "preview" and reader_action >= 0:
                status = activate_reader_action(item, reader_action)
                continue
            if focus == "sources":
                focus, status = "items", "Items focused. ↑/↓ selects an item."
                continue
            if not items:
                status = "No items. Press r to refresh this source."
                continue
            video = item.get("video")
            if video and mpv_available:
                inline_image.clear()
                play_video(stdscr, video, renderer)
                status = f"Returned from {renderer.upper()} playback."
            else:
                focus, preview_mode, preview_scroll = "preview", "post", 0
                status = "Reading in the post pane. Tab opens comments when available."
        elif key == ord("m") and items:
            mark_read = item.get("_read") != "1"
            set_item_flag(connection, source["id"], item, "read", mark_read)
            status = "Marked read." if mark_read else "Marked unread."
        elif key == ord("s") and items:
            saved = item.get("_saved") != "1"
            set_item_flag(connection, source["id"], item, "saved", saved)
            status = "Saved." if saved else "Removed from saved."
        elif key == ord("x") and items:
            set_item_flag(connection, source["id"], item, "hidden", True)
            for candidate in sources:
                candidate["_items"] = [visible for visible in candidate.get("_items", []) if visible is not item]
            status = "Hidden from the dashboard."
        elif key == ord("o"):
            url = item.get("url")
            status = "Opened in the default browser." if url and webbrowser.open(url) else "No link on this item."
        elif key == ord("y"):
            url = item.get("url")
            if url and shutil.which("pbcopy"):
                subprocess.run(["pbcopy"], input=url.encode(), check=False)
                status = "Copied the complete original URL."
            else:
                status = "No link on this item."
        elif key == ord("v"):
            video = item.get("video")
            if video and mpv_available:
                inline_image.clear()
                play_video(stdscr, video, renderer)
                status = f"Returned from {renderer.upper()} playback."
            else:
                status = "This item has no video."
        elif key == ord("t"):
            renderer = "tct" if renderer == "kitty" else "kitty"
            status = f"{renderer.upper()} video rendering selected."
        elif key == ord("1"):
            renderer, status = "kitty", "Kitty raster rendering selected."
        elif key == ord("2"):
            renderer, status = "tct", "TCT half-block character rendering selected."
        elif key == ord("/"):
            inline_image.clear()
            search_query = prompt_search(stdscr)
            item_selected, preview_scroll, reader_action = 0, 0, -1
            status = f"Filtered by /{search_query}." if search_query else "Search cleared."
        elif key == ord("?"):
            inline_image.clear()
            show_help(stdscr, renderer)
        elif key == ord("r"):
            inline_image.clear()
            comment_errors.pop(post_id, None)
            image_errors.pop(current_media_url(item), None)
            targets = (
                [candidate for candidate in sources if candidate.get("type") != "combined"]
                if source.get("type") == "combined"
                else [source]
            )
            submitted = sum(worker.submit(("refresh", target["id"]), source_items, dict(target)) for target in targets)
            if submitted:
                status = f"Refreshing {submitted} source{'s' if submitted != 1 else ''} in the background…"
            else:
                status = f"{source['title']} is already refreshing."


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
    assert read_key(FakeWindow([27])) == 27
    assert read_key(FakeWindow([27, ord("["), ord("A")])) == curses.KEY_UP
    assert read_key(FakeWindow([27, *map(ord, "[<65;10;5M")])) == MouseEvent(9, 4, 3)
    wheel_window = FakeWindow([27, *map(ord, "[<65;10;5M"), ord("x")])
    assert coalesce_sgr_wheel(wheel_window, MouseEvent(9, 4, 3)) == (6, ord("x"))
    pane = inline_image_pane(action_item, 106, 0, 36, 180, 40, 3600, 2000, 73)
    assert pane == MediaPane(73, 8, 180, 40, 1040, 800, 52, 16)
    assert inline_image_pane(action_item, 106, 1, 36, 180, 40, 3600, 2000, 73) is None
    kitty = video_command("test.mp4", "kitty", pane)
    assert "--vo=kitty" in kitty and "--vo-kitty-use-shm=no" in kitty and "--vo-kitty-width=1040" in kitty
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="TOML source configuration")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="SQLite cache path")
    parser.add_argument("--json", type=Path, help="List of {source,title,body,url,image,video} objects")
    parser.add_argument("--feed", action="append", default=[], help="RSS/Atom URL; repeat for multiple feeds")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--diagnose-input", action="store_true", help="show raw keyboard and mouse events")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    if args.diagnose_input:
        curses.wrapper(diagnose_terminal)
        return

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
        sources = load_sources(args.config)

    connection = open_cache(args.cache)
    status = "Loaded cached content. Press r to refresh the selected source."
    try:
        for source in sources:
            items = cached_items(connection, source["id"])
            state = connection.execute(
                "SELECT error FROM source_state WHERE source_id = ?", (source["id"],)
            ).fetchone()
            source["_error"] = state[0] if state else ""
            if not items:
                source["_needs_refresh"] = "1"
            source["_items"] = items
        sources[:0] = [
            {"id": f"__{view}__", "title": title, "type": "combined", "view": view, "_items": view_items(view, sources)}
            for view, title in VIRTUAL_VIEWS
        ]
        failed = sum(bool(source.get("_error")) for source in sources)
        status = (
            f"Cached content ready. {failed} source{'s' if failed != 1 else ''} unavailable."
            if failed
            else "Cached content ready. Press r to refresh the selected source."
        )
        curses.wrapper(run_ui, sources, connection, status)
    finally:
        connection.close()


if __name__ == "__main__":
    main()
