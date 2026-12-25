"""Public investor-page announcement metadata, without reports or browser code.

These are the GET routes used by the publishers' Q4 widgets, not RSS feeds or
a documented API contract. Changed/empty schemas fail visibly and retain cache.
"""

from __future__ import annotations

from datetime import datetime, timezone
import html
import json
import re
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

MAX_ANNOUNCEMENTS = 50
MAX_ANNOUNCEMENT_BYTES = 2 * 1024 * 1024
INVESTOR_ORIGINS = {
    "alphabet-investor": "https://abc.xyz",
    "amazon-investor": "https://ir.aboutamazon.com",
    "oracle-investor": "https://investor.oracle.com",
}
# These investor-news categories are advertised by each publisher's page widget.
# Amazon's investor endpoint is separate from its noisy general press archive.
_CATEGORIES = {provider: "1cb807d2-208f-4bc3-9133-6a9ad45ac3b0"
               for provider in ("alphabet-investor", "oracle-investor")}
_DETAIL_PREFIXES = {
    "alphabet-investor": "/investor/news/news-details/",
    "amazon-investor": "/news-release/news-release-details/",
    "oracle-investor": "/investor-news/news-details/",
}
INVESTOR_URLS = {
    provider: origin + "/feed/PressRelease.svc/GetPressReleaseList?" + urlencode({
        "LanguageId": 1, "bodyType": 0, "pressReleaseDateFilter": 1,
        **({"categoryId": _CATEGORIES[provider]} if provider in _CATEGORIES else {}),
        "pageSize": MAX_ANNOUNCEMENTS, "pageNumber": 0, "tagList": "",
        "includeTags": "true", "year": -1, "excludeSelection": 1,
    }) for provider, origin in INVESTOR_ORIGINS.items()
}


def announcement_url(provider: str, value: str) -> str:
    """Only publisher news, listed PDF letters, and Amazon's listed proxy host."""
    origin = INVESTOR_ORIGINS.get(provider)
    if not origin or any(ord(char) <= 32 or 127 <= ord(char) <= 159 for char in value):
        return ""
    try:
        if any(part in {".", ".."} for part in urlsplit(value).path.split("/")):
            return ""
        parsed = urlsplit(urljoin(origin, value))
        if (parsed.scheme != "https" or parsed.username is not None
                or parsed.password is not None or parsed.port is not None):
            return ""
    except ValueError:
        return ""
    if any(part in {".", ".."} for part in parsed.path.split("/")):
        return ""
    path = parsed.path
    if parsed.hostname == urlsplit(origin).hostname:
        prefix = _DETAIL_PREFIXES[provider]
        valid = bool(re.fullmatch(re.escape(prefix) + r"\d{4}/[A-Za-z0-9_.-]+/default\.aspx", path))
        if provider == "amazon-investor":
            valid |= bool(re.fullmatch(r"/files/(?:doc_financials|doc_downloads)/[A-Za-z0-9_./-]+\.pdf", path))
    else:
        valid = (provider == "amazon-investor" and parsed.hostname == "www.ezodproxy.com"
                 and bool(re.fullmatch(r"/amazon/\d{4}/proxy", path)))
    return urlunsplit(("https", parsed.hostname, path, "", "")) if valid else ""


def publication_date(value: str) -> str:
    """Keep only day precision when the publisher's local time has no zone."""
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            timestamp = datetime.strptime(value, "%m/%d/%Y %H:%M:%S")
        except ValueError:
            return ""
    if timestamp.tzinfo is None:
        return timestamp.date().isoformat()
    try:
        return timestamp.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        return ""


def _plain(value: str) -> str:
    value = html.unescape(value)
    # Headlines are terminal text, never control sequences or HTML/media.
    return " ".join("".join(char for char in value if char.isspace()
                            or (ord(char) >= 32 and not 127 <= ord(char) <= 159)).split())


def parse_announcements(provider: str, payload: bytes) -> list[dict[str, str]]:
    if provider not in INVESTOR_URLS:
        raise ValueError("unknown investor announcement provider")
    if len(payload) > MAX_ANNOUNCEMENT_BYTES:
        raise ValueError("investor announcement index exceeds 2 MiB limit; keeping cached content")
    try:
        response = json.loads(payload)
    except (ValueError, RecursionError):
        raise ValueError("investor announcement index is not valid JSON; keeping cached content") from None
    records = response.get("GetPressReleaseListResult") if isinstance(response, dict) else None
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_ANNOUNCEMENTS:
        raise ValueError("investor announcement index has an empty or changed schema; keeping cached content")
    items: dict[int, dict[str, str]] = {}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("invalid investor announcement record; keeping cached content")
        identity, title = record.get("PressReleaseId"), record.get("Headline")
        date, link = record.get("PressReleaseDate"), record.get("LinkToDetailPage")
        if (type(identity) is not int or not 0 < identity < 2 ** 63
                or not isinstance(title, str) or not 1 <= len(title) <= 2000
                or not isinstance(date, str) or len(date) > 64
                or not isinstance(link, str) or not 1 <= len(link) <= 2048
                or type(record.get("LanguageId")) is not int or record["LanguageId"] != 1):
            raise ValueError("invalid investor announcement metadata; keeping cached content")
        title, published, url = _plain(title), publication_date(date), announcement_url(provider, link)
        if not title or not published or not url:
            raise ValueError("investor announcement has an invalid title, date, or link; keeping cached content")
        item = {"title": title, "url": url, "published": published, "body": "", "_kind": "feed",
                "_announcement_id": str(identity)}
        category, tags = record.get("Category", ""), record.get("TagsList", [])
        if (not isinstance(category, str) or len(category) > 256
                or not isinstance(tags, list) or len(tags) > 50
                or any(not isinstance(tag, str) or len(tag) > 256 for tag in tags)):
            raise ValueError("invalid investor announcement categories; keeping cached content")
        categories = list(dict.fromkeys(filter(None, (_plain(value) for value in [category, *tags]))))
        if categories:
            item["categories"] = json.dumps(categories)
        if identity in items and items[identity] != item:
            raise ValueError("conflicting investor announcement identities; keeping cached content")
        items[identity] = item
    return sorted(items.values(), key=lambda item: item["published"], reverse=True)
