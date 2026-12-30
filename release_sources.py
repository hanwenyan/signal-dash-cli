"""Bounded, text-only readers for official API and model changelog formats.

Dates and sections come from publisher markup, never the fetch clock.
No scripts, images, linked articles, or executable examples are fetched/run.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import html
from html.parser import HTMLParser
import json
import re
from urllib.parse import urljoin, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

from rss_sources import refuse_entity_expansion

RELEASE_URLS = {
    "openai-api": "https://developers.openai.com/api/docs/changelog.md",
    "gemini-api": "https://aistudio.google.com/docs/changelog.md",
    "grok-api": "https://docs.x.ai/developers/release-notes",
    "zai-api": "https://docs.z.ai/release-notes/new-released.md",
    "mistral-api": "https://docs.mistral.ai/resources/release-notes",
    "deepseek-api": "https://api-docs.deepseek.com/updates",
    "claude-api": "https://platform.claude.com/docs/en/release-notes/feed.xml",
    "cohere-api": "https://docs.cohere.com/v2/changelog.rss",
    "minimax-models": "https://platform.minimax.io/docs/release-notes/models.md",
}
COMPLETE_PROVIDERS = frozenset(RELEASE_URLS)
# Request identity must change when a cached representation needs reparsing:
# v1 removes the former 100-note slice; v2 preserves calendar-day precision
# instead of certifying the Gemini/Grok adapter's invented midnight timestamps.
# Claude v2 also preserves the publisher's numeric date-heading suffixes.
ARCHIVE_VERSIONS = {"gemini-api": "3", "grok-api": "2", "zai-api": "1", "claude-api": "3", "cohere-api": "1", "minimax-models": "1"}
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_NOTE_CHARS = 8000
MAX_OPENAI_NOTES = 500
MAX_DATED_NOTES = 500
_MONTHS = {name: index for index, name in enumerate(
    "January February March April May June July August September October November December".split(), 1)}
_MONTHS.update({name[:3]: index for name, index in tuple(_MONTHS.items())})
_MONTHS["Sept"] = 9
_DAY = re.compile(r"^([A-Za-z]+)\s+(\d{1,2})(?:,?\s+(\d{4}))?$")
_MONTH = re.compile(r"^([A-Za-z]+)(?:\s+(\d{4}))?$")
_ANCHOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,255}")
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_HIDDEN = {"script", "style", "nav", "aside", "footer", "button", "svg", "noscript"}
# Mistral's old changelog ended here. Its notes are already cached under other
# identities, so older cards would only repeat them as new unread items.
_MISTRAL_CHANGELOG_END = "2026-10-29"
_CLAUDE_PAGE = "https://platform.claude.com/docs/en/release-notes/overview"


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str]
    children: list[str | _Node] = field(default_factory=list)

    def text(self) -> str:
        return "".join(child if isinstance(child, str) else child.text() for child in self.children)

    def nodes(self):
        yield self
        for child in self.children:
            if isinstance(child, _Node):
                yield from child.nodes()


def _clean(value: str) -> str:
    return " ".join(value.split())


class _Page(HTMLParser):
    """Retain only the known article region; never execute embedded data."""

    def __init__(self, provider: str) -> None:
        super().__init__(convert_charrefs=True)
        self.provider = provider
        self.stack: list[tuple[str, _Node | None, bool]] = []
        self.root: _Node | None = None
        self.root_closed = False
        self.schemas: list[str] = []
        self.json_parts: list[str] | None = None
        self.node_count = self.text_size = self.schema_size = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: value or "" for key, value in attrs}
        parent = self.stack[-1][1] if self.stack else None
        hidden = bool(self.stack and self.stack[-1][2]) or tag in _HIDDEN or "hidden" in attributes or attributes.get("aria-hidden") == "true"
        if self.provider == "deepseek-api" and "hash-link" in attributes.get("class", "").split():
            hidden = True  # Docusaurus's zero-width heading-link glyph is not title/date text.
        if tag == "script" and not (self.stack and self.stack[-1][2]) and attributes.get("type") == "application/ld+json":
            self.json_parts = []
        scope = not hidden and (
            (self.provider == "gemini-api" and tag == "div" and "devsite-article-body" in attributes.get("class", "").split())
            or (self.provider == "grok-api" and tag == "main" and attributes.get("data-prose-wrapper") == "true")
            or (self.provider == "deepseek-api" and tag == "div" and "theme-doc-markdown" in attributes.get("class", "").split())
            or (self.provider in {"claude-api", "cohere-api"} and tag == "article")
            or (self.provider == "mistral-api" and tag == "main")
            or (self.provider == "xai-news" and tag == "body")
            or (self.provider == "claude-product" and tag == "main")
            or (self.provider == "modelstudio-models" and tag == "article" and "markdown-body" in attributes.get("class", "").split())
        )
        node = None
        if scope or (parent is not None and not hidden and tag not in _VOID):
            self.node_count += 1
            if self.node_count > 20000:
                raise ValueError("API changelog exceeds supported element count")
            node = _Node(tag, attributes)
            if scope:
                if self.root is not None:
                    raise ValueError("API changelog has ambiguous article regions")
                self.root = node
            elif parent is not None:
                parent.children.append(node)
        if tag in _VOID:
            if tag == "br" and parent is not None and not hidden:
                parent.children.append("\n")
            return
        if len(self.stack) >= 128:
            raise ValueError("API changelog exceeds supported HTML nesting")
        self.stack.append((tag, node, hidden))

    def handle_endtag(self, tag: str) -> None:
        if (self.provider in {'claude-product', 'modelstudio-models'} and self.root is not None and not self.root_closed
                and tag not in _VOID and (not self.stack or self.stack[-1][0] != tag)):
            raise ValueError('page is incomplete or unbalanced')
        if tag == "script" and self.json_parts is not None:
            self.schemas.append("".join(self.json_parts))
            self.json_parts = None
        index = next((i for i in range(len(self.stack) - 1, -1, -1) if self.stack[i][0] == tag), None)
        if index is not None:
            if self.stack[index][1] is self.root and self.root is not None:
                self.root_closed = True
            del self.stack[index:]

    def handle_data(self, data: str) -> None:
        if self.json_parts is not None:
            self.schema_size += len(data)
            if self.schema_size > 128 * 1024:
                raise ValueError("API changelog exceeds supported page metadata size")
            self.json_parts.append(data)
        elif self.stack and self.stack[-1][1] is not None:
            self.text_size += len(data)
            if self.text_size > 1024 * 1024:
                raise ValueError("API changelog exceeds supported text size")
            self.stack[-1][1].children.append(data)


def _blocks(node: _Node) -> list[str]:
    if node.tag == "tr":
        return [" | ".join(_clean(child.text()) for child in node.children if isinstance(child, _Node) and child.tag in {"th", "td"})]
    if node.tag in {"p", "li", "pre", "h4", "h5", "h6"}:
        text = node.text().strip() if node.tag == "pre" else _clean(node.text())
        return [("- " if node.tag == "li" else "") + text] if text else []
    result: list[str] = []
    for child in node.children:
        if isinstance(child, _Node):
            result.extend(_blocks(child))
        elif text := _clean(child):
            result.append(text)
    return result


def _item(provider: str, heading: _Node, title: str, published: str, blocks: list[str], inferred: bool = False) -> dict[str, str]:
    anchor = heading.attrs.get("id", "")
    if not _ANCHOR.fullmatch(anchor):
        raise ValueError("API update lacks a valid section link")
    text = "\n\n".join(blocks).strip()
    if not text:
        raise ValueError("API update lacks readable section text")
    note_digest = hashlib.sha256(json.dumps([_clean(title), text], ensure_ascii=False).encode()).hexdigest()
    note = "Official API release notes; open original for linked documentation."
    if len(text) > MAX_NOTE_CHARS:
        text = text[:MAX_NOTE_CHARS].rsplit(" ", 1)[0] + "…"
        note = "API excerpt shortened; open original for the complete update."
    if inferred:
        note += " Date year resolved from the publisher's page metadata and descending month archive."
    return {"id": provider + ":" + anchor, "title": _clean(title)[:180], "published": published,
            "body": html.escape(text + "\n\n" + note), "url": RELEASE_URLS[provider].removesuffix(".md") + "#" + anchor,
            "_kind": "release-note", "_date_basis": "publisher archive year" if inferred else "publisher date",
            "_note_digest": note_digest}


def _date(match: re.Match, year: int | None = None) -> str:
    month = _MONTHS.get(match[1].title())
    if month is None or not (year := int(match[3]) if match[3] else year):
        raise ValueError("API update lacks an unambiguous publisher date/year")
    return datetime(year, month, int(match[2])).date().isoformat()


def _gemini(root: _Node) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    heading = None
    published = ""
    blocks: list[str] = []

    def finish() -> None:
        if heading is not None:
            title = blocks[0].removeprefix("- ") if blocks else ""
            result.append(_item("gemini-api", heading, title, published, blocks))

    for node in root.children:
        if not isinstance(node, _Node):
            continue
        if node.tag == "h2":
            finish()
            heading, blocks = None, []
            if not (match := _DAY.fullmatch(_clean(node.text()))) or not match[3]:
                raise ValueError("API changelog date heading lacks a recognizable publisher date")
            published, heading = _date(match), node
        elif heading is not None:
            blocks.extend(_blocks(node))
    finish()
    if len(result) != sum(node.tag == "h2" for node in root.nodes()):
        raise ValueError("API changelog contains date headings outside the recognized section structure")
    return result


def _gemini_markdown(text: str) -> list[dict[str, str]]:
    """Use the official dated export, preserving its supplied section IDs."""
    # Written as {% id="12-18-2026" %} until December 2026, then {#12-18-2026}.
    heading = re.compile(r'## (.+?)\s+\{(?:% id="(?=[^"]+" %\})|#(?=[^"}]+\}))([A-Za-z0-9_-]{1,80})(?:" %)?\}')
    items = []
    dates = set()
    page_seen = False
    day = anchor = ''
    blocks = []
    fence = ''

    def finish():
        if not day:
            return
        text = '\n'.join(blocks).strip()
        first = re.sub(r'^[*+-]\s+', '', text.partition('\n\n')[0].strip())
        title = re.sub(r'!?\[([^\]\n]+)\]\([^\n)]*\)', r'\1', first)
        title = _clean(title.replace('**', '').replace('`', ''))
        if not title:
            raise ValueError('Gemini export has an empty dated section')
        items.append(_item('gemini-api', _Node('h2', {'id': anchor}), title, day, [text]))

    for line in text.splitlines():
        if fence:
            blocks.append(line)
            if re.fullmatch(r'\s*' + re.escape(fence[0]) + '{' + str(len(fence)) + r',}\s*', line):
                fence = ''
        elif day and (marker := re.match(r'\s*(`{3,}|~{3,})', line)):
            fence = marker[1]
            blocks.append(line)
        elif line.startswith('# '):
            if page_seen or line != '# Release notes':
                raise ValueError('Gemini export lacks a recognizable release notes heading')
            page_seen = True
        elif line.startswith('## '):
            section = heading.fullmatch(line)
            date = _DAY.fullmatch(section[1]) if section else None
            if not page_seen or not date or not date[3]:
                raise ValueError('Gemini export lacks a dated permalink')
            finish()
            day, anchor = _date(date), section[2]
            if day in dates:
                raise ValueError('Gemini export repeats a date section')
            dates.add(day)
            blocks = []
        elif day:
            blocks.append(line)
    if fence or not page_seen:
        raise ValueError('Gemini export is incomplete')
    finish()
    return items


def _page_updated(schemas: list[str]) -> datetime | None:
    for schema in schemas:
        try:
            pending = [json.loads(schema)]
            while pending:
                node = pending.pop()
                if isinstance(node, list):
                    pending.extend(node)
                elif isinstance(node, dict):
                    if node.get("@type") == "Article" and str(node.get("headline", "")).casefold() == "release notes":
                        timestamp = datetime.fromisoformat(str(node.get("dateModified", "")).replace("Z", "+00:00"))
                        return timestamp.replace(tzinfo=timezone.utc) if timestamp.tzinfo is None else timestamp.astimezone(timezone.utc)
                    pending.extend(value for value in node.values() if isinstance(value, (dict, list)))
        except (ValueError, RecursionError):
            continue
    return None


def _grok(root: _Node, updated: datetime | None) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    month = 0
    year = None
    inferred = False
    seen: set[int] = set()

    def card(node: _Node, date_node: _Node, match: re.Match) -> None:
        published = _date(match, year)
        if _MONTHS.get(match[1].title()) != month:
            raise ValueError("API update date does not match its month section")
        heading = None
        blocks: list[str] = []

        def finish() -> None:
            if heading is not None:
                result.append(_item("grok-api", heading, heading.text(), published, blocks, inferred and not match[3]))
                seen.add(id(heading))

        def content(part: _Node) -> None:
            nonlocal heading, blocks
            if part.tag == "h3":
                finish()
                heading, blocks = part, []
            elif any(child.tag == "h3" for child in part.nodes()):
                for child in part.children:
                    if isinstance(child, _Node):
                        content(child)
            elif heading is not None:
                blocks.extend(_blocks(part))

        for child in node.children:
            if isinstance(child, _Node) and child is not date_node:
                content(child)
        finish()

    def visit(node: _Node) -> None:
        nonlocal month, year, inferred
        if node.tag == "h2":
            match = _MONTH.fullmatch(_clean(node.text()))
            next_month = _MONTHS.get(match[1].title(), 0) if match else 0
            if next_month:
                if match[2]:
                    year, inferred = int(match[2]), False
                elif year is None:
                    year = updated.year - int(next_month > updated.month) if updated else None
                    inferred = True
                else:
                    year -= int(next_month > month)
                    inferred = True
            else:
                year = None
            month = next_month
            return
        if any(part.tag == "h3" for part in node.nodes()):
            for child in node.children:
                if isinstance(child, _Node) and child.tag in {"div", "time"} and (match := _DAY.fullmatch(_clean(child.text()))):
                    card(node, child, match)
                    return
        for child in node.children:
            if isinstance(child, _Node):
                visit(child)

    visit(root)
    if seen != {id(node) for node in root.nodes() if node.tag == "h3"}:
        raise ValueError("API changelog contains updates without a recognizable date/card")
    return result


class _UpdateHeader(HTMLParser):
    """Read only a standalone MDX Update opening tag, never execute MDX."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.attrs: dict[str, str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if (tag != "update" or self.attrs is not None or len(attrs) != len({key for key, _ in attrs})
                or any(key not in {"label", "description", "id"} or value is None for key, value in attrs)):
            raise ValueError("Z.ai update has an invalid opening tag")
        self.attrs = dict(attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raise ValueError("Z.ai update is missing its complete section")

    def handle_endtag(self, tag: str) -> None:
        raise ValueError("Z.ai update has an invalid opening tag")

    def handle_data(self, data: str) -> None:
        if data.strip():
            raise ValueError("Z.ai update has an invalid opening tag")

    def handle_comment(self, data: str) -> None:
        raise ValueError("Z.ai update has an invalid opening tag")


def _zai_markdown(text: str) -> list[dict[str, str]]:
    """Validate the complete Models collection in the advertised text export.

    Dates/titles come from top-level Update wrappers or, since October 2026,
    from a bold date line followed by a title line. Look-alike text inside
    fenced examples is literal; headings, footer, and documentation
    instructions outside a card must never become another card's body.
    """
    if len(text) > 1024 * 1024:
        raise ValueError("Z.ai changelog exceeds supported text size")
    result: list[dict[str, str]] = []
    page_seen = models_seen = in_models = False
    active: tuple[str, str, str] | None = None
    blocks: list[str] = []
    fence = ""
    day = ""  # Open "**2026-08-26**" entry; its first text line is the title.

    def plain(value: str) -> str:
        return "".join(char for char in value if char in "\n\t"
                       or ord(char) >= 32 and not 127 <= ord(char) <= 159)

    def finish_day() -> None:
        nonlocal active, day
        if not day:
            return
        if active is None:
            raise ValueError("Z.ai update lacks a readable title")
        anchor, title, date = active
        if any(item["id"] == "zai-api:" + anchor for item in result):
            anchor += "-" + re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80]
        result.append(_item("zai-api", _Node("h2", {"id": anchor}), title, date, blocks))
        if len(result) > 200:
            raise ValueError("Z.ai changelog exceeds supported update count")
        active, day = None, ""

    for line in text.splitlines():
        if fence:
            if active is not None:
                blocks.append(plain(line))
            if re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*", line):
                fence = ""
            continue
        if match := re.fullmatch(r" {0,3}(`{3,}|~{3,})([^\r\n]*)", line):
            fence = match[1]
            if active is not None:
                blocks.append(plain(line))
            continue
        if in_models and (match := re.fullmatch(r"\*\*(\d{4}-\d{2}-\d{2})\*\*\s*", line)) and (day or active is None):
            finish_day()
            day, blocks = match[1], []
            datetime.fromisoformat(day)
        elif day and re.match(r"#{1,2} ", line):
            finish_day()
            in_models = False
        elif day and active is None:
            if title := _clean(plain(line)):
                if len(title) > 2000 or re.match(r"[*+-] |#|<", title):
                    raise ValueError("Z.ai update lacks a readable title")
                active = (day, title, day)
        elif re.match(r"^<Update(?:\s|>)", line):
            if not in_models or active is not None or len(line) > 4096 or not line.endswith(">"):
                raise ValueError("Z.ai changelog has an incomplete or misplaced update")
            header = _UpdateHeader()
            header.feed(line)
            header.close()
            attrs = header.attrs or {}
            date, title = attrs.get("label", ""), _clean(plain(attrs.get("description", "")))
            anchor = attrs.get("id", date)
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or not 1 <= len(title) <= 2000:
                raise ValueError("Z.ai update lacks a valid publisher date or title")
            datetime.fromisoformat(date)  # Reject impossible dates without inventing a timestamp.
            if not _ANCHOR.fullmatch(anchor):
                raise ValueError("Z.ai update lacks a valid section link")
            active, blocks = (anchor, title, date), []
        elif line == "</Update>":
            if active is None:
                raise ValueError("Z.ai changelog has an unmatched section close")
            anchor, title, date = active
            result.append(_item("zai-api", _Node("h2", {"id": anchor}), title, date, blocks))
            if len(result) > 200:
                raise ValueError("Z.ai changelog exceeds supported update count")
            active = None
        elif active is not None:
            blocks.append(plain(line))
        elif line == "# New Released":
            if page_seen:
                raise ValueError("Z.ai changelog has ambiguous page headings")
            page_seen = True
        elif line == "## Models":
            if not page_seen or models_seen:
                raise ValueError("Z.ai changelog has an ambiguous Models collection")
            models_seen = in_models = True
        elif line.startswith("# ") or line.startswith("## "):
            in_models = False
    if not fence:
        finish_day()
    if active is not None or fence or not models_seen:
        raise ValueError("Z.ai changelog lacks a complete recognizable Models collection")
    return result


