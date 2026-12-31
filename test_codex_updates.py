"""Official product notes must not collapse into one ordinary article."""
from contextlib import closing
import curses
from email.utils import format_datetime
from datetime import datetime, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import dashboard
import feed_sources
import product_sources
import source_transport
from item_store import BodyStore, item_body
from test_dashboard import GridWindow, TerminalHarness


URL='https://learn.chatgpt.com/codex/changelog/rss.xml'
NOW=datetime(2026,10,16,12,tzinfo=timezone.utc).timestamp()

def source():
    return {'id':'codex-updates','title':'ChatGPT & Codex Updates','type':'index',
            'provider':'codex-updates','url':URL,'group':'Workflows & ideas','refresh_minutes':'60'}

def feed(count=3, *, edit=False, body=''):
    root=ET.Element('rss',version='2.0');channel=ET.SubElement(root,'channel')
    ET.SubElement(channel,'title').text='ChatGPT & Codex changelog'
    for number in range(count):
        row=ET.SubElement(channel,'item')
        ET.SubElement(row,'title').text='Codex app' if number<2 else f'Product note {number}'
        ET.SubElement(row,'link').text=f'https://developers.openai.com/codex/changelog/#codex-note-{number}'
        ET.SubElement(row,'pubDate').text=format_datetime(datetime(2026,10,15,number%24,tzinfo=timezone.utc))
        ET.SubElement(row,'description').text=row.findtext('title')
        ET.SubElement(row,dashboard.rss_sources.CONTENT).text=(body or f'# Product note {number}\n\nOWN_{number}_COMPLETE_END\n\n'
            '`a < b && c > d`; [docs](https://developers.openai.com/codex/)')+(' NEW_REVISION_END' if edit and number==0 else '')
    return ET.tostring(root,encoding='utf-8')

def parsed(payload=None):
    return feed_sources.parse_index('codex-updates',feed() if payload is None else payload)


class CodexProductSourceTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_supported_notes_keep_anchor_identity_and_complete_literal_content(self):
        rows=parsed()
        self.assertEqual(len(rows),3)
        self.assertEqual(len(dashboard.deduplicate_items(rows)),3)
        self.assertEqual(len({dashboard.story_url(row) for row in rows}),3)
        originals=dashboard.rss_sources.parse_feed(feed())
        for number,(row,original) in enumerate(zip(rows,originals)):
            with self.subTest(number=number):
                self.assertEqual(row['id'],f'codex-updates:codex-note-{number}')
                self.assertEqual((row['title'],row['url'],row['published']),
                                 (original['title'],original['url'],original['published']))
                self.assertEqual(html.unescape(row['body']),original['body'])
                self.assertEqual(dashboard.html_to_text(row['body']).splitlines(),
                                 [line for line in original['body'].splitlines() if line.strip()])
                self.assertEqual(row['_kind'],'release-note')
                self.assertEqual(row['_release_scope'],'product')
                self.assertRegex(row['_note_digest'],r'^[a-f0-9]{64}$')
                self.assertFalse(dashboard.item_images(row))
                self.assertFalse(row.get('video'))

    def test_a_feed_over_two_megabytes_is_read_but_other_indexes_keep_their_limit(self):
        self.assertEqual(len(parsed(feed(3,body='long line '*100000))),3)
        self.assertEqual(feed_sources.index_bytes('codex-updates'),8*1024*1024)
        self.assertEqual(feed_sources.index_bytes('claude-api'),feed_sources.MAX_INDEX_BYTES)

    def test_an_oversized_feed_keeps_its_newest_complete_updates(self):
        backwards=feed(6)  # The fixture is oldest first; the publisher is newest first.
        root=ET.fromstring(backwards);channel=root.find('channel');items=channel.findall('item')
        for item in items:channel.remove(item)
        for item in reversed(items):channel.append(item)
        whole=ET.tostring(root);full=parsed(whole)
        third=[end for end in range(len(whole)) if whole.startswith(b'</item>',end)][2]+len(b'</item>')
        for limit,count in ((third,3),(third-1,2),(third+20,3)):
            for payload in (whole,whole[:limit]):  # Uncut, and cut by the transport.
                with self.subTest(limit=limit), mock.patch.object(product_sources,'MAX_PAGE_BYTES',limit):
                    self.assertEqual(parsed(payload),full[:count])
        self.assertEqual(len(parsed(backwards)),6)
        with mock.patch.object(product_sources,'MAX_PAGE_BYTES',len(backwards)-40), self.assertRaisesRegex(ValueError,'newest first'):
            parsed(backwards)

    def test_cli_releases_in_html_become_readable_text(self):
        body=('<h2>New Features</h2>\n<ul><li>Press <code>a &lt; b</code> (<a data-id="1" href="https://github.com/x">#1</a>)</li></ul>'
              '<script>RUN_ME</script><img src="https://fixture.invalid/a.png">')
        row=parsed(feed(1,body=body))[0]
        self.assertEqual(html.unescape(row['body']),'New Features\nPress a < b (#1)')
        self.assertFalse(dashboard.item_images(row))
        moved=parsed(feed(1,body=body.replace('data-id="1"','data-id="2"')))[0]
        self.assertEqual(moved['_note_digest'],row['_note_digest'])
        with self.assertRaisesRegex(ValueError,'no readable text'):
            parsed(feed(1,body='<p><img src="https://fixture.invalid/a.png"></p>'))

    def test_product_header_is_not_an_api_or_model_update(self):
        item={'_kind':'release-note','_release_scope':'product'}
        self.assertEqual(dashboard.reader_tabs(item,'post'),'[PRODUCT UPDATE]')
        self.assertEqual(dashboard.reader_tabs({'_kind':'release-note'},'post'),'[API UPDATE]')
        self.assertEqual(dashboard.reader_tabs({'_kind':'release-note','_release_scope':'model'},'post'),'[MODEL UPDATE]')

    def test_shared_source_uses_official_curated_feed_hourly_without_changing_other_sources(self):
        configured=dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
        row=next(row for row in configured if row['id']=='codex-updates')
        for field,value in source().items():
            self.assertEqual(row[field],value)
        self.assertTrue(dashboard.history_retains_unread(row))
        self.assertEqual(feed_sources.index_url('codex-updates'),URL)
        self.assertEqual(dashboard.refresh_interval(row),3600)
        self.assertNotIn('_sec_contact',row)
        before={item['id']:dashboard.source_request_key(item) for item in configured}
        with mock.patch.object(dashboard.rss_sources,'PARSER_VERSION','future-parser'):
            self.assertNotEqual(dashboard.source_request_key(row),before[row['id']])
            for other in configured:
                if other['type']!='rss' and other['id']!=row['id']:
                    self.assertEqual(dashboard.source_request_key(other),before[other['id']])

    def test_complete_snapshot_is_not_silently_sliced_at_the_generic_index_limit(self):
        with mock.patch.object(feed_sources,'MAX_INDEX_ITEMS',1):
            rows=parsed(feed(112))
        self.assertEqual(len(rows),112)
        self.assertEqual(len(dashboard.deduplicate_items(rows)),112)
        self.assertIn('OWN_111_COMPLETE_END',html.unescape(rows[-1]['body']))
        self.assertNotIn('OWN_110_COMPLETE_END',html.unescape(rows[-1]['body']))

    def test_missing_fields_duplicate_sections_and_unsafe_links_reject_the_whole_snapshot(self):
        changes=[]
        for field in ('title','link','pubDate',dashboard.rss_sources.CONTENT):
            root=ET.fromstring(feed());row=root.findall('./channel/item')[-1]
            row.remove(row.find(field));changes.append(ET.tostring(root))
        for body in ('Codex app','# Codex app'):
            root=ET.fromstring(feed());root.findall('./channel/item')[0].find(dashboard.rss_sources.CONTENT).text=body
            changes.append(ET.tostring(root))
        for link in ('https://foreign.invalid/codex/changelog/#note',
                     'https://learn.chatgpt.com.evil.invalid/codex/changelog/#note',
                     'https://user@learn.chatgpt.com/codex/changelog/#note',
                     'http://learn.chatgpt.com/codex/changelog/#note',
                     'https://learn.chatgpt.com:443/codex/changelog/#note',
                     'https://learn.chatgpt.com/docs/other#note',
                     'https://learn.chatgpt.com/docs/changelog',
                     'https://learn.chatgpt.com/docs/changelog#bad%20anchor'):
            root=ET.fromstring(feed());root.findall('./channel/item')[-1].find('link').text=link
            changes.append(ET.tostring(root))
        root=ET.fromstring(feed());rows=root.findall('./channel/item');rows[-1].find('link').text=rows[0].findtext('link')
        changes.append(ET.tostring(root))
        for payload in changes:
            with self.subTest(payload=hashlib.sha256(payload).hexdigest()[:10]), self.assertRaisesRegex(ValueError,'keeping cached content'):
                parsed(payload)
        for payload in (b'<html>not a feed</html>',feed()[:-8],feed(0),feed()+b'<broken>'):
            with self.subTest(payload=payload[:20]), self.assertRaises((ValueError,ET.ParseError)):
                parsed(payload)

    def test_valid_new_official_host_and_day_or_timestamp_labels_are_not_guessed(self):
        root=ET.fromstring(feed());rows=root.findall('./channel/item')
        rows[0].find('link').text='https://learn.chatgpt.com/docs/changelog#codex-note-0'
        rows[1].find('pubDate').text='2026-10-14'
        rows[2].find('pubDate').text='2026-10-15T12:34:56.25+03:00'
        actual=parsed(ET.tostring(root))
        self.assertEqual(actual[0]['url'],rows[0].findtext('link'))
        self.assertEqual(actual[1]['published'],'2026-10-14')
        self.assertEqual(actual[2]['published'],'2026-10-15T12:34:56.25+03:00')
        root.find('./channel/item/pubDate').text='not a date'
        with self.assertRaisesRegex(ValueError,'keeping cached content'):
            parsed(ET.tostring(root))

    def test_edits_beyond_long_content_keep_identity_and_change_full_review_digest(self):
        original=parsed(feed(body='COMPLETE_START '+('full supplied text '*7000)+' OLD_TAIL'))
        changed=parsed(feed(body='COMPLETE_START '+('full supplied text '*7000)+' NEW_TAIL'))
        for before,after in zip(original,changed):
            self.assertEqual(before['id'],after['id'])
            self.assertNotEqual(before['_note_digest'],after['_note_digest'])
            self.assertIn('OLD_TAIL',html.unescape(before['body']))
            self.assertIn('NEW_TAIL',html.unescape(after['body']))

    def test_ordinary_article_fragment_routes_remain_distinct(self):
        ordinary=[{'url':'https://fixture.invalid/article#one','title':'First','body':'Own one'},
                  {'url':'https://fixture.invalid/article#two','title':'Second','body':'Own two'}]
        self.assertEqual(len(dashboard.deduplicate_items(ordinary)),2)

    def test_one_metadata_request_and_unchanged_snapshot_skip_import_with_no_linked_fetch(self):
        current=source()
        with mock.patch.object(dashboard,'fetch_url',return_value=feed()) as fetch:
            first=dashboard.refresh_source(current)
            second=dashboard.refresh_source(current,{'feed_digest':first.feed_digest,'cache_available':'1','date_available':'1'})
        self.assertEqual(fetch.call_count,2)
        for call in fetch.call_args_list:
            self.assertEqual(call.args,(URL,))
            self.assertEqual(call.kwargs['max_bytes'],8*1024*1024)
            self.assertTrue(call.kwargs['truncate'])
        self.assertEqual(len(first.items),3)
        self.assertIsNone(second.items)
        self.assertEqual(first.feed_digest,second.feed_digest)

    def test_changed_note_reopens_only_itself_while_save_hide_and_own_bodies_survive(self):
        with closing(dashboard.open_cache(':memory:')) as connection, mock.patch.object(dashboard.time,'time',lambda:NOW):
            dashboard.cache_items(connection,'codex-updates',parsed(),30)
            before=dashboard.cached_items(connection,'codex-updates')
            for item in before:dashboard.set_item_flag(connection,'codex-updates',item,'read',True)
            dashboard.set_item_flag(connection,'codex-updates',before[0],'saved',True)
            dashboard.set_item_flag(connection,'codex-updates',before[1],'hidden',True)
            dashboard.cache_items(connection,'codex-updates',parsed(feed(edit=True)),30)
            rows=connection.execute('SELECT item_id,data,read,saved,hidden FROM items ORDER BY position').fetchall()
            self.assertEqual([row[0] for row in rows],[row['_item_id'] for row in before])
            self.assertEqual([row[2:] for row in rows],[(0,1,0),(1,0,1),(1,0,0)])
            self.assertIn('NEW_REVISION_END',html.unescape(json.loads(rows[0][1])['body']))
            self.assertNotIn('NEW_REVISION_END',html.unescape(json.loads(rows[1][1])['body']))
            snapshot=connection.execute('SELECT * FROM items ORDER BY position').fetchall()
            with mock.patch.object(dashboard,'fetch_url',return_value=feed()[:-8]), self.assertRaises(ET.ParseError):
                dashboard.refresh_source(source())
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY position').fetchall(),snapshot)

    def test_combined_queue_preserves_all_notes_bodies_and_stale_review_receipts(self):
        with closing(dashboard.open_cache(':memory:')) as connection, closing(BodyStore(connection)) as bodies, \
                mock.patch.object(dashboard.time,'time',lambda:NOW):
            current=source();current['_items']=[]
            dashboard.cache_items(connection,current['id'],parsed(),30)
            with closing(dashboard.make_queue_store(connection,[current],bodies)) as store:
                old=list(store.rows(view='unread'))
                self.assertEqual(len(old),3)
                for item in old:
                    number=int(item['id'].rsplit('-',1)[-1])
                    self.assertIn(f'OWN_{number}_COMPLETE_END',html.unescape(item_body(item)))
                previous=next(item for item in old if item['id'].endswith('-0'))
                dashboard.cache_items(connection,current['id'],parsed(feed(edit=True)),30)
                changed=next(item for item in dashboard.cached_items(connection,current['id']) if item['id'].endswith('-0'))
                self.assertFalse(dashboard.set_item_flag(connection,current['id'],previous,'read',True))
                self.assertEqual(connection.execute('SELECT read FROM items WHERE item_id=?',(previous['_item_id'],)).fetchone(),(0,))
                self.assertNotEqual(changed['_note_digest'],previous['_note_digest'])

    def test_bounds_and_worker_cancellation_never_certify_a_partial_product_snapshot(self):
        with mock.patch.object(product_sources,'MAX_NOTES',2), self.assertRaisesRegex(ValueError,'complete update collection'):
            parsed(feed(3))
        with mock.patch.object(product_sources,'MAX_PAGE_BYTES',10), self.assertRaisesRegex(ValueError,'no complete update'):
            parsed(feed())
        with closing(source_transport.SourceTransport()) as owner:
            owner.close()
            with owner.activate(), self.assertRaises(source_transport.SourceCancelled), \
                 mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('closed owner made a request')):
                dashboard.source_items(source())
        checks=[]
        with closing(source_transport.SourceTransport()) as owner:
            def check():
                checks.append(True)
                if len(checks)==12:owner.close()
                owner.check()
            with self.assertRaises(source_transport.SourceCancelled):
                product_sources.parse_updates('codex-updates',feed(300),check=check)
        self.assertEqual(len(checks),12)

    def test_synchronous_product_parsing_does_not_sleep_or_use_worker_clocks(self):
        with mock.patch.object(dashboard.time,'monotonic',side_effect=AssertionError('UI parse clock')), \
             mock.patch.object(dashboard.time,'sleep',side_effect=AssertionError('UI parse sleep')):
            items=dashboard.source_items(source(),lambda url:feed())
        self.assertEqual(len(items),3)

    def test_source_health_and_narrow_reader_describe_product_notes_without_new_controls(self):
        current={**source(),'_items':[],'_item_count':'3','_dated_count':'3'}
        text=html.unescape(dashboard.source_health_item(current,NOW)['body'])
        self.assertIn('Official product changelog RSS',text)
        self.assertNotIn('Official page index',text)
        item=parsed()[0]
        for width in (96,180):
            grid=GridWindow(width,32)
            with mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True):
                dashboard.draw(grid,[source()],0,[item],0,0,'Owned product-source fixture','preview','post',[])
            self.assertIn('[PRODUCT UPDATE]',grid.line(0))
            self.assertIn('q Quit',grid.line(31))

    @unittest.skipUnless(os.name=='posix','requires an owned PTY')
    def test_owned_curses_navigation_saves_two_separate_product_notes(self):
        root=ET.fromstring(feed())
        for entry in root.findall('./channel/item'):
            entry.find('pubDate').text='Thu, 15 Oct 2026 12:00:00 GMT'
        payload=ET.tostring(root)
        with tempfile.TemporaryDirectory(prefix='signal-dash-product-input-') as directory:
            config,cache=Path(directory)/'config.toml',Path(directory)/'owned.sqlite3'
            config.write_text('[[sources]]\nid="codex-updates"\ntitle="ChatGPT & Codex Updates"\n'
                'type="index"\nprovider="codex-updates"\ngroup="Workflows & ideas"\nrefresh_minutes=60\n')
            with closing(dashboard.open_cache(cache)) as connection, mock.patch.object(dashboard.time,'time',lambda:NOW):
                dashboard.cache_items(connection,'codex-updates',parsed(payload),30)
            bootstrap=f'''import dashboard
dashboard.time.time=lambda:{NOW!r}
dashboard.fetch_url=lambda *args,**kwargs:{payload!r}
original=dashboard.draw
def observe(*args,**kwargs):
    if args[1][args[2]]['id']=='codex-updates' and args[3] and args[4]==0:
        args=(*args[:6],'OWN_PHYSICAL_READY',*args[7:])
    return original(*args,**kwargs)
dashboard.draw=observe
dashboard.main()
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'PRODUCT UPDATE')
                terminal.output.clear()
                terminal.select_source('codex-updates')
                terminal.read_until(b'OWN_PHYSICAL_READY')
                terminal.read_until(b'OWN_0_COMPLETE_END')
                terminal.output.clear()
                terminal.write(b'\ts\x1b[B')
                terminal.read_until(b'OWN_1_COMPLETE_END')
                terminal.write(b'sq')
                self.assertEqual(terminal.wait(),0)
                self.assertNotIn(b'Traceback',terminal.output)
            with closing(dashboard.open_cache(cache)) as connection:
                flags=connection.execute('SELECT saved FROM items WHERE source_id=? ORDER BY position',('codex-updates',)).fetchall()
                self.assertEqual(flags,[(1,),(1,),(0,)])


if __name__=='__main__':unittest.main()
