import contextlib
import curses
import html
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard
import feed_sources
import release_sources
from test_dashboard import GridWindow, TerminalHarness


def gemini_page() -> bytes:
    return b'''<html><body><nav><h2 id="fake">October 10, 2026</h2>NAV_ONLY</nav>
        <div class="devsite-article-body clearfix">
        <p>INTRO_ONLY</p><h2 id="10-08-2026">October 8, 2026</h2>
        <ul><li><strong>FIRST_GEMINI_UPDATE</strong>: FIRST_BODY <code>first-model</code></li></ul>
        <p>A separate paragraph with <a href="/docs/first">linked docs</a>.</p>
        <h2 id="10-06-2026">October 6, 2026</h2>
        <ul><li><strong>SECOND_GEMINI_UPDATE</strong>: SECOND_BODY</li></ul>
        <p>&lt;img src="https://example.com/tracker"&gt; &amp; plain text</p>
        <script>BAD_SCRIPT();</script><img src="https://example.com/never-fetch">
        <h2 id="old-anchor-typo">December 13 2023</h2><p>OLD_BODY</p>
        </div><footer>FOOTER_ONLY</footer></body></html>'''


def grok_page(modified: str = "2026-10-09T00:00:00Z") -> bytes:
    schema = json.dumps({"@type": "Article", "headline": "Release Notes", "dateModified": modified})
    return (f'<html><head><script type="application/ld+json">{schema}</script></head><body>'
            '<nav><h3 id="fake">NAV_ONLY</h3></nav><main data-prose-wrapper="true">'
            '<h1>Release Notes</h1><div><span><h2 id="october">October</h2></span>'
            '<div><div><div>October 2<span aria-hidden="true">ICON_ONLY</span></div></div><div>'
            '<span><h3 id="grok-first">FIRST_GROK_UPDATE</h3></span><p>FIRST_GROK_BODY</p>'
            '</div></div><span><h2 id="september">September</h2></span>'
            '<div><div>Sept 21</div><div><span><h3 id="grok-second">SECOND_GROK_UPDATE</h3></span>'
            '<p>SECOND_GROK_BODY</p><pre><code>controlled_example(\n    value=1\n)</code></pre>'
            '<span><h3 id="grok-third">THIRD_GROK_UPDATE</h3></span><p>THIRD_GROK_BODY</p>'
            '<table><tr><th>Capability</th><th>Change</th></tr><tr><td>Example</td><td>Enabled</td></tr></table>'
            '</div></div><span><h2 id="december-2025">December 2025</h2></span>'
            '<div><div>December 16</div><div><h3 id="grok-old">OLD_GROK_UPDATE</h3><p>OLD_GROK_BODY</p>'
            '</div></div></div></main><footer>FOOTER_ONLY</footer></body></html>').encode()