def _openai_changelog(text: str) -> list[str]:
    """Return the changelog's lines with "# Changelog" as the top heading.

    Since December 2026 the export is an "# Updates" page: undated tips, then
    the same changelog one heading level deeper. Its links to the publisher's
    own docs also gained a ".md" suffix. Drop that, so links open the readable
    page and notes cached before the change keep their content-based identity.
    """
    lines = re.sub(r"(\]\(https://developers\.openai\.com/[^\s()?#]*?)\.md(?=[?#)])", r"\1", text).splitlines()
    if next((line for line in lines if line.startswith("# ")), "").rstrip() != "# Updates":
        return lines
    result: list[str] = []
    fence = ""
    for line in lines:
        marker = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if fence:
            if marker and marker[1].startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
        elif marker:
            fence = marker[1]
        elif re.match(r"## ", line):
            if result:
                break  # A later section of the page is not part of the changelog.
            if line.rstrip() == "## Changelog":
                result.append("# Changelog")
            continue
        elif result and re.match(r"#{3,} ", line):
            line = line[1:]
        if result:
            result.append(line)
    return result


def _openai_markdown(text: str) -> list[dict[str, str]]:
    """Complete publisher export, with content-version IDs rather than fake anchors.

    The export supplies month/year and repeated day headings, not entry IDs.
    Same-day updates stay separate; note edits are new revisions.
    No ordinal IDs, fetch dates, model-name filters or guessed section links.
    """
    if len(text) > 1024 * 1024:
        raise ValueError("OpenAI changelog exceeds supported text size")
    result: list[dict[str, str]] = []
    page_seen = False
    month = year = None
    day = ""
    lines: list[str] = []
    fence = ""
    month_entries = 0
    source_lines = _openai_changelog(text)

    def finish() -> None:
        if not day:
            return
        content = "\n".join(lines).strip()
        paragraphs = content.split("\n\n", 1)
        # A dated card starts with its publisher's change-type/model/API badges.
        if (len(paragraphs) != 2 or not re.fullmatch(
                r"(?:Feature|Update|Fix|Announcement)(?: · (?:Models?|APIs?): [^\n]{1,2000})*", paragraphs[0])
                or not paragraphs[1].strip()):
            raise ValueError("OpenAI update lacks complete metadata and readable text")
        metadata, body = paragraphs[0], paragraphs[1].strip()
        identity = hashlib.sha256(json.dumps([day, metadata, body], ensure_ascii=False).encode()).hexdigest()
        first = body.split("\n\n", 1)[0]
        title = re.sub(r"!?\[([^\]\n]+)\]\([^\n)]*\)", r"\1", first)
        title = _clean(title.replace("`", "").replace("**", ""))
        if not title:
            raise ValueError("OpenAI update lacks a readable headline")
        note = "Official API changelog. Open original for the complete changelog and linked documentation."
        if len(body) > MAX_NOTE_CHARS:
            body = body[:MAX_NOTE_CHARS].rsplit(" ", 1)[0] + "…"
            note = "API excerpt shortened; open original for the complete update."
        note += " Publisher entry IDs are unavailable; edited notes appear as new revisions."
        result.append({"id": "openai-api:" + identity, "title": title[:180], "published": day,
                       "body": html.escape(metadata + "\n\n" + body + "\n\n" + note),
                       "url": RELEASE_URLS["openai-api"].removesuffix(".md"),
                       "_kind": "release-note", "_date_basis": "publisher date"})
        if len(result) > MAX_OPENAI_NOTES:
            raise ValueError("OpenAI changelog exceeds supported update count")

    for raw in source_lines:
        line = "".join(char for char in raw if char == "\t" or ord(char) >= 32 and not 127 <= ord(char) <= 159).rstrip()
        if fence:
            lines.append(line)
            if re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*", line):
                fence = ""
            continue
        if match := re.fullmatch(r" {0,3}(`{3,}|~{3,})([^\r\n]*)", line):
            if not day:
                raise ValueError("OpenAI changelog has an example outside a dated update")
            fence = match[1]
            lines.append(line)
        elif line.startswith("# "):
            if line != "# Changelog" or page_seen or result or month is not None:
                raise ValueError("OpenAI changelog has an ambiguous page heading")
            page_seen = True
        elif line.startswith("## "):
            finish()
            if month is not None and not month_entries:
                raise ValueError("OpenAI changelog has an empty month section")
            match = re.fullmatch(r"## ([A-Za-z]+),? (\d{4})", line)
            if not page_seen or match is None or match[1] not in _MONTHS:
                raise ValueError("OpenAI changelog lacks an explicit publisher month/year")
            month, year = _MONTHS[match[1]], int(match[2])
            datetime(year, month, 1)
            day, lines, month_entries = "", [], 0
        elif line.startswith("### "):
            finish()
            match = _DAY.fullmatch(line.removeprefix("### "))
            if match is None or year is None or _MONTHS.get(match[1].title()) != month or match[3]:
                raise ValueError("OpenAI update date does not match its explicit month/year section")
            day = datetime(year, month, int(match[2])).date().isoformat()
            lines, month_entries = [], month_entries + 1
        elif day:
            lines.append(line)
    if fence:
        raise ValueError("OpenAI changelog has an incomplete fenced example")
    finish()
    if not page_seen or month is None or not month_entries:
        raise ValueError("OpenAI changelog lacks a complete recognizable dated collection")
    return result


