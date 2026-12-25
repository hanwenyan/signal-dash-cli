import contextlib
import curses
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard
import feed_sources
import brief
from test_dashboard import TerminalHarness


def publication(title: str, slug: str, date: str = "2026-10-09", kind: str = "post") -> dict[str, object]:
    return {"_type": kind, "title": title, "slug": {"current": slug}, "publishedOn": date}


def flight_script(records: list[dict[str, object]], *, text: str = "an image\nwith : and é") -> str:
    # Exactly the framing found in the live index: resource hints, binary/text
    # length in UTF-8 bytes, adjacent data, and a serialized JSON collection.
    stream = ':HL["asset", "style"]\n1:T' + format(len(text.encode()), "x") + ',' + text
    stream += '2:' + json.dumps({"collection": json.dumps(records)}) + '\n'
    encoded = json.dumps([1, stream]).replace('<', '\\u003c').replace('>', '\\u003e')
    return '<script>self.__next_f.push(' + encoded + ')</script>'


PRODUCT_CARD = b'''<a class="ResourceCard-module__abc__card" href="/resources/articles/fixture-workflow">
    <span class="ResourceCard-module__abc__meta">Nov 24, 2026</span><h3>Skills over MCP</h3></a>'''


class PublicationIndexTests(unittest.TestCase):
    def test_news_category_and_description_do_not_replace_the_dated_headline(self):
        payload = b'''<div><div><a href="/news/results"><h3>Quarterly results</h3></a>
            <a class="card_category-link" href="/news/announcements">Announcements</a>
            <time>Nov 20, 2026</time></div><div aria-hidden="true">
            <a href="/news/announcements">Announcements</a>
            <a href="/news/results"><p>The original text about the announcement.</p></a></div></div>'''
        records = feed_sources.parse_index('anthropic-news', payload)
        self.assertEqual([(row['title'], row['published']) for row in records], [('Quarterly results','2026-11-20')])

    def test_claude_product_card_can_reach_try_via_the_existing_anthropic_source(self):
        articles = feed_sources.load_index('anthropic-news',
            lambda url: PRODUCT_CARD if url == feed_sources.CLAUDE_UPDATES_URL
            else flight_script([publication('Official announcement','old')]).encode())
        article = articles[0]
        stamp = dashboard.timestamp_seconds(article['published'])
        signal = brief.classify(brief.Headline(1, article['title'], article['url'], article['_kind'],
                                              'ai labs & apis', 'anthropic-news', stamp, stamp))
        self.assertEqual((article['published'], signal.lane), ('2026-11-24', 'Try'))

    def test_featured_root_model_url_and_archive_are_both_included(self) -> None:
        payload = '''<html><body><a href="/claude-example-model">
            <time>Oct 9, 2026</time><h4>Introducing Claude Example</h4>
            <p class="Hero__body">PUBLISHER_SUMMARY</p></a>'''
        payload += flight_script([publication("Introducing Claude Example", "claude-example-model"),
                                  publication("ARCHIVED_RELEASE", "archived-release", "2026-10-08")])
        items = feed_sources.parse_index("anthropic-news", (payload + '</body></html>').encode())
        self.assertEqual([item["title"] for item in items], ["Introducing Claude Example", "ARCHIVED_RELEASE"])
        self.assertEqual(items[0]["url"], "https://www.anthropic.com/claude-example-model")
        self.assertIn("PUBLISHER_SUMMARY", items[0]["body"])
        self.assertNotIn("PUBLISHER_SUMMARY", items[1]["body"])
        self.assertIn("no article text", items[1]["body"])

    def test_archive_sort_is_chronological_across_timezones_and_bounded(self) -> None:
        records = [publication("Older timezone", "older", "2026-10-09T01:00:00+10:00"),
                   publication("Newer timezone", "newer", "2026-10-08T22:00:00Z")]
        with mock.patch.object(feed_sources, "MAX_INDEX_ITEMS", 1):
            items = feed_sources.parse_index("anthropic-news", flight_script(records).encode())
        self.assertEqual(items[0]["title"], "Newer timezone")

    def test_engineering_section_does_not_import_news_or_navigation(self) -> None:
        payload = '<a href="/news/not-engineering">Wrong section</a>'
        payload += flight_script([publication("Not engineering", "news", kind="post"),
                                  publication("Agent workflows", "workflows", kind="engineeringArticle")])
        items = feed_sources.parse_index("anthropic-engineering", payload.encode())
        self.assertEqual([item["title"] for item in items], ["Agent workflows"])
        self.assertEqual(items[0]["url"], "https://www.anthropic.com/engineering/workflows")

    def test_meta_sibling_dates_do_not_leak_between_cards(self) -> None:
        payload = b'''<html><body><main><div>
            <section><a href="https://research.meta.ai/blog/first/">FEATURED</a>
            <a href="https://research.meta.ai/blog/first/">FIRST_MODEL</a><p>October 9, 2026</p></section>
            <section><a href="/blog/second/" aria-label="Read SECOND_MODEL"><img src="logo.jpg"></a>
            <a href="/blog/second/">SECOND_MODEL</a><p>Sep 8, 2026</p></section>
            <section><a href="/blog/undated/">UNDATED_MODEL</a></section>
            </div></main></body></html>'''
        items = feed_sources.parse_index("meta-ai", payload)
        self.assertEqual([item["title"] for item in items], ["FIRST_MODEL", "SECOND_MODEL", "UNDATED_MODEL"])
        self.assertEqual([item["published"] for item in items], ["2026-10-09", "2026-09-08", ""])
        self.assertTrue(all("image" not in item and "images" not in item for item in items))

    def test_excerpts_are_escaped_not_interpreted_as_images_or_links(self) -> None:
        record = publication("Safe text", "safe")
        record["summary"] = '<img src="https://example.com/tracker"> & <script>not code</script>'
        items = feed_sources.parse_index("anthropic-news", flight_script([record]).encode())
        self.assertIn("&lt;img", items[0]["body"])
        self.assertEqual(dashboard.html_images(items[0]["body"]), ())
        self.assertIn("not code", dashboard.html_to_text(items[0]["body"]))

    def test_scripts_are_never_executed_and_empty_login_pages_fail(self) -> None:
        for payload in (b'<html>Sign in</html>', b'<script>raise_error();self.__next_f.push(not_json)</script>',
                        b'<script>self.__next_f.push([1, "1:Tbad,no data"])</script>'):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, "keeping cached content"):
                feed_sources.parse_index("anthropic-news", payload)

    def test_only_known_same_origin_article_urls_are_accepted(self) -> None:
        for href in ('https://evil.example/news/a', '//www.anthropic.com.evil/news/a',
                     'javascript:alert(1)', 'http://www.anthropic.com/news/a', '/news', '/news/../private',
                     'https://user:secret@www.anthropic.com/news/a', 'https://www.anthropic.com:123/news/a'):
            with self.subTest(href=href):
                self.assertEqual(feed_sources.article_url("anthropic-news", href), "")
        self.assertEqual(feed_sources.article_url("anthropic-news", '/news/safe/?utm_source=foo#x'),
                         'https://www.anthropic.com/news/safe')

    def test_index_size_and_nesting_are_bounded(self) -> None:
        with mock.patch.object(feed_sources, "MAX_INDEX_BYTES", 3), self.assertRaisesRegex(ValueError, "2 MiB"):
            feed_sources.parse_index("meta-ai", b'too long')
        with self.assertRaisesRegex(ValueError, "nesting"):
            feed_sources.parse_index("meta-ai", ('<main>' + '<div>' * 130).encode())


