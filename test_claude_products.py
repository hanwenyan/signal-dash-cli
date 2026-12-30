"""Claude changelog posts, their own summaries and unchanged persistent item flags."""
from contextlib import closing
import curses
from datetime import datetime, timedelta, timezone
import html
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError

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
    posts = []
    for number in range(count):
        day = datetime(2026, 10, 15) - timedelta(days=number)
        content = body or (f'<p>OWN_{number}_START 中文 λ <a href="/product">Guide</a> '
                           + ('NEW_REVISION' if edit and number == 0 else 'ORIGINAL') + f' OWN_{number}_COMPLETE_END</p>')
        posts.append(f'<article class="post" data-post=""><div><span class="date">{day:%b} {day.day}, {day.year}</span>'
                     f'<h2><a href="/changelog/post-{number}">Workflow {number}</a></h2><div class="summary">{content}</div>'
                     '<div class="tags"><a href="/changelog?product=claude">TAG_ONLY</a><button>+2</button></div>'
                     '<div><img src="https://media.invalid/picture.png"></div></div></article>')
    return ('<!doctype html><html><body><nav><article data-post=""><h2>OUTSIDE_NAV</h2></article></nav>'
            '<main id="main-content"><h1>Changelog</h1>' + ''.join(posts) + '</main><footer>OUTSIDE_FOOTER</footer>'
            '<script>{"fake":"<article data-post></article>"}</script></body></html>').encode()


def headlines(count=3):
    items = ''.join(f'<item><title>Workflow {number}</title><link>{URL}/post-{number}</link><guid>{URL}/post-{number}</guid>'
                    f'<pubDate>{datetime(2026, 10, 15) - timedelta(days=number):%a, %d %b %Y} 17:09:39 GMT</pubDate></item>' for number in range(count))
    return f'<rss version="2.0"><channel><title>Claude changelog</title>{items}</channel></rss>'.encode()


def parsed(payload=None):
    return feed_sources.parse_index('claude-product', page() if payload is None else payload)


class ClaudeProductParserTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_every_post_keeps_its_own_title_link_day_and_summary(self):
        rows = parsed()
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 3)
        for number,row in enumerate(rows):
            self.assertEqual(row['id'], f'claude-product:post-{number}')
            self.assertEqual(row['title'], f'Workflow {number}')
            self.assertEqual(row['published'], (datetime(2026,10,15)-timedelta(days=number)).date().isoformat())
            self.assertEqual(row['url'], f'{URL}/post-{number}')
            self.assertEqual(dashboard.html_to_text(row['body']), f'OWN_{number}_START 中文 λ Guide ORIGINAL OWN_{number}_COMPLETE_END')
            self.assertIn('href="https://claude.com/product"', row['body'])
            self.assertEqual((row['_kind'],row['_release_scope'],row['_date_basis']), ('release-note','product','publisher calendar day'))
            self.assertRegex(row['_note_digest'], r'^[a-f0-9]{64}$')

    def test_the_feed_supplies_the_same_posts_as_headlines(self):
        rows = claude_products.parse_headlines(headlines())
        for row,full in zip(rows,parsed(),strict=True):
            for field in ('id','title','url','published','_note_digest'):
                self.assertEqual(row[field],full[field])
            self.assertIn('only this headline',row['body'])
        for payload in (headlines(0), headlines(1).replace(b'post-0</link>',b'../news/x</link>'), headlines(1).replace(b'17:09:39',b'soon'),
                        headlines(1).replace(b'https://claude.com/changelog/post-0</link>',b'https://claude.com.invalid/changelog/post-0</link>')):
            with self.subTest(payload=payload[-200:]), self.assertRaisesRegex(ValueError,'keeping cached content'):
                claude_products.parse_headlines(payload)

    def test_a_redesigned_or_missing_page_falls_back_to_headlines(self):
        gone = HTTPError(URL,404,'Not Found',{},io.BytesIO())
        self.addCleanup(gone.close)
        for answer in (b'<html><main><p>New design</p></main></html>', b'x'*(feed_sources.MAX_INDEX_BYTES+1), gone):
            with self.subTest(answer=str(answer)[:40]):
                fetch = mock.Mock(side_effect=[answer,headlines()])
                rows = feed_sources.load_index('claude-product',fetch)
                self.assertEqual([call.args[0] for call in fetch.call_args_list],[URL,claude_products.FEED_URL])
                self.assertEqual([row['title'] for row in rows],['Workflow 0','Workflow 1','Workflow 2'])
        with self.assertRaises(ValueError):
            feed_sources.load_index('claude-product',mock.Mock(return_value=b'<html>Challenge</html>'))
        fetch = mock.Mock(return_value=b'<html>Challenge</html>')
        with self.assertRaises(ValueError):
            feed_sources.load_index('mistral-api',fetch)
        fetch.assert_called_once()

    def test_a_post_without_a_summary_keeps_its_headline(self):
        row, = parsed(page(1,body='<div></div>'))
        self.assertEqual(row['title'],'Workflow 0')
        self.assertIn('only this headline',row['body'])

    def test_complete_page_is_not_the_generic_first_hundred_items(self):
        with mock.patch.object(feed_sources, 'MAX_INDEX_ITEMS', 1):
            rows = parsed(page(130))
        self.assertEqual(len({row['id'] for row in rows}), 130)
        self.assertIn('OWN_129_COMPLETE_END', rows[-1]['body'])

    def test_media_scripts_tags_navigation_and_forms_are_not_content_or_fetches(self):
        payload = page(body='<p>OWN_TEXT_END</p><script>RUN_ME</script><style>STYLE_ME</style><p hidden>HIDDEN_ME</p>'
            '<aside>ASIDE_ME</aside><p><button>BUTTON_ME</button></p><p><img src="https://media.invalid/other.png"></p>')
        with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('linked fetch')):
            rows = parsed(payload)
        for row in rows:
            self.assertEqual(dashboard.html_to_text(row['body']),'OWN_TEXT_END')
            self.assertNotIn('media.invalid',row['body'])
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

    def test_a_new_headline_reopens_a_post_but_a_new_summary_does_not(self):
        before = parsed()[0]
        self.assertEqual(parsed(page(edit=True))[0]['_note_digest'], before['_note_digest'])
        self.assertIn('NEW_REVISION', parsed(page(edit=True))[0]['body'])
        renamed = parsed(page().replace(b'Workflow 0',b'Workflow zero'))[0]
        self.assertEqual(renamed['id'], before['id'])
        self.assertNotEqual(renamed['_note_digest'], before['_note_digest'])

    def test_one_unreadable_post_rejects_the_whole_page(self):
        raw = page()
        for payload in (raw.replace(b'/changelog/post-1',b'/news/post-1'), raw.replace(b'/changelog/post-1',b'https://evil.invalid/changelog/post-1'),
                        raw.replace(b'post-1',b'post-0'), raw.replace(b'Workflow 1',b' '), raw.replace(b'Oct 14, 2026',b'Yesterday'),
                        raw.replace(b'Oct 14, 2026',b'Feb 30, 2026'), raw.replace(b'Oct 14, 2026',b'Foo 14, 2026'),
                        raw.replace(b'Oct 14, 2026</span>',b'Oct 14, 2026</span><span>Oct 13, 2026</span>'),
                        raw.replace(b'<h2><a',b'<h2>Extra</h2><h2><a',1), page(0), b'<html>No body</html>', raw+raw,
                        raw[:raw.index(b'</main>')], raw.replace(b'</p>',b'',1), raw+b'\xff'):
            with self.subTest(payload=payload[200:420]), self.assertRaisesRegex(ValueError,'keeping cached content'):
                parsed(payload)

    def test_size_post_and_html_depth_limits_fail_closed_without_slicing(self):
        with mock.patch.object(claude_products, 'MAX_NOTES', 2), self.assertRaisesRegex(ValueError, 'keeping cached content'):
            parsed(page(3))
        with mock.patch.object(claude_products, 'MAX_PAGE_BYTES', 10), self.assertRaisesRegex(ValueError, '2 MiB'):
            parsed(page())
        with self.assertRaisesRegex(ValueError, 'format limits'):
            parsed(page(1,body='<div>'*130+'</div>'*130))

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

    def test_shared_source_has_its_own_version(self):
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

    def test_cache_round_trip_keeps_flags_when_the_page_and_feed_alternate(self):
        with closing(dashboard.open_cache(':memory:')) as connection, mock.patch.object(dashboard.time,'time',lambda:NOW):
            dashboard.cache_items(connection,'claude-product',parsed(),30)
            old = dashboard.cached_items(connection,'claude-product')
            for row in old:
                dashboard.set_item_flag(connection,'claude-product',row,'read',True)
            dashboard.set_item_flag(connection,'claude-product',old[0],'saved',True)
            dashboard.set_item_flag(connection,'claude-product',old[1],'hidden',True)
            for items in (claude_products.parse_headlines(headlines()),parsed(page(edit=True))):
                dashboard.cache_items(connection,'claude-product',items,30)
                rows = connection.execute('SELECT item_id,data,read,saved,hidden FROM items ORDER BY position').fetchall()
                self.assertEqual([row[0] for row in rows],[row['_item_id'] for row in old])
                self.assertEqual([row[2:] for row in rows],[(1,1,0),(1,0,1),(1,0,0)])
            self.assertIn('NEW_REVISION',json.loads(rows[0][1])['body'])

    def test_failed_refresh_preserves_exact_cached_content_flags_and_last_good_window(self):
        with closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection,'claude-product',parsed(),30)
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            with mock.patch.object(dashboard,'fetch_url',return_value=b'<html>Challenge</html>'), self.assertRaises(ValueError):
                dashboard.refresh_source(source())
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(),before)

    def test_health_and_narrow_reader_use_product_labels_and_retained_controls(self):
        text = dashboard.html_to_text(dashboard.source_health_item({**source(),'_items':[]},NOW)['body'])
        self.assertIn('Official Claude changelog',text)
        self.assertIn('headlines only',text)
        self.assertNotIn('ChatGPT',text)
        for width in (96,180):
            window = GridWindow(width,32)
            with mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True):
                dashboard.draw(window,[source()],0,parsed(),0,0,'Owned product notes','preview','post',[])
            self.assertIn('[PRODUCT UPDATE]',window.line(0))
            self.assertIn('q Quit',window.line(31))

    def test_owned_keyboard_navigation_saves_two_posts_without_mixing_their_contents(self):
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

    def test_independent_inventory_catches_partial_or_mixed_posts(self):
        payload = page(130)
        rows = parsed(payload)
        self.assertEqual(claude_product_notes.inventory(payload,rows),130)
        for changed in (rows[:-1], [rows[1],rows[0],*rows[2:]],
                        [{**rows[0],'body':rows[1]['body']},*rows[1:]],
                        [{**rows[0],'url':URL+'/different'},*rows[1:]]):
            with self.subTest(count=len(changed)), self.assertRaises(AssertionError):
                claude_product_notes.inventory(payload,changed)

    def test_revalidation_uses_only_two_fixed_metadata_reads_and_no_item_rewrites(self):
        with mock.patch.object(dashboard,'fetch_source_metadata',return_value=page()) as fetch, \
             mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('unowned fetch')):
            report = claude_product_notes.probe(revalidate=True)
        self.assertEqual(report['status'],'ok',report)
        self.assertEqual(report['updates'],3)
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