def _plain_note(value: str) -> str:
    return "".join(char for char in value if char in "\n\t" or ord(char) >= 32 and not 127 <= ord(char) <= 159)


def _versioned_note(provider: str, title: str, date: str, text: str, anchor: str = "") -> dict[str, str]:
    """Edits become unread revisions; hash complete text before shortening it."""
    title, text = _clean(_plain_note(title)), _plain_note(text).strip()
    if not title or not text:
        raise ValueError("API update lacks a readable title or complete text")
    identity = hashlib.sha256(json.dumps([date, anchor, title, text], ensure_ascii=False).encode()).hexdigest()
    note = "Official API changelog; edited notes appear as new revisions. Open original for linked documentation."
    if len(text) > MAX_NOTE_CHARS:
        text = text[:MAX_NOTE_CHARS].rsplit(" ", 1)[0] + "…"
        note = "API excerpt shortened; open original for the complete update. " + note
    return {"id": provider + ":" + identity, "title": title[:180], "published": date,
            "body": html.escape(text + "\n\n" + note),
            "url": RELEASE_URLS[provider].removesuffix(".md") + ("#" + anchor if anchor else ""),
            "_kind": "release-note", "_date_basis": "publisher date"}


def _mistral_markdown(text: str) -> list[dict[str, str]]:
    """One complete publisher date section, including all nested model/API bullets."""
    if len(text) > 1024 * 1024:
        raise ValueError("Mistral changelog exceeds supported text size")
    result, dates, lines = [], set(), []
    page_seen, day, fence = False, "", ""

    def finish() -> None:
        if not day:
            return
        body = "\n".join(lines).strip()
        if not body.startswith("- ") or not body.removeprefix("- ").strip():
            raise ValueError("Mistral update lacks a complete bullet section")
        title = re.sub(r"!?\[([^\]\n]+)\]\([^\n)]*\)", r"\1", body.splitlines()[0][2:])
        title = title.replace("`", "").replace("**", "")
        result.append(_versioned_note("mistral-api", title, day, body))
        if len(result) > MAX_DATED_NOTES:
            raise ValueError("Mistral changelog exceeds supported update count")

    for raw in text.splitlines():
        line = _plain_note(raw).rstrip()
        if fence:
            lines.append(line)
            if re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*", line):
                fence = ""
        elif match := re.fullmatch(r" {0,3}(`{3,}|~{3,})([^\r\n]*)", line):
            if not day:
                raise ValueError("Mistral changelog has a misplaced fenced example")
            fence = match[1]
            lines.append(line)
        elif line.startswith("# "):
            if line != "# Changelog" or page_seen or day:
                raise ValueError("Mistral changelog has an ambiguous page heading")
            page_seen = True
        elif line.startswith("## "):
            finish()
            day = line[3:]
            if not page_seen or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or day in dates:
                raise ValueError("Mistral changelog lacks unique explicit publisher dates")
            datetime.fromisoformat(day)
            dates.add(day)
            lines = []
        elif day:
            lines.append(line)
        elif line.strip():
            raise ValueError("Mistral changelog has text outside its dated collection")
    if fence:
        raise ValueError("Mistral changelog has an incomplete fenced example")
    finish()
    if not page_seen or not day:
        raise ValueError("Mistral changelog lacks a complete dated collection")
    return result