class ModelMetadataTests(unittest.TestCase):
    def record(self, identity: str = "Qwen/Example-Model", date: str = "2026-10-09T10:00:00Z") -> dict[str, object]:
        return {"id": identity, "createdAt": date, "private": False, "pipeline_tag": "text-generation",
                "library_name": "transformers", "tags": ["license:apache-2.0"]}

    def test_metadata_labels_repository_creation_without_fetching_weights(self) -> None:
        fetch = mock.Mock(return_value=json.dumps([self.record()]).encode())
        items = feed_sources.load_models("Qwen", "20", fetch)
        self.assertEqual(fetch.call_count, 1)
        url = fetch.call_args.args[0]
        self.assertIn("/api/models?", url)
        self.assertIn("author=Qwen", url)
        self.assertIn("sort=createdAt&direction=-1&limit=20", url)
        self.assertEqual(items[0]["url"], "https://huggingface.co/Qwen/Example-Model")
        self.assertEqual(items[0]["id"], "Qwen/Example-Model")
        self.assertEqual(items[0]["_kind"], "model")
        self.assertIn("not an official release", items[0]["body"])
        self.assertIn("apache-2.0", items[0]["body"])
        self.assertIn("repo created", dashboard.preview_lines(items[0], 70)[0][0])
        self.assertEqual(dashboard.reader_tabs(items[0], "post"), "[MODEL REPOSITORY]")

    def test_private_and_duplicate_repositories_are_ignored_and_limit_is_enforced(self) -> None:
        private = {**self.record("Qwen/Private"), "private": True}
        records = [private, self.record(), self.record(), self.record("Qwen/Second")]
        self.assertEqual(len(feed_sources.parse_models("Qwen", "4", json.dumps(records).encode())), 2)
        self.assertEqual(feed_sources.parse_models("Qwen", "1", json.dumps(records).encode()), [])
        self.assertEqual(feed_sources.parse_models("Qwen", "20", b'[]'), [])

    def test_invalid_schema_owner_id_and_creation_date_fail_visibly(self) -> None:
        payloads = [{"error": "rate limited"}, ["bad"], [self.record("another-owner/Example")],
                    [self.record("Qwen/../secret")], [self.record("Qwen/..")],
                    [{**self.record(), "createdAt": None}], [{**self.record(), "createdAt": "bad"}],
                    [{**self.record(), "createdAt": "2026-10-09"}], [{**self.record(), "private": "false"}]]
        for payload in payloads:
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, "keeping cached content"):
                feed_sources.parse_models("Qwen", "20", json.dumps(payload).encode())

    def test_author_and_limit_validation_prevents_arbitrary_endpoints(self) -> None:
        for author in ("", "../secret", "https://example.com", "Qwen&limit=500", "a" * 97):
            with self.subTest(author=author), self.assertRaisesRegex(ValueError, "author"):
                feed_sources.hub_url(author)
        for limit in ("0", "51", "1.5", "True", "inf", "-1"):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "limit"):
                feed_sources.hub_url("Qwen", limit)

    def test_model_identity_survives_metadata_changes_and_deduplicates_by_url(self) -> None:
        first = feed_sources.parse_models("Qwen", "20", json.dumps([self.record()]).encode())[0]
        second = {**first, "body": "Updated metadata"}
        self.assertEqual(dashboard.item_id("qwen", first), dashboard.item_id("qwen", second))
        grouped = dashboard.deduplicate_items([first, {**second, "source": "another source"}])
        self.assertEqual(len(grouped), 1)
        self.assertEqual(grouped[0]["_dedupe_count"], "2")


