"""Dated product notes, complete own text and unchanged persistent item flags."""
from contextlib import closing
import curses
from datetime import datetime, timedelta, timezone
import html
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import claude_products
import dashboard
import feed_sources
import product_sources
from source_transport import SourceCancelled, SourceTransport
from test_dashboard import GridWindow, TerminalHarness
from benchmarks import claude_product_notes


NOW = datetime(2026, 10, 16, 12, tzinfo=timezone.utc).timestamp()
URL = claude_products.URL


def source():
    return {'id':'claude-product', 'title':'Claude · Product Updates', 'type':'index',
            'provider':'claude-product', 'group':'Workflows & ideas', 'refresh_minutes':'60'}


def page(count=3, *, body='', edit=False):
    parts = ['<!doctype html><html><body><nav><h3 id="h_outside">Not a date</h3>OUTSIDE_NAV</nav>',
             '<div data-hc-section="body"><article>']
    month = None
    for number in range(count):
        date = datetime(2026, 10, 15) - timedelta(days=number)
        if (date.year,date.month) != month:
            parts.append(f'<div><h2 id="h_month_{number}">{date:%B %Y}</h2></div>')
            month = date.year,date.month
        parts.append(f'<div><h3 id="h_fixture_{number}"><span>{date:%B} {date.day}, {date.year}</span></h3></div>')
        parts.append(f'<div><p><b>Workflow {number}</b></p></div>')
        content = body or (f'<p>OWN_{number}_START 中文 λ '+('NEW_REVISION' if edit and number==0 else 'ORIGINAL')+
            f' OWN_{number}_COMPLETE_END</p><ul><li>Feature {number}a</li><li>Feature {number}b</li></ul>'
            '<p><a href="/en/articles/fixture">Guide</a></p>'
            '<pre><code>a &lt; b &amp;&amp; c &gt; d\nLITERAL_SECOND_LINE</code></pre>')
        parts.append(content)
    parts.append('</article></div><footer>OUTSIDE_FOOTER</footer>'
                 '<script>{"fake":"<h3 id=\"h_fake\">January 1, 2099</h3>"}</script></body></html>')
    return ''.join(parts).encode()


def parsed(payload=None):
    return feed_sources.parse_index('claude-product', page() if payload is None else payload)


class ClaudeProductParserTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_all_days_keep_their_own_full_text_and_do_not_share_a_story(self):
        rows = parsed()
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 3)
        self.assertEqual(len({dashboard.story_url(row) for row in rows}), 3)
        for number,row in enumerate(rows):
            day = (datetime(2026,10,15)-timedelta(days=number)).date().isoformat()
            self.assertEqual(row['id'], 'claude-product:'+day)
            self.assertEqual(row['title'], f'Workflow {number}')
            self.assertEqual(row['published'], day)
            self.assertEqual(row['url'], URL+f'#h_fixture_{number}')
            self.assertIn(f'OWN_{number}_COMPLETE_END', dashboard.html_to_text(row['body']))
            self.assertNotIn(f'OWN_{(number+1)%3}_', row['body'])
            self.assertEqual(row['_release_scope'], 'product')
            self.assertEqual(row['_kind'], 'release-note')
            self.assertEqual(row['_date_basis'], 'publisher calendar day')
            self.assertRegex(row['_note_digest'], r'^[a-f0-9]{64}$')

    def test_lists_links_unicode_and_literal_examples_survive_without_execution(self):
        row = parsed()[0]
        text = dashboard.html_to_text(row['body'])
        for value in ('中文 λ','Feature 0a','Feature 0b','a < b && c > d','LITERAL_SECOND_LINE'):
            self.assertIn(value, text)
        self.assertIn('href="https://support.claude.com/en/articles/fixture"', row['body'])
        self.assertNotIn('OUTSIDE_', row['body'])
        self.assertNotIn('2099', row['body'])

    def test_complete_archive_is_not_the_generic_first_hundred_items(self):
        with mock.patch.object(feed_sources, 'MAX_INDEX_ITEMS', 1):
            rows = parsed(page(130))
        self.assertEqual(len(rows), 130)
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 130)
        self.assertIn('OWN_129_COMPLETE_END', rows[-1]['body'])
        self.assertEqual(len({row['id'] for row in rows}), 130)

    def test_media_scripts_hidden_navigation_and_forms_are_not_content_or_fetches(self):
        payload = page(body='<p>OWN_TEXT_END</p><script>RUN_ME</script><style>STYLE_ME</style>'
            '<nav><h3 id="h_nav">Not a date</h3>NAV_ME</nav><p hidden>HIDDEN_ME</p>'
            '<aside>ASIDE_ME</aside><iframe src="https://media.invalid/video">VIDEO_ME</iframe>'
            '<form>FORM_ME</form><img src="https://media.invalid/picture.png">')
        with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('linked fetch')):
            rows = parsed(payload)
        for row in rows:
            self.assertIn('OWN_TEXT_END', row['body'])
            for value in ('RUN_ME','STYLE_ME','NAV_ME','HIDDEN_ME','ASIDE_ME','VIDEO_ME','FORM_ME','media.invalid'):
                self.assertNotIn(value, row['body'])
            self.assertFalse(dashboard.item_images(row))
            self.assertFalse(row.get('video'))

    def test_unsafe_link_targets_are_plain_text_and_unrelated_attrs_are_removed(self):
        for target in ('javascript:alert(1)', 'data:text/html,x', 'https://user:pass@fixture.invalid/',
                       'https://fixture.invalid:bad/', 'https://fixture.invalid/a\nB'):
            with self.subTest(target=target):
                row = parsed(page(1,body='<p><a onclick="RUN_ME" href="'+html.escape(target,quote=True)+'">LABEL_END</a></p>'))[0]
                self.assertIn('LABEL_END', row['body'])
                self.assertNotIn('href=', row['body'])
                self.assertNotIn('onclick', row['body'])

    def test_day_identity_survives_publisher_anchor_rotation_and_full_tail_edits_change_review_digest(self):
        original = page(1,body='<p>FULL_START '+('paragraph '*9000)+' ORIGINAL_TAIL</p>')
        before = parsed(original)[0]
        moved = parsed(original.replace(b'h_fixture_0', b'h_new_anchor'))[0]
        after = parsed(original.replace(b'ORIGINAL_TAIL', b'REVISION_TAIL'))[0]
        self.assertEqual(before['id'], moved['id'])
        self.assertNotEqual(before['url'], moved['url'])
        self.assertEqual(before['_note_digest'], moved['_note_digest'])
        self.assertEqual(before['id'], after['id'])
        self.assertNotEqual(before['_note_digest'], after['_note_digest'])
        self.assertIn('ORIGINAL_TAIL', before['body'])
        self.assertIn('REVISION_TAIL', after['body'])

    def test_missing_day_anchor_bad_date_wrong_month_or_duplicate_day_reject_whole_snapshot(self):
        raw = page()
        changes = (raw.replace(b'id="h_fixture_1"', b''),
                   raw.replace(b'h_fixture_1', b'h_fixture_0'),
                   raw.replace(b'October 14, 2026', b'October 15, 2026'),
                   raw.replace(b'October 14, 2026', b'February 30, 2026'),
                   raw.replace(b'October 14, 2026', b'September 14, 2026'),
                   raw.replace(b'October 14, 2026', b'October 14'),
                   raw.replace(b'October 2026', b'October'),
                   raw.replace(b'October 2026', b'Unrecognized 2026'))
        for payload in changes:
            with self.subTest(payload=payload[:100]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                parsed(payload)

    def test_missing_ambiguous_truncated_or_unbalanced_article_is_not_certified(self):
        raw = page()
        for payload in (b'<html>No body</html>', raw.replace(b'data-hc-section="body"',b'data-other="body"'),
                        raw+raw, raw[:raw.index(b'</article>')], raw.replace(b'</article>',b''),
                        raw.replace(b'</p>', b'', 1), raw.replace(b'<article>', b'<article><article>',1)):
            with self.subTest(payload=payload[:80]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                parsed(payload)

    def test_empty_date_and_unrecognized_or_nested_headings_keep_the_previous_snapshot(self):
        raw = page(1)
        for payload in (page(0), raw.replace(b'<h2 id="h_month_0">',b'<h4 id="h_month_0">').replace(b'</h2>',b'</h4>'),
                        raw.replace(b'</article>',b'<h3 id="h_other">Unknown update</h3></article>'),
                        raw.replace(b'</article>',b'<blockquote><h3 id="h_nested">October 12, 2026</h3></blockquote></article>'),
                        raw[:raw.index(b'<div><p>')]+b'</article></div></body></html>',
                        raw.replace(b'<article>',b'<article><p>UNDATED_TEXT</p>')):
            with self.subTest(payload=payload[:80]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                parsed(payload)

    def test_size_note_and_html_depth_limits_fail_closed_without_slicing(self):
        with mock.patch.object(claude_products, 'MAX_NOTES', 2), self.assertRaisesRegex(ValueError, 'keeping cached content'):
            parsed(page(3))
        with mock.patch.object(claude_products, 'MAX_PAGE_BYTES', 10), self.assertRaisesRegex(ValueError, '2 MiB'):
            parsed(page())
        payload = page(1).replace(b'<article>', b'<article>'+b'<div>'*130).replace(b'</article>',b'</div>'*130+b'</article>')
        with self.assertRaisesRegex(ValueError, 'format limits'):
            parsed(payload)
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            parsed(page()+b'\xff')

    def test_cancellation_is_observed_without_turning_it_into_a_feed_failure(self):
        checks = []
        def check():
            checks.append(True)
            if len(checks) == 5:
                raise SourceCancelled('owned cancellation')
        with self.assertRaises(SourceCancelled):
            product_sources.parse_updates('claude-product',page(130),check=check)
        self.assertEqual(len(checks),5)
        with closing(SourceTransport()) as owner:
            owner.close()
            with owner.activate(), self.assertRaises(SourceCancelled):
                dashboard.source_items(source(), lambda url: self.fail('closed owner fetched'))

    def test_shared_optional_source_has_its_own_version_not_a_dependency_on_rss_parsing(self):
        catalog = dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
        configured = next(row for row in catalog if row['id']=='claude-product')
        for name,value in source().items():
            self.assertEqual(configured[name],value)
        self.assertEqual(dashboard.refresh_interval(configured),3600)
        self.assertEqual(feed_sources.index_url('claude-product'),URL)
        before = {row['id']:dashboard.source_request_key(row) for row in catalog}
        with mock.patch.dict(feed_sources.INDEX_ARCHIVE_VERSIONS, {'claude-product':'future'}):
            for row in catalog:
                self.assertEqual(dashboard.source_request_key(row)!=before[row['id']],row['id']=='claude-product')
        with mock.patch.object(dashboard.rss_sources,'PARSER_VERSION','future'):
            self.assertEqual(dashboard.source_request_key(configured), before[configured['id']])

    def test_single_changelog_request_and_identical_content_skip_item_import(self):
        with mock.patch.object(dashboard, 'fetch_url', return_value=page()) as fetch:
            first = dashboard.refresh_source(source())
            second = dashboard.refresh_source(source(), {'feed_digest':first.feed_digest,'cache_available':'1','date_available':'1'})
        self.assertEqual([call.args for call in fetch.call_args_list], [(URL,),(URL,)])
        self.assertEqual(len(first.items),3)
        self.assertIsNone(second.items)
        self.assertEqual(first.feed_digest,second.feed_digest)
        self.assertTrue(all(call.kwargs['max_bytes']==feed_sources.MAX_INDEX_BYTES for call in fetch.call_args_list))


class ClaudeProductPersistenceTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_cache_round_trip_and_revision_reopen_keep_save_hide_and_other_original_text(self):
        with closing(dashboard.open_cache(':memory:')) as connection, mock.patch.object(dashboard.time,'time',lambda:NOW):
            before = parsed()
            dashboard.cache_items(connection,'claude-product',before,30)
            old = dashboard.cached_items(connection,'claude-product')
            for row in old:
                dashboard.set_item_flag(connection,'claude-product',row,'read',True)
            dashboard.set_item_flag(connection,'claude-product',old[0],'saved',True)
            dashboard.set_item_flag(connection,'claude-product',old[1],'hidden',True)
            dashboard.cache_items(connection,'claude-product',parsed(page(edit=True)),30)
            rows = connection.execute('SELECT item_id,data,read,saved,hidden FROM items ORDER BY position').fetchall()
            self.assertEqual([row[0] for row in rows],[row['_item_id'] for row in old])
            self.assertEqual([row[2:] for row in rows],[(0,1,0),(1,0,1),(1,0,0)])
            self.assertIn('NEW_REVISION',json.loads(rows[0][1])['body'])
            self.assertEqual(json.loads(rows[1][1]),before[1])
            self.assertFalse(dashboard.set_item_flag(connection,'claude-product',old[0],'read',True))
            self.assertEqual(connection.execute('SELECT read FROM items WHERE item_id=?',(old[0]['_item_id'],)).fetchone(),(0,))

    def test_anchor_rotation_keeps_confirmed_flags_and_updates_original_link(self):
        with closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection,'claude-product',parsed(),30)
            original = dashboard.cached_items(connection,'claude-product')[0]
            for flag in ('read','saved','hidden'):
                dashboard.set_item_flag(connection,'claude-product',original,flag,True)
            dashboard.cache_items(connection,'claude-product',parsed(page().replace(b'h_fixture_0',b'h_new')),30)
            row = connection.execute('SELECT data,read,saved,hidden FROM items WHERE item_id=?',(original['_item_id'],)).fetchone()
            self.assertEqual(row[1:],(1,1,1))
            self.assertEqual(json.loads(row[0])['url'],URL+'#h_new')

    def test_failed_refresh_preserves_exact_cached_content_flags_and_last_good_window(self):
        with closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection,'claude-product',parsed(),30)
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            with mock.patch.object(dashboard,'fetch_url',return_value=page().split(b'</article>')[0]), self.assertRaises(ValueError):
                dashboard.refresh_source(source())
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(),before)

    def test_health_and_narrow_reader_use_product_labels_and_retained_controls(self):
        text = dashboard.html_to_text(dashboard.source_health_item({**source(),'_items':[]},NOW)['body'])
        self.assertIn('Official Claude product release notes',text)
        self.assertIn('publisher day',text)
        self.assertNotIn('ChatGPT',text)
        self.assertNotIn('RSS',text)
        for width in (96,180):
            window = GridWindow(width,32)
            with mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True):
                dashboard.draw(window,[source()],0,parsed(),0,0,'Owned product notes','preview','post',[])
            self.assertIn('[PRODUCT UPDATE]',window.line(0))
            self.assertIn('q Quit',window.line(31))

    def test_owned_keyboard_navigation_saves_two_days_without_mixing_their_contents(self):
        # Physical-source navigation must not depend on whether these fixed
        # publisher days still fall within the startup Today window.
        for days in (0, 2):
            with self.subTest(days=days), tempfile.TemporaryDirectory(prefix='sd-claude-product-') as directory:
                root = Path(directory)
                fixture,cache = root/'items.json',root/'owned.sqlite3'
                fixture.write_text(json.dumps(parsed()),encoding='utf-8')
                bootstrap = (f'import dashboard; dashboard.time.time=lambda:{NOW + days * 86400!r}; '
                             'dashboard.main()')
                with TerminalHarness('--json',str(fixture),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                    terminal.read_until(b'SOURCES')
                    if days:
                        self.assertNotIn(b'OWN_0_COMPLETE_END', terminal.output)
                    terminal.select_source('json')
                    terminal.read_until(b'OWN_0_COMPLETE_END')
                    terminal.write(b'\ts')
                    terminal.read_until(b'Saved.')
                    terminal.write(b'\x1b[B')
                    terminal.read_until(b'OWN_1_COMPLETE_END')
                    terminal.write(b's')
                    terminal.read_until(b'Saved.')
                    terminal.write(b'q')
                    self.assertEqual(terminal.wait(),0)
                    self.assertNotIn(b'Traceback',terminal.output)
                    self.assertNotIn(b'ResourceWarning',terminal.output)
                with closing(dashboard.open_cache(cache)) as connection:
                    saved = connection.execute('SELECT data FROM items WHERE saved=1 ORDER BY position').fetchall()
                self.assertEqual(len(saved),2)
                self.assertIn('OWN_0_COMPLETE_END',json.loads(saved[0][0])['body'])
                self.assertIn('OWN_1_COMPLETE_END',json.loads(saved[1][0])['body'])


class ClaudeProductDiagnosticTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_independent_day_anchor_and_text_inventory_catches_partial_or_mixed_notes(self):
        payload = page(130)
        rows = parsed(payload)
        self.assertEqual(claude_product_notes.inventory(payload,rows),130)
        for changed in (rows[:-1], [rows[1],rows[0],*rows[2:]],
                        [{**rows[0],'body':rows[1]['body']},*rows[1:]],
                        [{**rows[0],'url':URL+'#different'},*rows[1:]]):
            with self.subTest(count=len(changed)), self.assertRaises(AssertionError):
                claude_product_notes.inventory(payload,changed)

    def test_revalidation_uses_only_two_fixed_metadata_reads_and_no_item_rewrites(self):
        with mock.patch.object(dashboard,'fetch_source_metadata',return_value=page()) as fetch, \
             mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('unowned fetch')):
            report = claude_product_notes.probe(revalidate=True)
        self.assertEqual(report['status'],'ok',report)
        self.assertEqual(report['updates'],3)
        self.assertEqual(report['publisher_days'],3)
        self.assertEqual(report['unchanged_item_writes'],0)
        self.assertEqual(report['full_readable_text_inventory'],'passed')
        self.assertEqual(fetch.call_count,2)
        self.assertTrue(all(call.args[1]==URL for call in fetch.call_args_list))

    def test_no_live_flag_never_starts_a_transport_or_touches_output(self):
        with mock.patch.object(sys,'argv',['claude_product_notes.py']), \
             mock.patch.object(claude_product_notes,'probe',side_effect=AssertionError('unapproved request')), \
             mock.patch('sys.stderr'), self.assertRaises(SystemExit) as stopped:
            claude_product_notes.main()
        self.assertEqual(stopped.exception.code,2)

    def test_diagnostic_refuses_to_overwrite_an_existing_report_before_network(self):
        with tempfile.TemporaryDirectory(prefix='sd-product-diagnostic-') as directory:
            path=Path(directory)/'existing.json'
            path.write_text('OWN_EXISTING_REPORT')
            with mock.patch.object(sys,'argv',['claude_product_notes.py','--live','--output',str(path)]), \
                 mock.patch.object(claude_product_notes,'probe',side_effect=AssertionError('unexpected request')), \
                 mock.patch('sys.stderr'), self.assertRaises(SystemExit) as stopped:
                claude_product_notes.main()
            self.assertEqual(stopped.exception.code,2)
            self.assertEqual(path.read_text(),'OWN_EXISTING_REPORT')


if __name__ == '__main__':
    unittest.main()