def _mistral_cards(root: _Node) -> list[dict[str, str]]:
    """Dated headline cards; full notes moved to one linked page each."""
    path = "/resources/release-notes/"
    result, links = [], set()

    def visit(node: _Node) -> None:
        children = [child for child in node.children if isinstance(child, _Node)]
        link = next((child.attrs["href"] for child in children
                     if child.tag == "a" and child.attrs.get("href", "").startswith(path)), "")
        if not link:
            for child in children:
                visit(child)
            return
        slug = link.removeprefix(path)
        paragraphs = [_clean(part.text()) for part in node.nodes() if part.tag == "p"]
        dates = [match for text in paragraphs if (match := _DAY.fullmatch(text)) and match[3]]
        titles = [text for text in paragraphs if text and not _DAY.fullmatch(text) and text != "Learn more"]
        if not _ANCHOR.fullmatch(slug.replace(".", "-")) or len(dates) != 1 or len(titles) != 1:
            raise ValueError("Mistral release note card lacks one link, date and title")
        links.add(link)
        published = _date(dates[0])
        if published <= _MISTRAL_CHANGELOG_END:
            return
        tags = [_clean(part.text()) for part in node.nodes() if part.tag == "span"]
        text = "\n\n".join(filter(None, (" · ".join(filter(None, tags)),
            "The official index provides this headline but no note text. Open original to read it.")))
        result.append({"id": "mistral-api:" + slug, "title": titles[0][:180], "published": published,
                       "body": html.escape(text), "url": "https://docs.mistral.ai" + link,
                       "_kind": "release-note", "_date_basis": "publisher date"})

    visit(root)
    if links != {node.attrs["href"] for node in root.nodes()
                 if node.tag == "a" and node.attrs.get("href", "").startswith(path)}:
        raise ValueError("Mistral release notes have links outside the recognized cards")
    return result