class NewSourceIntegrationTests(unittest.TestCase):
    def test_config_normalizes_official_endpoints_and_rejects_invalid_providers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'dashboard.toml'
            config.write_text('[[sources]]\nid="news"\ntype="index"\nprovider="anthropic-news"\n'
                              '[[sources]]\nid="models"\ntype="huggingface"\nauthor="Qwen"\nlimit=20\n')
            news, models = dashboard.load_sources(config)
            self.assertEqual(news["url"], feed_sources.INDEX_URLS["anthropic-news"])
            self.assertEqual(models["url"], feed_sources.hub_url("Qwen", "20"))
            config.write_text('[[sources]]\nid="news"\ntype="index"\nprovider="unknown"\n')
            with self.assertRaisesRegex(ValueError, "unknown index provider"):
                dashboard.load_sources(config)

    def test_new_remote_sources_use_startup_polling_and_failure_backoff(self) -> None:
        sources = [{"id": kind, "type": kind} for kind in ("index", "huggingface")]
        schedule = dashboard.RefreshSchedule(sources, now=0)
        worker = mock.Mock()
        worker.submit.return_value = True
        self.assertEqual(schedule.submit_due(worker, now=0), 2)
        schedule.finished("index", "bad page", now=0)
        schedule.finished("huggingface", "", now=0)
        self.assertEqual(schedule.next_due["index"], 60)
        self.assertEqual(schedule.next_due["huggingface"], dashboard.DEFAULT_REFRESH_SECONDS)
        self.assertTrue({"index", "huggingface"}.issubset(dashboard.HISTORY_SOURCE_TYPES))

    def test_source_dispatch_uses_size_bounded_requests_and_named_source(self) -> None:
        cases = [({"id": "news", "title": "News", "type": "index", "provider": "anthropic-news"},
                  [flight_script([publication("Release", "release")]).encode(), PRODUCT_CARD]),
                 ({"id": "qwen", "title": "Qwen Models", "type": "huggingface", "author": "Qwen"},
                  [json.dumps([ModelMetadataTests().record()]).encode()])]
        for source, payloads in cases:
            with self.subTest(kind=source["type"]), mock.patch.object(dashboard, "fetch_url", side_effect=payloads) as fetch:
                items = dashboard.source_items(source)
                self.assertEqual(items[0]["source"], source["title"])
                self.assertEqual(fetch.call_count, len(payloads))
                for call in fetch.call_args_list:
                    self.assertEqual(call.kwargs['max_bytes'], feed_sources.MAX_INDEX_BYTES)

    def test_health_distinguishes_repo_creation_from_publication(self) -> None:
        source = {"id": "models", "title": "Models", "type": "huggingface", "_items": []}
        body = dashboard.source_health_item(source, 100)["body"]
        self.assertIn("Newest repository created", body)
        self.assertNotIn("Newest published post", body)
        self.assertIn("not a release date", body)

    def test_default_sources_include_direct_announcement_and_financial_coverage(self) -> None:
        sources = {source['id']: source for source in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))}
        for identity in ("anthropic-news", "anthropic-engineering", "mistral-news", "meta-ai", "ft-ai", "deepseek-models", "qwen-models"):
            with self.subTest(identity=identity):
                self.assertIn(identity, sources)
        self.assertEqual(sources['mistral-news']['url'], 'https://mistral.ai/rss.xml')
        self.assertEqual(sources['ft-ai']['url'], 'https://www.ft.com/artificial-intelligence?format=rss')

    def test_real_curses_new_source_refresh_and_parser_failure_preserve_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / 'dashboard.toml', Path(directory) / 'cache.sqlite3'
            config.write_text('[[sources]]\nid="news"\ntitle="Official News"\ntype="index"\nprovider="anthropic-news"\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'news', [
                    {"title": "CACHED_MODEL_RELEASE", "url": "https://www.anthropic.com/news/old", "body": "Still readable"},
                    {"title": "SAVED_MODEL_RELEASE", "url": "https://www.anthropic.com/news/saved"},
                ], retain_days=30)
                cached = dashboard.cached_items(connection, 'news')[1]
                dashboard.set_item_flag(connection, 'news', cached, 'saved', True)
            payload = flight_script([publication("LIVE_INDEX_RESULT", "new")]).encode()
            bootstrap = ('import dashboard\n'
                         'calls=0\n'
                         'def fetch(url, **kwargs):\n'
                         f'    if url == dashboard.feed_sources.CLAUDE_UPDATES_URL: return {PRODUCT_CARD!r}\n'
                         '    global calls\n    calls+=1\n'
                         f'    return {payload!r} if calls == 1 else b"<html>Login challenge</html>"\n'
                         'dashboard.fetch_url=fetch\ndashboard.main()\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Official News')
                terminal.select_source('news')
                terminal.read_until(b'LIVE_INDEX_RESULT')
                terminal.write(b'\tr')
                terminal.read_until(b'no recognizable articles')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                rows = dashboard.cached_items(connection, 'news')
                self.assertEqual({item['title'] for item in rows}, {'LIVE_INDEX_RESULT', 'CACHED_MODEL_RELEASE', 'SAVED_MODEL_RELEASE', 'Skills over MCP'})
                self.assertEqual(next(item for item in rows if item['title']=='SAVED_MODEL_RELEASE')['_saved'], '1')
                source = {"id":"news"}
                dashboard.load_source_state(connection, source)
                self.assertIn('no recognizable articles', source['_error'])


if __name__ == '__main__':
    unittest.main()
