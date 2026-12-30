"""Source health: which sources are failing or stale, and the text that explains it."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import html
import sqlite3
import time

import cell_text
import content_filters
import date_rules
import feed_sources
import financial_articles
from item_content import _relative_age, FILTER_FIELDS, filter_values, timestamp_seconds
import queue_store
import source_groups
import story_urls

DEFAULT_REFRESH_SECONDS = 6 * 3600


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
    if width < 70:  # A phone needs the room for the message itself.
        return f"{warnings} warning{'s' if warnings != 1 else ''} · i"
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
            lines.append('Official Claude changelog: the newest posts with their summaries, across the apps, Claude Code and the API. If the page cannot be read, its feed supplies headlines only. No linked pages or media are downloaded.')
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