def _deepseek(root: _Node) -> list[dict[str, str]]:
    """Read heading-local dates/cards from the complete Docusaurus article only."""
    result, anchors = [], set()
    page_seen, day, heading, blocks = False, "", None, []
    dated_cards = 0

    def finish() -> None:
        if heading is not None:
            result.append(_versioned_note("deepseek-api", heading.text(), day,
                                          "\n\n".join(blocks), heading.attrs["id"]))
            if len(result) > MAX_DATED_NOTES:
                raise ValueError("DeepSeek changelog exceeds supported update count")

    def ordered(node):
        if node.tag in {"h1", "h2", "h3", "p", "li", "pre", "tr", "h4", "h5", "h6"}:
            yield node
        else:
            for child in node.children:
                if isinstance(child, _Node):
                    yield from ordered(child)
                elif _clean(child):
                    yield _Node("span", {}, [child])

    recognized = set()
    for node in ordered(root):
        if node.tag == "h1":
            if page_seen or day or _clean(node.text()) != "Change Log":
                raise ValueError("DeepSeek changelog has an ambiguous page heading")
            page_seen = True
        elif node.tag == "h2":
            finish()
            if day and not dated_cards:
                raise ValueError("DeepSeek changelog has an empty dated section")
            match = re.fullmatch(r"Date:\s*(\d{4}-\d{2}-\d{2})", _clean(node.text()))
            if not page_seen or match is None:
                raise ValueError("DeepSeek changelog lacks an explicit publisher date")
            day = match[1]
            datetime.fromisoformat(day)
            heading, blocks, dated_cards = None, [], 0
            recognized.add(id(node))
        elif node.tag == "h3":
            finish()
            anchor = node.attrs.get("id", "")
            if not day or not _ANCHOR.fullmatch(anchor) or anchor in anchors or not _clean(node.text()):
                raise ValueError("DeepSeek update lacks a unique dated section link")
            heading, blocks = node, []
            dated_cards += 1
            anchors.add(anchor)
            recognized.add(id(node))
        elif heading is not None:
            blocks.extend(_blocks(node))
    finish()
    if not page_seen or not day or not dated_cards:
        raise ValueError("DeepSeek changelog lacks a complete dated collection")
    if recognized != {id(node) for node in root.nodes() if node.tag in {"h2", "h3"}}:
        raise ValueError("DeepSeek changelog has headings outside the recognized section structure")
    return result


