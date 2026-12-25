"""Free expert RSS: complete text, cached failure isolation and real input.

Generated feed bodies and disposable caches only. No accounts, native apps,
live services, article pages or image/video downloads.
"""

import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
import urllib.error

import dashboard
from test_dashboard import TerminalHarness
from test_http_cache import not_modified, requests, response


EXPERTS = {"boris-x": "bcherny", "thariq-x": "trq212", "pete-x": "steipete", "mollick-x": "emollick"}


def sources():
    # Generated transport tests explicitly resume their disposable sources.
    return [{**source, 'paused': 'False'} for source in dashboard.load_sources(Path(dashboard.__file__).with_name("dashboard.toml"))
            if source["id"] in EXPERTS]


def feed(handle, *, images=True):
    picture = '<img src="https://fixture.invalid/post-one.jpg" alt="Diagram"/>' if images else ""
    return (f'''<rss version="2.0"><channel><title>Expert @{handle}</title>
<image><url>https://fixture.invalid/profile-avatar.jpg</url></image>
<item><title>Workflow one</title><link>https://x.com/{handle}/status/100</link>
<guid isPermaLink="true">https://x.com/{handle}/status/100</guid>
<pubDate>Mon, 12 Oct 2026 12:00:00 GMT</pubDate>
<description><![CDATA[<p>FIRST_{handle}_OWN_COMPLETE_END</p><blockquote>OWN_QUOTE_ONE</blockquote>{picture}]]></description></item>
<item><title>Workflow two</title><link>https://x.com/{handle}/status/101</link>
<pubDate>Tue, 13 Oct 2026 12:00:00 GMT</pubDate>
<enclosure url="https://fixture.invalid/video.mp4" type="video/mp4"/>
<description><![CDATA[<p>SECOND_{handle}_OWN_COMPLETE_END</p>
<a href="https://fixture.invalid/guide">Guide</a>]]></description></item>
</channel></rss>''').encode()


class ExpertFeedTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_all_four_free_sources_use_existing_rss_and_workflows_group_without_credentials(self):
        configured = [source for source in dashboard.load_sources(Path(dashboard.__file__).with_name("dashboard.toml"))
                      if source['id'] in EXPERTS]
        self.assertEqual({source["id"] for source in configured}, set(EXPERTS))
        for source in configured:
            with self.subTest(source=source["id"]):
                self.assertEqual((source["type"], source["group"], source["refresh_minutes"]),
                                 ("rss", "Workflows & ideas", "30"))
                self.assertEqual(source["url"], f'https://fxtwitter.com/{EXPERTS[source["id"]]}/feed.xml?count=20')
                self.assertTrue(dashboard.history_retains_unread(source))
                self.assertTrue(dashboard.source_groups.paused(source))
                for field in ("account", "token", "cookie", "api_key", "_sec_contact"):
                    self.assertNotIn(field, source)
        catalog = dashboard.load_sources(Path(dashboard.__file__).with_name("dashboard.toml"))
        self.assertIn("mollick", {source["id"] for source in catalog})
        self.assertNotIn("steipete", {source["id"] for source in catalog})

    def test_posts_keep_individual_complete_text_dates_links_and_images_with_one_request(self):
        for source in sources():
            handle = EXPERTS[source["id"]]
            fetch = mock.Mock(return_value=feed(handle))
            with self.subTest(source=source["id"]), \
                    mock.patch.object(dashboard, "materialize_image", side_effect=AssertionError("image download")), \
                    mock.patch.object(dashboard, "materialize_video_thumbnail", side_effect=AssertionError("video download")):
                items = dashboard.source_items(source, fetch)
                fetch.assert_called_once_with(source["url"])
                self.assertEqual([item["title"] for item in items], ["Workflow one", "Workflow two"])
                self.assertEqual(items[0]["published"], "Mon, 12 Oct 2026 12:00:00 GMT")
                self.assertEqual(items[1]["url"], f"https://x.com/{handle}/status/101")
                self.assertEqual(dashboard.item_images(items[0]), ["https://fixture.invalid/post-one.jpg"])
                self.assertEqual(dashboard.item_images(items[1]), [])
                self.assertTrue(all(item["source"] == source["title"] for item in items))
                first, second = [dashboard.html_to_text(item["body"]) for item in items]
                self.assertIn(f"FIRST_{handle}_OWN_COMPLETE_END", first)
                self.assertIn(f"SECOND_{handle}_OWN_COMPLETE_END", second)
                self.assertNotIn("FIRST_", second)
                self.assertNotIn("SECOND_", first)
                # No avatar gallery, article scraping or automatic video extraction.
                self.assertFalse(items[1].get("video"))

    def test_cache_round_trip_and_cross_source_duplicates_keep_each_sources_own_body_and_flags(self):
        with contextlib.closing(dashboard.open_cache(Path(":memory:"))) as connection:
            cached = []
            for source in sources():
                handle = EXPERTS[source["id"]]
                items = dashboard.source_items(source, lambda _: feed(handle, images=False))
                dashboard.cache_items(connection, source["id"], items)
                first, second = dashboard.cached_items(connection, source["id"])
                self.assertEqual((first["body"], second["body"]), (items[0]["body"], items[1]["body"]))
                dashboard.set_item_flag(connection, source["id"], first, "saved", True)
                dashboard.set_item_flag(connection, source["id"], second, "read", True)
                dashboard.cache_items(connection, source["id"], items)
                again = dashboard.cached_items(connection, source["id"])
                self.assertEqual((again[0]["_saved"], again[1]["_read"]), ("1", "1"))
                cached.extend(again)
            original = cached[0]
            repost = {**original, "source": "Techmeme", "body": "OWN_AGGREGATOR_CONTEXT", "_saved": "0", "_read": "1"}
            grouped = dashboard.deduplicate_items([original, repost, *cached[1:]])
            self.assertEqual(len(grouped), len(cached))
            self.assertEqual((grouped[0]["_dedupe_count"], grouped[0]["_saved"], grouped[0]["_read"]), ("2", "1", "0"))
            self.assertEqual([item["body"] for item in grouped[0]["_group_items"]],
                             [original["body"], "OWN_AGGREGATOR_CONTEXT"])

    def test_failed_bridge_preserves_cached_posts_and_flags_while_neighbor_refreshes(self):
        candidate = sources()[0]
        neighbor = {"id": "lab", "title": "Lab", "type": "rss", "url": "https://fixture.invalid/lab"}
        failures = (404, 429, "timeout", "html", "malformed")
        for failure in failures:
            with self.subTest(failure=failure), contextlib.closing(dashboard.open_cache(Path(":memory:"))) as connection:
                old = dashboard.source_items(candidate, lambda _: feed(EXPERTS[candidate["id"]], images=False))
                dashboard.cache_items(connection, candidate["id"], old)
                cached = dashboard.cached_items(connection, candidate["id"])
                for flag, item in (("saved", cached[0]), ("read", cached[0]), ("hidden", cached[1])):
                    dashboard.set_item_flag(connection, candidate["id"], item, flag, True)
                before = connection.execute("SELECT * FROM items WHERE source_id=? ORDER BY item_id", (candidate["id"],)).fetchall()
                content_at = connection.execute("SELECT content_at FROM source_state WHERE source_id=?", (candidate["id"],)).fetchone()

                def open_response(request, **options):
                    if request.full_url == neighbor["url"]:
                        return response(feed("lab", images=False), url=neighbor["url"])
                    if failure == "timeout":
                        raise TimeoutError("controlled RSS timeout")
                    if type(failure) is int:
                        raise urllib.error.HTTPError(request.full_url, failure, "controlled provider failure", {}, None)
                    payload = b"<html><body>Provider unavailable</body></html>" if failure == "html" else b"<rss><channel>"
                    return response(payload, url=candidate["url"])

                with requests() as opener:
                    opener.open.side_effect = open_response
                    report = dashboard.refresh_once(connection, [dict(candidate), neighbor], timeout_seconds=2)
                self.assertEqual((report["failed"], report["updated"]), (1, 1))
                self.assertEqual(connection.execute("SELECT * FROM items WHERE source_id=? ORDER BY item_id", (candidate["id"],)).fetchall(), before)
                self.assertEqual(connection.execute("SELECT content_at FROM source_state WHERE source_id=?", (candidate["id"],)).fetchone(), content_at)
                state = dict(candidate)
                dashboard.load_source_state(connection, state)
                self.assertEqual(dashboard.source_health_status(state), "ERROR")
                self.assertEqual(state["_cache_available"], "1")
                self.assertEqual(len(dashboard.cached_items(connection, neighbor["id"])), 2)

    def test_unchanged_feed_reuses_validator_without_parsing_posts_or_media(self):
        source = sources()[0]
        state = {"request_key": dashboard.source_request_key(source), "etag": '"last-good"',
                 "content_at": str(time.time()), "cache_available": "1"}
        with requests(not_modified(ETag='"last-good"')) as opener, \
                mock.patch.object(dashboard.rss_sources, "parse_feed", side_effect=AssertionError("304 parsed")):
            update = dashboard.refresh_source(source, state)
        self.assertIsNone(update.items)
        self.assertEqual(opener.open.call_args.args[0].get_header("If-none-match"), '"last-good"')

    def test_stalled_bridge_does_not_block_cached_keyboard_mouse_or_neighbor_fetch(self):
        with tempfile.TemporaryDirectory(prefix="signal-dash-expert-input-") as directory:
            root = Path(directory)
            candidate = {**sources()[0], "group": ""}
            neighbor = {"id": "lab", "title": "Lab", "type": "rss", "url": "https://fixture.invalid/lab", "group": ""}
            config, cache = root / "sources.toml", root / "cache.sqlite3"
            config.write_text("\n".join(
                "[[sources]]\n" + "\n".join(f"{field}={json.dumps(source[field])}" for field in ("id", "title", "type", "url", "group"))
                for source in (candidate, neighbor)))
            date = datetime.now(timezone.utc).isoformat()
            old = [{"title": "Workflow " + str(index), "body": body, "published": date,
                    "source": candidate["title"], "url": f"https://x.com/bcherny/status/{index}", "_kind": "feed"}
                   for index, body in enumerate(("CACHED_FIRST_OWN_END", "SECOND_DISTINCT_X_BODY_END"))]
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, candidate["id"], old)
                dashboard.cache_items(connection,neighbor['id'],[{'title':'Cached lab','body':'CACHED_LAB_OWN_END',
                    'published':date,'url':'https://fixture.invalid/release'}])
            bootstrap = f'''import dashboard,json,threading
from pathlib import Path
root=Path({str(root)!r})
release,workers = threading.Event(),[]
original_init = dashboard.BackgroundWorker.__init__
def init(self,*args,**kwargs):
    original_init(self,*args,**kwargs)
    workers.append(self)
def fetch(url,**options):
    if url.startswith('https://fxtwitter.com/'):
        release.wait(10)
        raise TimeoutError('controlled RSS timeout')
    (root/'neighbor-fetched').write_text('fetched')
    return b'<rss><channel><item><title>Lab update</title><link>https://fixture.invalid/release</link><description>HEALTHY_LAB_OWN_END</description></item></channel></rss>'
dashboard.BackgroundWorker.__init__,dashboard.fetch_url = init,fetch
dashboard.main()
release.set()
for worker in workers:
    for thread in worker.threads:
        thread.join(2)
print('EXPERT_WORKERS=' + json.dumps({{'closed':all(worker.closed for worker in workers),'alive':sum(thread.is_alive() for worker in workers for thread in worker.threads)}}),flush=True)
'''
            with TerminalHarness("--config", str(config), "--cache", str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b"CACHED_FIRST_OWN_END")
                terminal.select_source(candidate["id"])
                terminal.write(b"\tj")
                terminal.read_until(b"SECOND_DISTINCT_X_BODY_END")
                terminal.output.clear()
                terminal.write(b"\x1b[<64;45;10M\x1b[<0;45;3M")
                terminal.read_until(b"CACHED_FIRST_OWN_END")
                # Return to Sources and enter the unrelated feed while X is held.
                terminal.write(b"\x1b[Z")
                terminal.select_source(neighbor["id"])
                terminal.read_until(b"CACHED_LAB_OWN_END")
                deadline=time.monotonic()+2
                while not (root/'neighbor-fetched').exists() and time.monotonic()<deadline:time.sleep(.005)
                self.assertTrue((root/'neighbor-fetched').exists())
                self.assertNotIn(b'HEALTHY_LAB_OWN_END',terminal.output,'partial results must await their refresh batch')
                started = time.monotonic()
                terminal.write(b"q")
                terminal.read_until(b"EXPERT_WORKERS=")
                self.assertEqual(terminal.wait(), 0)
                self.assertLess(time.monotonic() - started, 2)
                metrics = json.loads(terminal.output.split(b"EXPERT_WORKERS=", 1)[1].splitlines()[0])
                self.assertEqual(metrics, {"closed": True, "alive": 0})
                self.assertNotIn(b"Traceback", terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(dashboard.cached_items(connection,'lab')[0]['body'],'CACHED_LAB_OWN_END')


if __name__ == "__main__":
    unittest.main()
