#!/usr/bin/env python3
"""Opt-in, read-only live check of the four free expert X RSS defaults.

Uses the production refresh policy, including bounded RSS-to-Atom recovery.
No private configuration,
accounts, original cache, article pages or media are accessed. Only an in-memory
cache is populated. JSON reports metadata, not full posts or an archive.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from urllib.parse import unquote_plus, urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
import feed_fallback
import source_transport


SOURCE_IDS = ("boris-x", "thariq-x", "pete-x", "mollick-x")


def probe_source(source, count=None):
    """An ephemeral public-feed override, never a private configuration write."""
    result=dict(source)
    if count is None:
        return result
    if type(count) is not int or not 1 <= count <= 100:
        raise ValueError('count must be an integer between 1 and 100')
    url=result.get('url','')
    if not feed_fallback.atom_url(url):
        raise ValueError('count override requires a known public expert RSS URL')
    parsed=urlsplit(url)
    # Preserve unrelated query bytes, including percent-encoding and blanks.
    query=[part for part in parsed.query.split('&') if part and unquote_plus(part.split('=',1)[0])!='count']
    query.append(f'count={count}')
    result['url']=urlunsplit((parsed.scheme,parsed.netloc,parsed.path,'&'.join(query),''))
    return result


def check(source):
    started = time.monotonic()
    meter={'fetch_attempts':0,'successful_decoded_bytes':0}
    try:
        with contextlib.closing(source_transport.SourceTransport()) as transport, transport.activate():
            original=transport.fetch
            def fetch(url,**options):
                meter['fetch_attempts']+=1
                payload=original(url,**options)
                meter['successful_decoded_bytes']+=len(payload)
                return payload
            transport.fetch=fetch
            try:
                update = dashboard.refresh_source(source)
            finally:
                del transport.fetch  # Do not retain a meter/bound-method cycle.
        items = update.items
        if items is None:
            raise AssertionError("a cold feed check returned no snapshot")
        dates = [dashboard.timestamp_seconds(item.get("published", "")) for item in items]
        dated = [value for value in dates if value is not None]
        report = {
            "source_id": source["id"],
            "status": "ok",
            "max_feed_fetches": 2,
            "items": len(items),
            "nonempty_bodies": sum(bool(dashboard.html_to_text(item["body"]).strip()) for item in items),
            "posts_with_images": sum(bool(dashboard.item_images(item)) for item in items),
            "newest_publication": datetime.fromtimestamp(max(dated), timezone.utc).isoformat() if dated else None,
            "oldest_publication": datetime.fromtimestamp(min(dated), timezone.utc).isoformat() if dated else None,
            "dated_items":len(dated),
            "publication_span_days":round((max(dated)-min(dated))/86400,3) if dated else None,
            "seconds": round(time.monotonic() - started, 3),
            **meter,
        }
        return source, update, report
    except Exception as error:
        return source, None, {
            "source_id": source["id"], "status": "failed", "max_feed_fetches": 2,
            "error_type": type(error).__name__, "http_status": getattr(error, "code", None),
            "seconds": round(time.monotonic() - started, 3),
            **meter,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="check four public feeds, at most two feed fetches each")
    parser.add_argument("--source", choices=SOURCE_IDS, action="append", help="check only this public expert source; repeat for a subset")
    parser.add_argument('--count',type=int,help='temporarily request 1..100 items; never edits sources or private settings')
    parser.add_argument("--output", type=Path, help="save the metadata report inside a temporary directory")
    args = parser.parse_args()
    if not args.live:
        parser.error("--live is required; this check makes public network requests")
    if args.count is not None and not 1<=args.count<=100:
        parser.error('--count must be between 1 and 100')
    if args.output:
        import tempfile
        if not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
            parser.error("--output must be inside the system temporary directory")
    catalog = dashboard.load_sources(Path(dashboard.__file__).with_name("dashboard.toml"))
    selected = tuple(dict.fromkeys(args.source or SOURCE_IDS))
    sources = [probe_source(next(source for source in catalog if source["id"] == identity),args.count) for identity in selected]
    rows = []
    with contextlib.closing(dashboard.open_cache(Path(":memory:"))) as connection, ThreadPoolExecutor(max_workers=2) as pool:
        for source, update, report in pool.map(check, sources):
            if update is not None:
                items = update.items
                dashboard.commit_source_refresh(connection, source, update)
                cached = dashboard.cached_items(connection, source["id"])
                fields = ("title", "url", "body", "published", "source", "images")
                assert [tuple(item.get(field, "") for field in fields) for item in cached] == [
                    tuple(item.get(field, "") for field in fields) for item in items
                ], "cache round trip changed a post's content, identity or publisher order"
                report["cache_round_trip"] = "passed"
            rows.append(report)
    dashboard.clear_content_caches()
    result = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "status": "ok" if all(row["status"] == "ok" for row in rows) else "partial",
        "feeds": rows,
        "count_override":args.count,
        "http_deadline_seconds": source_transport.HTTP_SECONDS,
        "scope": "Finite live public refresh/parser/in-memory-cache check. Max two feed fetches per source, "
                 f"excluding HTTP redirects; each uses an owned {source_transport.HTTP_SECONDS:g}s HTTP deadline. "
                 "No auth or paid access. "
                 "Successful decoded byte totals exclude headers, redirects, error bodies and wire compression. "
                 "Publication spans are observed feed windows, not proof that every intervening post was supplied. "
                 "Does not prove completeness, continued provider availability, native rendering or input latency.",
    }
    output = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.write_text(output)
    print(output, end="")
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