class ReleaseParserTests(unittest.TestCase):
    def test_gemini_markdown_export_keeps_publisher_anchors_and_separates_sections(self) -> None:
        payload = b'''# Release notes

## November 19, 2026 {% id="11-19-2026" %}

* **Genie 4 availability:** See [API notes](/docs/models/genie-4).

## November 5, 2026 {% id="11-05-2026" %}

* Previous update.
'''
        current, previous = release_sources.parse_notes('gemini-api', payload)
        self.assertEqual(current['published'], '2026-11-19')
        self.assertTrue(current['url'].endswith('#11-19-2026'))
        self.assertIn('Genie 4 availability', current['title'])
        self.assertNotIn('Previous update', current['body'])
        self.assertEqual(previous['published'], '2026-11-05')

    def test_gemini_sections_keep_their_own_date_anchor_and_text(self) -> None:
        items = feed_sources.parse_index('gemini-api', gemini_page())
        self.assertEqual(len(items), 3)
        self.assertTrue(items[0]['title'].startswith('FIRST_GEMINI_UPDATE'))
        self.assertEqual(items[0]['published'], '2026-10-08')
        self.assertEqual(items[2]['published'], '2023-12-13')
        self.assertTrue(items[2]['url'].endswith('#old-anchor-typo'))
        for index, marker in enumerate(('FIRST_BODY', 'SECOND_BODY', 'OLD_BODY')):
            text = dashboard.html_to_text(items[index]['body'])
            self.assertIn(marker, text)
            for other in {'FIRST_BODY', 'SECOND_BODY', 'OLD_BODY'} - {marker}:
                self.assertNotIn(other, text)
            for hidden in ('INTRO_ONLY', 'NAV_ONLY', 'FOOTER_ONLY', 'BAD_SCRIPT'):
                self.assertNotIn(hidden, text)
        self.assertEqual(dashboard.html_images(items[1]['body']), ())
        self.assertIn('<img src=', dashboard.html_to_text(items[1]['body']))
        self.assertNotIn('image', items[1])

    def test_grok_dates_are_card_local_and_multiple_same_day_updates_stay_separate(self) -> None:
        items = feed_sources.parse_index('grok-api', grok_page())
        self.assertEqual([item['title'] for item in items],
                         ['FIRST_GROK_UPDATE', 'SECOND_GROK_UPDATE', 'THIRD_GROK_UPDATE', 'OLD_GROK_UPDATE'])
        self.assertEqual([item['published'] for item in items],
                         ['2026-10-02', '2026-09-21', '2026-09-21', '2025-12-16'])
        self.assertIn('year resolved', dashboard.html_to_text(items[0]['body']))
        self.assertNotIn('year resolved', dashboard.html_to_text(items[3]['body']))
        self.assertIn('Capability | Change', dashboard.html_to_text(items[2]['body']))
        self.assertIn('controlled_example(\n    value=1\n)', html.unescape(items[1]['body']))
        for index, marker in enumerate(('FIRST_GROK_BODY', 'SECOND_GROK_BODY', 'THIRD_GROK_BODY', 'OLD_GROK_BODY')):
            text = dashboard.html_to_text(items[index]['body'])
            self.assertIn(marker, text)
            for other in {'FIRST_GROK_BODY', 'SECOND_GROK_BODY', 'THIRD_GROK_BODY', 'OLD_GROK_BODY'} - {marker}:
                self.assertNotIn(other, text)
            self.assertNotIn('ICON_ONLY', text)
            self.assertNotIn('NAV_ONLY', text)

    def test_yearless_archive_rolls_over_using_publisher_metadata_not_fetch_clock(self) -> None:
        payload = grok_page('2026-01-09T00:00:00Z').replace(b'October', b'December').replace(b'September', b'November').replace(b'Sept 21', b'Nov 21')
        items = release_sources.parse_notes('grok-api', payload)
        by_id = {item['id']: item for item in items}
        self.assertEqual(by_id['grok-api:grok-first']['published'], '2025-12-02')
        self.assertEqual(by_id['grok-api:grok-second']['published'], '2025-11-21')
        payload = grok_page().replace(b'September</h2>', b'January</h2>').replace(b'Sept 21', b'Jan 21')
        self.assertEqual(release_sources.parse_notes('grok-api', payload)[1]['published'], '2026-01-21')
        payload = grok_page('2026-01-09T00:00:00Z').replace(b'October', b'January').replace(b'September', b'December').replace(b'Sept 21', b'Dec 21')
        by_id = {item['id']: item for item in release_sources.parse_notes('grok-api', payload)}
        self.assertEqual(by_id['grok-api:grok-first']['published'], '2026-01-02')
        self.assertEqual(by_id['grok-api:grok-second']['published'], '2025-12-21')

    def test_unknown_year_is_an_error_but_explicit_year_does_not_need_metadata(self) -> None:
        for payload in (grok_page('bad'), grok_page('').replace(b'Article', b'Unrelated')):
            with self.subTest(payload=payload[:100]), self.assertRaisesRegex(ValueError, 'publisher date/year.*keeping cached content'):
                release_sources.parse_notes('grok-api', payload)
        explicit = grok_page('').replace(b'October</h2>', b'October 2026</h2>')
        items = release_sources.parse_notes('grok-api', explicit)
        self.assertEqual(items[0]['published'], '2026-10-02')
        self.assertEqual(items[0]['_date_basis'], 'publisher date')

    def test_bad_or_partial_structures_fail_instead_of_silently_dropping_updates(self) -> None:
        cases = [
            ('gemini-api', gemini_page().replace(b'id="10-08-2026"', b'id="bad anchor"')),
            ('gemini-api', gemini_page().replace(b'October 8, 2026', b'February 30, 2026')),
            ('gemini-api', gemini_page().replace(b'October 8, 2026', b'October 8th, 2026')),
            ('gemini-api', gemini_page().replace(b'id="10-06-2026"', b'id="10-08-2026"')),
            ('gemini-api', gemini_page().replace(b'<h2 id="10-06-2026">', b'<section><h2 id="10-06-2026">').replace(b'</div><footer>', b'</section></div><footer>')),
            ('grok-api', grok_page().replace(b'October 2', b'not a date')),
            ('grok-api', grok_page().replace(b'Sept 21', b'August 21')),
            ('grok-api', grok_page().replace(b'id="grok-second"', b'id="grok-first"')),
            ('grok-api', grok_page().replace(b'<footer>', b'<h3 id="outside">Outside update</h3><footer>').replace(b'</main>', b'')),
            ('grok-api', b'<html>Please log in</html>'),
        ]
        for provider, payload in cases:
            with self.subTest(provider=provider, payload=payload[:80]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                release_sources.parse_notes(provider, payload)

    def test_inline_spaces_are_preserved_without_fetching_media_or_running_scripts(self) -> None:
        payload = gemini_page().replace(b'FIRST_BODY <code>first-model</code>', b'<span>first</span> <span>model</span><br>new line')
        first = release_sources.parse_notes('gemini-api', payload)[0]
        self.assertIn('first model new line', dashboard.html_to_text(first['body']))
        self.assertEqual(dashboard.html_images(first['body']), ())
        self.assertNotIn('image', first)
        self.assertNotIn('video', first)

    def test_page_elements_nesting_excerpts_and_item_count_are_bounded(self) -> None:
        with mock.patch.object(release_sources, 'MAX_PAGE_BYTES', 3), self.assertRaisesRegex(ValueError, '2 MiB'):
            release_sources.parse_notes('gemini-api', gemini_page())
        for payload in (b'<div>' * 130, b'<div class="devsite-article-body">' + b'<p>x</p>' * 20001 + b'</div>'):
            with self.subTest(size=len(payload)), self.assertRaisesRegex(ValueError, 'supported.*(nesting|element count)'):
                release_sources.parse_notes('gemini-api', payload)
        with mock.patch.object(release_sources, 'MAX_NOTE_CHARS', 24):
            item = release_sources.parse_notes('gemini-api', gemini_page())[0]
            self.assertIn('excerpt shortened', dashboard.html_to_text(item['body']))
        with mock.patch.object(feed_sources, 'MAX_INDEX_ITEMS', 1):
            self.assertEqual(len(feed_sources.parse_index('gemini-api', gemini_page())), 3)

    def test_text_and_embedded_metadata_have_independent_bounds(self) -> None:
        cases = [
            (b'<div class="devsite-article-body"><h2 id="date">October 8, 2026</h2><p>'
             + b'x' * (1024*1024+1) + b'</p></div>', 'supported text size'),
            (b'<script type="application/ld+json">' + b'x' * (128*1024+1) + b'</script>', 'metadata size'),
        ]
        for payload, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                release_sources.parse_notes('gemini-api', payload)

    def test_unknown_provider_and_malformed_encoding_do_not_produce_partial_items(self) -> None:
        with self.assertRaisesRegex(ValueError, 'unknown API changelog provider'):
            release_sources.parse_notes('https://example.com', gemini_page())
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            release_sources.parse_notes('gemini-api', gemini_page() + b'\xff')


class ReleaseIntegrationTests(unittest.TestCase):
    def test_both_sources_are_enabled_and_use_one_bounded_request(self) -> None:
        sources = {source['id']: source for source in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))}
        for provider, payload in (('gemini-api', gemini_page()), ('grok-api', grok_page())):
            source = sources[provider]
            self.assertEqual(source['url'], release_sources.RELEASE_URLS[provider])
            self.assertEqual(source['refresh_minutes'], '15')
            with self.subTest(provider=provider), mock.patch.object(dashboard, 'fetch_url', return_value=payload) as fetch:
                items = dashboard.source_items(source)
                fetch.assert_called_once_with(source['url'], max_bytes=feed_sources.MAX_INDEX_BYTES)
                self.assertTrue(all(item['source'] == source['title'] for item in items))
                self.assertTrue(all(dashboard.reader_tabs(item, 'post') == '[API UPDATE]' for item in items))

    def test_dedupe_preserves_distinct_updates_and_merges_only_same_section_copies(self) -> None:
        first, second, _ = feed_sources.parse_index('gemini-api', gemini_page())
        grouped = dashboard.deduplicate_items([first, second, {**first, 'source': 'Other source'}])
        self.assertEqual(len(grouped), 2)
        self.assertEqual(grouped[0]['_dedupe_count'], '2')
        self.assertTrue(grouped[0]['url'].endswith('#10-08-2026'))
        normal_articles = [{**item, '_kind': 'feed'} for item in (first, second)]
        self.assertEqual(len(dashboard.deduplicate_items(normal_articles)), 2)
        bad = [{**first, 'url': 'https://example.com/notes'}, {**first, 'url': 'https://example.com/notes#bad anchor'}]
        self.assertEqual(dashboard.deduplicate_items(bad), bad)

    def test_save_and_hide_survive_edits_while_the_same_anchor_becomes_unread(self) -> None:
        original = feed_sources.parse_index('gemini-api', gemini_page())
        revised = feed_sources.parse_index('gemini-api', gemini_page().replace(b'FIRST_GEMINI_UPDATE', b'REVISED_GEMINI_UPDATE').replace(b'FIRST_BODY', b'REVISED_BODY'))
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            dashboard.cache_items(connection, 'gemini-api', original, retain_days=30)
            item = dashboard.cached_items(connection, 'gemini-api')[0]
            for flag in ('read', 'saved', 'hidden'):
                dashboard.set_item_flag(connection, 'gemini-api', item, flag, True)
            self.assertEqual(dashboard.item_id('gemini-api', original[0]), dashboard.item_id('gemini-api', revised[0]))
            dashboard.cache_items(connection, 'gemini-api', revised, retain_days=30)
            rows = dashboard.cached_items(connection, 'gemini-api')
            self.assertEqual(len(rows), 2)  # Hidden items correctly stay out of the visible queue.
            stored = connection.execute('SELECT data, read, saved, hidden FROM items WHERE source_id=? AND item_id=?',
                                        ('gemini-api', item['_item_id'])).fetchone()
            self.assertTrue(json.loads(stored[0])['title'].startswith('REVISED_GEMINI_UPDATE'))
            self.assertEqual(stored[1:], (0, 1, 1))
            self.assertNotIn('FIRST_BODY', stored[0])

    def test_draw_keeps_api_label_text_and_bottom_actions_at_both_widths(self) -> None:
        source = {'id': 'grok-api', 'title': 'Grok API', 'type': 'index', 'provider': 'grok-api'}
        items = feed_sources.parse_index('grok-api', grok_page())
        for item in items:
            item['source'] = source['title']
        source['_items'] = source['_display_items'] = items
        for width in (96, 180):
            with self.subTest(width=width):
                window = GridWindow(width, 34)
                with mock.patch.object(curses, 'ACS_HLINE', 0, create=True), mock.patch.object(curses, 'ACS_VLINE', 0, create=True):
                    dashboard.draw(window, [source], 0, items, 1, 0, 'Controlled fixture', 'preview', 'post', None, reader_action=1)
                text = '\n'.join(window.line(row) for row in range(window.height))
                self.assertIn('[API UPDATE]', window.line(0))
                self.assertIn('SECOND_GROK_BODY', text)
                self.assertNotIn('FIRST_GROK_BODY', text)
                self.assertNotIn('THIRD_GROK_BODY', text)
                self.assertIn('OPEN ORIGINAL', window.line(31))
                self.assertIn('COPY LINK', window.line(31))

    def test_real_curses_refresh_failure_retains_distinct_saved_updates(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / 'dashboard.toml', Path(directory) / 'cache.sqlite3'
            config.write_text('[[sources]]\nid="grok-api"\ntitle="Grok API"\ntype="index"\nprovider="grok-api"\n')
            old = feed_sources.parse_index('grok-api', grok_page().replace(b'FIRST_GROK_UPDATE', b'OLD_TITLE'))
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'grok-api', old, retain_days=30)
                item = dashboard.cached_items(connection, 'grok-api')[0]
                dashboard.set_item_flag(connection, 'grok-api', item, 'saved', True)
            bootstrap = ('import dashboard\ncalls=0\n'
                         'def fetch(*args, **kwargs):\n    global calls\n    calls+=1\n'
                         f'    return {grok_page()!r} if calls == 1 else b"<html>Login challenge</html>"\n'
                         'dashboard.fetch_url=fetch\ndashboard.main()\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Grok API')
                terminal.select_source('grok-api')
                terminal.read_until(b'FIRST_GROK_UPDATE')
                terminal.write(b'\t')
                terminal.write(b'j')
                terminal.read_until(b'SECOND_GROK_BODY')
                terminal.write(b'r')
                terminal.read_until(b'keeping cached content')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                rows = dashboard.cached_items(connection, 'grok-api')
                self.assertEqual(len(rows), 4)
                self.assertEqual(rows[0]['title'], 'FIRST_GROK_UPDATE')
                self.assertEqual(rows[0]['_saved'], '1')
                source = {'id': 'grok-api'}
                dashboard.load_source_state(connection, source)
                self.assertIn('keeping cached content', source['_error'])


if __name__ == '__main__':
    unittest.main()