def _claude_feed(payload: bytes) -> list[dict[str, str]]:
    """Use the official daily RSS archive, including fixed-link content edits."""
    refuse_entity_expansion(payload)
    root = ET.fromstring(payload)
    channels = root.findall("channel")
    if root.tag != "rss" or len(channels) != 1:
        raise ValueError("Claude release notes lack a recognizable RSS channel")
    entries = channels[0].findall("item")
    if len(entries) != sum(node.tag == "item" for node in root.iter()):
        raise ValueError("Claude release notes contain entries outside the RSS channel")
    if len(entries) > MAX_DATED_NOTES:
        raise ValueError("API changelog exceeds supported update count")
    items = []
    for entry in entries:
        fields = {}
        for name in ("title", "link", "guid", "pubDate", "description"):
            nodes = entry.findall(name)
            if len(nodes) != 1 or list(nodes[0]) or not (value := (nodes[0].text or "").strip()):
                raise ValueError("Claude release note lacks an unambiguous required RSS field")
            fields[name] = value
        title = fields["title"]
        prefix = "Claude Platform release notes — "
        day_text = title.removeprefix(prefix)
        day = re.sub(r"(\d)(?:st|nd|rd|th)\b", r"\1", day_text)
        match = _DAY.fullmatch(day)
        if not title.startswith(prefix) or match is None or not match[3]:
            raise ValueError("Claude release note lacks a recognizable publisher day")
        published = _date(match)
        stamp = parsedate_to_datetime(fields["pubDate"])
        if stamp.tzinfo is None or stamp.astimezone(timezone.utc).date().isoformat() != published:
            raise ValueError("Claude release note has conflicting publisher dates")
        date_anchor = day_text.lower().replace(",", "").replace(" ", "-")
        # Duplicate date headings can acquire a numeric collision suffix.
        # The RSS link/guid supply the actual section ID, not the date alone.
        anchor = fields["link"].removeprefix(_CLAUDE_PAGE + "#")
        url = _CLAUDE_PAGE + "#" + anchor
        normalized_anchor = re.sub(r'(\d)(?:st|nd|rd|th)(?=-)', r'\1', anchor)
        normalized_date = re.sub(r'(\d)(?:st|nd|rd|th)(?=-)', r'\1', date_anchor)
        legacy_anchor = re.fullmatch(re.escape(normalized_date) + r'(?:-[1-9][0-9]*)?', normalized_anchor)
        named_anchor = (re.fullmatch(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*', anchor)
                        and not any(re.match(month.casefold() + r'-\d', anchor) for month in _MONTHS))
        if (fields["link"] != url or fields["guid"] != url or not _ANCHOR.fullmatch(anchor)
                or not (legacy_anchor or named_anchor)):
            raise ValueError("Claude release note lacks its official dated permalink")
        parser = _Page("claude-api")
        parser.feed("<article>" + fields["description"] + "</article>")
        parser.close()
        if parser.root is None or not parser.root_closed or parser.stack:
            raise ValueError("Claude release note lacks a complete readable body")
        blocks = _blocks(parser.root)
        if not legacy_anchor and blocks:
            title = blocks[0].removeprefix('- ')
        item = _item("claude-api", _Node("h3", {"id": anchor}), title, published, blocks)
        item["url"] = url
        items.append(item)
    return items


def _cohere_feed(payload: bytes) -> list[dict[str, str]]:
    """Read every native RSS record, not the paginated HTML/undated MD export."""
    refuse_entity_expansion(payload)
    root = ET.fromstring(payload)
    channels = root.findall("channel")
    if root.tag != "rss" or len(channels) != 1:
        raise ValueError("Cohere release notes lack a recognizable RSS channel")
    entries = channels[0].findall("item")
    if len(entries) != sum(node.tag == "item" for node in root.iter()):
        raise ValueError("Cohere release notes contain entries outside the RSS channel")
    if len(entries) > MAX_DATED_NOTES:
        raise ValueError("API changelog exceeds supported update count")
    content = "{http://purl.org/rss/1.0/modules/content/}encoded"
    items = {}
    for entry in entries:
        fields = {}
        for name in ("title", "link", "guid", "pubDate", content):
            nodes = entry.findall(name)
            if len(nodes) != 1 or list(nodes[0]) or not (value := (nodes[0].text or "").strip()):
                raise ValueError("Cohere release note lacks an unambiguous required RSS field")
            fields[name] = value
        url = fields["link"]
        if (not re.fullmatch(r"https://docs\.cohere\.com/v2/changelog/[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", url)
                or not re.fullmatch(re.escape(url) + r"(?:#pages/changelog/[A-Za-z0-9_.-]{1,200})?", fields["guid"])):
            raise ValueError("Cohere release note lacks its official permalink")
        title = _clean(_plain_note(fields["title"]))
        if not title or len(title) > 2000:
            raise ValueError("Cohere release note lacks a readable title")
        try:
            stamp = parsedate_to_datetime(fields["pubDate"])
            if stamp.tzinfo is None:
                raise ValueError("missing time zone")
            # The native feed uses midnight for calendar days, not a release time.
            published = stamp.astimezone(timezone.utc).date().isoformat()
        except (ValueError, OverflowError):
            raise ValueError("Cohere release note lacks a valid zoned publisher date") from None
        parser = _Page("cohere-api")
        parser.feed("<article>" + fields[content] + "</article>")
        parser.close()
        if parser.root is None or not parser.root_closed or parser.stack:
            raise ValueError("Cohere release note lacks a complete readable body")
        identity = hashlib.sha256(url.encode()).hexdigest()
        item = _item("cohere-api", _Node("h3", {"id": identity}), title, published, _blocks(parser.root))
        item["url"] = url
        if previous := items.get(url):
            # The publisher repeats an unchanged historical notice on two days.
            # Coalesce identical readable content only; never overwrite a conflict.
            if previous["_note_digest"] != item["_note_digest"]:
                raise ValueError("conflicting Cohere release notes share one permalink")
            if previous["published"] >= published:
                continue
        items[url] = item
    return list(items.values())


class _MiniMaxCardHeader(HTMLParser):
    """Validate one advertised Card opening tag, never execute MDX."""
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.attrs: dict[str, str] | None = None

    def handle_starttag(self, tag, attrs) -> None:
        if (tag != 'card' or self.attrs is not None or len(dict(attrs)) != len(attrs)
                or any(key not in {'title', 'href', 'icon', 'cta'} or value is None
                       or len(value) > 2048 or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value)
                       for key, value in attrs)):
            raise ValueError('MiniMax model note has an invalid Card opening tag')
        self.attrs = dict(attrs)

    def handle_startendtag(self, tag, attrs) -> None:
        raise ValueError('MiniMax model note lacks a complete Card')

    def handle_endtag(self, tag) -> None:
        raise ValueError('MiniMax model note has an invalid Card opening tag')

    def handle_data(self, data) -> None:
        if data.strip():
            raise ValueError('MiniMax model note has an invalid Card opening tag')

    def handle_comment(self, data) -> None:
        raise ValueError('MiniMax model note has an invalid Card opening tag')


_QUOTED_CARD = re.compile(r'> \[card\] \[(.+)\]\(([^()\s]+)\)')


def _unquote(line: str) -> str:
    """One line of a quoted Card as plain text, without Markdown emphasis or escapes."""
    text = html.unescape(line.removeprefix('>')).strip().replace('**', '')
    return re.sub(r'\\(?=[!-/:-@\[-`{-~]|$)', '', text).rstrip()


def _minimax_model_link(value: str) -> str:
    if not value or len(value) > 2048 or any(ord(char) <= 32 or 127 <= ord(char) <= 159 for char in value):
        raise ValueError('MiniMax model note lacks a valid publisher link')
    try:
        if any(part in {'.', '..'} for part in urlsplit(value).path.split('/')):
            raise ValueError
        link = urlsplit(urljoin('https://platform.minimax.io', value))
        if (link.scheme != 'https' or link.username is not None or link.password is not None
                or link.port is not None or link.query
                or link.fragment and not _ANCHOR.fullmatch(link.fragment)
                or any(part in {'.', '..'} for part in link.path.split('/'))):
            raise ValueError
        if link.hostname == 'platform.minimax.io':
            valid = re.fullmatch(r'/docs/(?:guides|api-reference)/[A-Za-z0-9][A-Za-z0-9_./-]{0,255}', link.path.rstrip('/'))
        else:
            valid = link.hostname == 'www.minimax.io' and re.fullmatch(
                r'/(?:news|blog|models)/[A-Za-z0-9][A-Za-z0-9_/-]{0,255}', link.path.rstrip('/'))
        if not valid:
            raise ValueError
    except ValueError:
        raise ValueError('MiniMax model note lacks a valid publisher link') from None
    return urlunsplit(('https', link.hostname, link.path.rstrip('/').removesuffix('.md'), '', link.fragment))


def _minimax_models_markdown(text: str) -> list[dict[str, str]]:
    """Read the complete advertised catalogue, preserving imprecise months.

    Date headings own one or more complete Cards, as tags or as Markdown
    quotes. Fenced wrapper examples are literal body text; outside
    instructions/navigation never become an excerpt.
    Publisher order is retained: month-only dates cannot be ordered as instants.
    """
    if len(text) > 1024 * 1024 or any(ord(char) < 32 and char not in '\n\r\t'
                                    or 127 <= ord(char) <= 159 for char in text):
        raise ValueError('MiniMax model catalogue exceeds supported text size or contains controls')
    result, blocks = [], []
    page_seen, section_count = False, 0
    date = None
    active = None
    fence, quoted = '', False

    def start(title, href):
        title = _clean(title)
        if not title or len(title) > 2000:
            raise ValueError('MiniMax model note lacks a readable title')
        return title, _minimax_model_link(href)

    def finish():
        nonlocal active, blocks, section_count, quoted
        title, link = active
        body = '\n'.join(blocks).strip()
        if not body:
            raise ValueError('MiniMax model note lacks a readable excerpt')
        published, period, label = date
        identity = hashlib.sha256(json.dumps(
            [published or period, title, link, body], ensure_ascii=False).encode()).hexdigest()
        note = ('Official model-release catalogue; edited notes appear as new revisions. '
                'Open original for the linked announcement or documentation. No linked pages or media are downloaded.')
        if len(body) > MAX_NOTE_CHARS:
            body = body[:MAX_NOTE_CHARS].rsplit(' ', 1)[0] + '…'
            note = 'Model excerpt shortened; open original for the complete update. ' + note
        precision = ('Publisher release day: ' + label + ' (no time supplied).' if published else
                     'Publisher release period: ' + label + ' (month only; day and time not supplied).')
        result.append({'id': 'minimax-models:' + identity, 'title': title[:180], 'published': published,
                       'url': link, 'body': html.escape(precision + '\n\n' + body + '\n\n' + note),
                       '_kind': 'release-note', '_release_scope': 'model', '_release_period': period,
                       '_date_basis': 'publisher date' if published else 'publisher month'})
        if len(result) > MAX_DATED_NOTES:
            raise ValueError('MiniMax model catalogue exceeds supported update count')
        active, blocks, section_count, quoted = None, [], section_count + 1, False

    for raw in text.splitlines():
        line = raw.strip()
        card = None if fence else _QUOTED_CARD.fullmatch(line)
        if quoted and (card or not line.startswith('>')):
            finish()
        if quoted:
            blocks.append(_unquote(line))
            continue
        if card:
            if date is None or active is not None:
                raise ValueError('MiniMax model catalogue has an incomplete or misplaced Card')
            active, blocks, quoted = start(_unquote(card[1]), card[2]), [], True
            continue
        if fence:
            if active is not None:
                blocks.append(raw)
            if re.fullmatch(re.escape(fence[0]) + '{' + str(len(fence)) + r',}\s*', line):
                fence = ''
            continue
        if match := re.fullmatch(r'(`{3,}|~{3,})([^\r\n]*)', line):
            fence = match[1]
            if active is not None:
                blocks.append(raw)
        elif line.startswith('#### '):
            if not page_seen or active is not None or date is not None and not section_count:
                raise ValueError('MiniMax model catalogue has an incomplete date section')
            match = re.fullmatch(r'#### ([A-Za-z]+)\.?(?: (\d{1,2}),)? (\d{4})', line)
            if match is None or (month := _MONTHS.get(match[1])) is None:
                raise ValueError('MiniMax model note lacks an explicit publisher month/year')
            year = int(match[3])
            published = datetime(year, month, int(match[2])).date().isoformat() if match[2] else ''
            period = f'{year:04d}-{month:02d}'
            datetime(year, month, 1)  # Validate month-only years without fabricating a day.
            date, section_count = (published, period, line[5:]), 0
        elif re.match(r'<Card(?:\s|>|/)', line, re.IGNORECASE):
            if date is None or active is not None or len(line) > 4096 or not line.endswith('>'):
                raise ValueError('MiniMax model catalogue has an incomplete or misplaced Card')
            parser = _MiniMaxCardHeader()
            parser.feed(line)
            parser.close()
            attrs = parser.attrs or {}
            active, blocks = start(attrs.get('title', ''), attrs.get('href', '')), []
        elif line.lower() == '</card>':
            if active is None or date is None:
                raise ValueError('MiniMax model catalogue has an unmatched Card close')
            finish()
        elif active is not None:
            if line.startswith('# ') or line.lower().startswith(('</card', '<card')):
                raise ValueError('MiniMax model catalogue has a malformed Card boundary')
            blocks.append(re.sub(r'<br\s*/?>', '\n', raw, flags=re.IGNORECASE))
        elif line == '# Models':
            if page_seen:
                raise ValueError('MiniMax model catalogue has an ambiguous page heading')
            page_seen = True
        elif line.startswith('#') or line.lower().startswith(('</card', '<card')):
            raise ValueError('MiniMax model catalogue has an unrecognized section')
    if quoted:
        finish()
    if not page_seen or date is None or not section_count or active is not None or fence:
        raise ValueError('MiniMax model catalogue lacks a complete recognizable collection')
    return result


def parse_notes(provider: str, payload: bytes) -> list[dict[str, str]]:
    if provider not in RELEASE_URLS:
        raise ValueError("unknown API changelog provider")
    try:
        if len(payload) > MAX_PAGE_BYTES:
            raise ValueError("API changelog exceeds 2 MiB limit")
        text = payload.decode("utf-8")
        if provider == "openai-api":
            items = _openai_markdown(text)
        elif provider == 'gemini-api' and not text.lstrip().startswith('<'):
            items = _gemini_markdown(text)
        elif provider == "zai-api":
            items = _zai_markdown(text)
        elif provider == "mistral-api" and not text.lstrip().startswith("<"):
            items = _mistral_markdown(text)
        elif provider == "claude-api":
            items = _claude_feed(payload)
        elif provider == "cohere-api":
            items = _cohere_feed(payload)
        elif provider == "minimax-models":
            items = _minimax_models_markdown(text)
        else:
            parser = _Page(provider)
            parser.feed(text)
            parser.close()
            if (parser.root is None or any(node is parser.root for _, node, _ in parser.stack)
                    or not parser.root_closed):
                raise ValueError("API changelog lacks a complete recognizable article region")
            if provider == "deepseek-api":
                items = _deepseek(parser.root)
            elif provider == "mistral-api":
                items = _mistral_cards(parser.root)
            else:
                items = _gemini(parser.root) if provider == "gemini-api" else _grok(parser.root, _page_updated(parser.schemas))
        if not items:
            raise ValueError("API changelog returned no recognizable dated updates")
        if len(items) > MAX_DATED_NOTES:
            raise ValueError("API changelog exceeds supported update count")
        if len({item["id"] for item in items}) != len(items):
            raise ValueError("API changelog has duplicate update identities" if provider == "openai-api"
                             else "API changelog has duplicate section links")
        return items if provider == 'minimax-models' else sorted(items, key=lambda item: item["published"], reverse=True)
    except (ValueError, RecursionError, ET.ParseError) as exc:
        raise ValueError(f"{exc}; keeping cached content") from None
