"""Atom URI bases must resolve without another request or resetting receipts."""
from contextlib import closing
import html
import json
import unittest
from unittest import mock
import urllib.error
import xml.etree.ElementTree as ET

import dashboard
import feed_urls
import http_client
import rss_sources
import source_transport
from test_http_cache import requests,response
from test_source_transport import result,META


URL='https://fixture.invalid/feeds/latest.atom'
FINAL='https://fixture.invalid/archive/current.atom'
ROOT='https://publisher.invalid/news/'
XHTML='http://www.w3.org/1999/xhtml'

def feed(*,base=ROOT,body='',kind='html',link='one',entry_base='articles/'):
    root=ET.Element(rss_sources.ATOM+'feed',{'{http://www.w3.org/XML/1998/namespace}base':base}) if base is not None else ET.Element(rss_sources.ATOM+'feed')
    entry=ET.SubElement(root,rss_sources.ATOM+'entry')
    if entry_base is not None:entry.set('{http://www.w3.org/XML/1998/namespace}base',entry_base)
    ET.SubElement(entry,rss_sources.ATOM+'title').text='Complete workflow'
    ET.SubElement(entry,rss_sources.ATOM+'link',href=link)
    ET.SubElement(entry,rss_sources.ATOM+'published').text='2026-10-15T12:00:00Z'
    content=ET.SubElement(entry,rss_sources.ATOM+'content',type=kind)
    if kind=='xhtml':content.append(ET.fromstring('<div xmlns="'+XHTML+'">'+body+'</div>'))
    else:content.text=body or '<p>OWN_COMPLETE_END</p><img src="../chart.png"/>'
    return ET.tostring(root,encoding='utf-8')

def load(payload):return dashboard.load_feed(URL,lambda _:payload)[0]


class AtomURLTests(unittest.TestCase):
    def tearDown(self):dashboard.clear_content_caches()

    def test_inherited_entry_and_feed_bases_resolve_article_and_image_without_fetching(self):
        with mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('extra fetch')):
            item=load(feed())
        self.assertEqual(item['url'],ROOT+'articles/one')
        self.assertEqual(dashboard.item_images(item),[ROOT+'chart.png'])
        self.assertEqual(item['_feed_url_key'],'one')
        self.assertIn('OWN_COMPLETE_END',dashboard.html_to_text(item['body']))

    def test_retrieval_uri_is_the_fallback_not_the_alternate_article_link(self):
        item=load(feed(base=None,entry_base=None,link='../posts/one',body='<a href="docs">Own docs</a><img src="chart.png"/>'))
        self.assertEqual(item['url'],'https://fixture.invalid/posts/one')
        self.assertEqual(dashboard.html_links(item['body']),('https://fixture.invalid/feeds/docs',))
        self.assertEqual(dashboard.item_images(item),['https://fixture.invalid/feeds/chart.png'])

    def test_content_wrapper_and_descendant_bases_stay_scoped_to_their_own_subtrees(self):
        payload=feed(kind='xhtml',body='<section xml:base="../media/"><a href="one">Own link</a><img src="chart.png"/></section>'
            '<p><img src="other.png"/></p>')
        root=ET.fromstring(payload);node=root.find('.//'+rss_sources.ATOM+'content')
        node.set('{http://www.w3.org/XML/1998/namespace}base','text/')
        node[0].set('{http://www.w3.org/XML/1998/namespace}base','parts/')
        item=load(ET.tostring(root))
        self.assertEqual(dashboard.html_links(item['body']),(ROOT+'articles/text/media/one',))
        self.assertEqual(dashboard.item_images(item),[ROOT+'articles/text/media/chart.png',ROOT+'articles/text/parts/other.png'])

    def test_html_content_entity_references_code_and_non_url_bytes_survive_rewriting(self):
        body='Before &amp; Ω <!-- keep --> <A class="own" HREF="../docs?x=1&amp;y=2">Own link</A> after.'
        body+='<code>&lt;img src="not-media.png"/&gt;</code><script>const x="<img src=not-media>";</script>'
        item=load(feed(body=body))
        self.assertIn('Before &amp; Ω <!-- keep --> ',item['body'])
        self.assertIn(' after.',item['body'])
        self.assertIn('&lt;img src="not-media.png"/&gt;',item['body'])
        self.assertEqual(dashboard.html_links(item['body']),(ROOT+'docs?x=1&y=2',))
        self.assertFalse(dashboard.item_images(item))

    def test_absolute_body_urls_plain_text_and_rss_bytes_keep_their_existing_behavior(self):
        absolute='<P class="a">Own &amp; complete</P><IMG SRC="https://images.invalid/one.png">'
        self.assertEqual(load(feed(body=absolute))['body'],absolute)
        literal='<img src="../not-media.png"> literal code'
        item=load(feed(kind='text',body=literal))
        self.assertEqual(item['body'],literal)
        raw=b'<rss><channel><item><title>RSS</title><link>relative</link><description>&lt;img src="relative.png"&gt;</description></item></channel></rss>'
        item=dashboard.load_feed(URL,lambda _:raw)[0]
        self.assertEqual((item['url'],item['body']),('relative','<img src="relative.png">'))

    def test_non_web_bases_and_local_references_never_gain_file_or_poster_authority(self):
        for base in ('file:///private/','data:text/plain,body','urn:unresolved:base'):
            with self.subTest(base=base):
                item=load(feed(base=base,body='<img src="relative.png"/><img src="file:///private/secret.png"/>'))
                self.assertFalse(dashboard.item_images(item))
        item=load(feed(body='<img src="//images.invalid/chart.png"/>'))
        self.assertEqual(dashboard.item_images(item),['https://images.invalid/chart.png'])

    def test_image_enclosure_uses_its_own_xml_base_and_does_not_replace_article(self):
        root=ET.fromstring(feed(body='OWN_COMPLETE_END'))
        entry=root.find(rss_sources.ATOM+'entry')
        ET.SubElement(entry,rss_sources.ATOM+'link',{'rel':'enclosure','type':'image/png','href':'chart.png',
            '{http://www.w3.org/XML/1998/namespace}base':'../pictures/'})
        item=load(ET.tostring(root))
        self.assertEqual(item['url'],ROOT+'articles/one')
        self.assertEqual(dashboard.item_images(item),[ROOT+'pictures/chart.png'])

    def test_upgrade_preserves_legacy_item_id_flags_and_original_field_dates(self):
        legacy={'source':'Own feed','title':'Complete workflow','body':'<p>OWN_COMPLETE_END</p><img src="../chart.png"/>',
                'url':'one','published':'2026-10-15T12:00:00Z','_kind':'feed'}
        corrected=load(feed())
        self.assertEqual(dashboard.item_id('own',legacy),dashboard.item_id('own',corrected))
        with closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection,'own',[legacy],30)
            item=dashboard.cached_items(connection,'own')[0]
            for flag in ('read','saved','hidden'):dashboard.set_item_flag(connection,'own',item,flag,True)
            dashboard.cache_items(connection,'own',[corrected],30)
            rows=connection.execute('SELECT item_id,data,read,saved,hidden FROM items').fetchall()
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0][2:],(1,1,1))
            stored=json.loads(rows[0][1])
            self.assertEqual(stored['url'],ROOT+'articles/one')
            self.assertEqual(stored['published'],legacy['published'])
            self.assertNotIn('_feed_original_body',stored)

    def test_newly_resolved_video_and_structured_titles_keep_the_legacy_identity(self):
        for kind in ('html','xhtml'):
            old={'title':'Complete workflow','body':'<a href="//v.redd.it/own">Own video</a>',
                 'url':'one','published':'2026-10-15T12:00:00Z','_kind':'feed'}
            current=load(feed(kind=kind,body=old['body']))
            self.assertEqual(current['video'],'https://v.redd.it/own')
            self.assertEqual(current['_feed_video_key'],'')
            self.assertEqual(dashboard.item_id('own',old),dashboard.item_id('own',current))
        payload=ET.fromstring(feed())
        title=payload.find('.//'+rss_sources.ATOM+'title')
        title.set('type','html');title.text='<b>Own headline</b>'
        current=load(ET.tostring(payload))
        self.assertEqual(current['title'],'Own headline')
        old={'title':'<b>Own headline</b>','url':'one','video':''}
        self.assertEqual(dashboard.item_id('own',old),dashboard.item_id('own',current))

    def test_inert_xhtml_script_links_do_not_change_video_identity_or_examples(self):
        item=load(feed(kind='xhtml',body='<script><a href="https://v.redd.it/inert">Literal example</a></script>'
            '<a href="//v.redd.it/actual">Actual</a>'))
        self.assertEqual(item['video'],'https://v.redd.it/actual')
        self.assertEqual(item['_feed_video_key'],'')
        self.assertIn('https://v.redd.it/inert',item['body'])

    def test_uri_expansion_and_base_limits_reject_whole_snapshots_without_cache_writes(self):
        with mock.patch.object(feed_urls,'MAX_URI_EXPANSION_BYTES',10),self.assertRaisesRegex(ValueError,'URI expansion.*keeping cached'):
            load(feed())
        with self.assertRaisesRegex(ValueError,'URI base.*keeping cached'):
            load(feed(base='https://publisher.invalid/'+'x'*8200))
        root=ET.fromstring(feed())
        entry=root.find(rss_sources.ATOM+'entry')
        root.append(ET.fromstring(ET.tostring(entry)))
        with mock.patch.object(feed_urls,'MAX_URI_EXPANSION_BYTES',100):
            self.assertEqual(len(rss_sources.parse_feed(feed())),1)
            with self.assertRaisesRegex(ValueError,'URI expansion'):
                load(ET.tostring(root))

    def test_sibling_entries_and_html_lookalikes_do_not_leak_bases_or_tag_offsets(self):
        body='<!-- <img src="one.png"> --><code>&lt;img src="one.png"&gt;</code>'
        body+='<img src="one.png">\n<img src="two.png"><img src="unfinished'
        root=ET.fromstring(feed(body=body))
        sibling=ET.fromstring(ET.tostring(root[0]))
        sibling.set(feed_urls.XML_BASE,'other/')
        root.append(sibling)
        items=dashboard.load_feed(URL,lambda _:ET.tostring(root))
        for item,folder in zip(items,('articles/','other/')):
            self.assertEqual(item['url'],ROOT+folder+'one')
            self.assertEqual(dashboard.item_images(item),[ROOT+folder+'one.png',ROOT+folder+'two.png'])
            self.assertTrue(item['body'].startswith('<!-- <img src="one.png"> -->'))
            self.assertIn('&lt;img src="one.png"&gt;',item['body'])
            self.assertTrue(item['body'].endswith('<img src="unfinished'))

    def test_nested_relative_xml_bases_share_the_snapshot_expansion_budget(self):
        payload=feed(kind='xhtml',body='<section xml:base="more/"><p xml:base="../again/">Own complete text</p></section>')
        with mock.patch.object(feed_urls,'MAX_URI_EXPANSION_BYTES',100),self.assertRaisesRegex(ValueError,'URI expansion'):
            load(payload)

    def test_expansion_failure_leaves_the_last_complete_cached_snapshot_and_flags(self):
        source={'id':'own','title':'Own feed','type':'rss','url':URL}
        with closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection,'own',[{'title':'Last complete item','url':'https://fixture.invalid/old','body':'OWN_OLD_END'}],30)
            item=dashboard.cached_items(connection,'own')[0]
            for flag in ('read','saved','hidden'):dashboard.set_item_flag(connection,'own',item,flag,True)
            before=connection.execute('SELECT * FROM items').fetchall()
            with requests(response(feed(),url=URL)),mock.patch.object(feed_urls,'MAX_URI_EXPANSION_BYTES',10), \
                 self.assertRaisesRegex(ValueError,'URI expansion'):
                dashboard.refresh_source(source)
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)

    def test_summary_base_and_atom_identifiers_remain_independent(self):
        root=ET.fromstring(feed(body='<a href="docs">Complete summary</a>'))
        entry=root[0];entry.find(rss_sources.ATOM+'content').tag=rss_sources.ATOM+'summary'
        ET.SubElement(entry,rss_sources.ATOM+'id').text='../not-the-article'
        item=load(ET.tostring(root))
        self.assertEqual(item['url'],ROOT+'articles/one')
        self.assertEqual(dashboard.html_links(item['body']),(ROOT+'articles/docs',))
        self.assertNotIn('id',item)

    def test_rss_404_fallback_resolves_against_final_atom_uri_without_primary_validators(self):
        source={'id':'own','title':'Own feed','type':'rss','url':'https://fxtwitter.com/example/feed.xml'}
        with requests() as opener:
            opener.open.side_effect=[urllib.error.HTTPError(source['url'],404,'fixture',{},None),
                response(feed(base=None,entry_base=None,body='<img src="chart.png"/>'),url=FINAL,ETag='"alternate"')]
            update=dashboard.refresh_source(source)
        self.assertEqual(opener.open.call_count,2)
        self.assertEqual(update.items[0]['url'],'https://fixture.invalid/archive/one')
        self.assertEqual(dashboard.item_images(update.items[0]),['https://fixture.invalid/archive/chart.png'])
        self.assertEqual((update.request_key,update.etag,update.last_modified),('','',''))

    def test_close_during_relative_html_work_does_not_admit_partial_media(self):
        payload=feed(body='<a href="one">OWN</a><img src="chart.png"/>'*400)
        calls=[];original=feed_urls.web_uri
        with closing(source_transport.SourceTransport()) as owner:
            def resolve(base,value):
                calls.append(True)
                if len(calls)==10:owner.close()
                return original(base,value)
            with owner.activate(),mock.patch.object(feed_urls,'web_uri',resolve),self.assertRaises(source_transport.SourceCancelled):
                load(payload)
        self.assertLessEqual(len(calls),65)
        self.assertEqual(dashboard.html_details.cache_stats()['entries'],0)

    def test_redirect_metadata_uses_final_document_uri_and_does_not_reuse_validators(self):
        current={'id':'own','title':'Own feed','type':'rss','url':URL}
        with requests(response(feed(base=None,entry_base=None,body='<img src="chart.png"/>'),url=FINAL,ETag='"wrong-origin"')):
            update=dashboard.refresh_source(current)
        self.assertEqual(update.items[0]['url'],'https://fixture.invalid/archive/one')
        self.assertEqual(dashboard.item_images(update.items[0]),['https://fixture.invalid/archive/chart.png'])
        self.assertEqual((update.request_key,update.etag),('',''))

    def test_refresh_keeps_two_argument_source_injection_and_plain_fetch_callbacks(self):
        source={'id':'own','title':'Own feed','type':'rss','url':URL}
        def injected(source,fetch=None):
            return [{'title':'Own injected item','url':'https://fixture.invalid/one'}]
        with mock.patch.object(dashboard,'source_items',injected):
            self.assertEqual(dashboard.refresh_source(source).items[0]['title'],'Own injected item')
        callback=mock.Mock(return_value=feed(base=None,entry_base=None))
        self.assertEqual(dashboard.load_feed(URL,callback)[0]['url'],'https://fixture.invalid/feeds/one')

    def test_http_metadata_publishes_only_a_safe_bounded_final_uri_after_success(self):
        for returned,expected in ((FINAL,FINAL),(URL,None),('https://fixture.invalid/'+'x'*3000,'')):
            metadata={}
            with requests(response(b'complete',url=returned)):
                self.assertEqual(dashboard.fetch_url(URL,response_metadata=metadata),b'complete')
            self.assertEqual(metadata.get('response_url'),expected)
        metadata={}
        with requests(response(b'x'*11,url=FINAL)),self.assertRaises(ValueError):
            dashboard.fetch_url(URL,max_bytes=10,response_metadata=metadata)
        self.assertEqual(metadata,{})

    def test_source_worker_protocol_accepts_final_uri_but_rejects_untrusted_extra_metadata(self):
        metadata={**META,'reusable':'','etag':'','response_url':FINAL}
        with closing(source_transport.SourceTransport()) as owner, mock.patch.object(owner.processes,'run',return_value=result(metadata=metadata)):
            received={};owner.fetch(URL,response_metadata=received)
            self.assertEqual(received,metadata)
        for value in ('file:///private/secret','https://user:secret@fixture.invalid/path',FINAL+'\nsecret','X'*2049):
            with self.subTest(value=value[:25]),closing(source_transport.SourceTransport()) as owner, \
                 mock.patch.object(owner.processes,'run',return_value=result(metadata={**metadata,'response_url':value})),self.assertRaises(ValueError):
                owner.fetch(URL,response_metadata={})
        for field,value in (('reusable','1'),('etag','"wrong-origin"'),('last_modified','Thu, 15 Oct 2026 12:00:00 GMT')):
            with self.subTest(field=field),closing(source_transport.SourceTransport()) as owner, \
                 mock.patch.object(owner.processes,'run',return_value=result(metadata={**metadata,field:value})),self.assertRaises(ValueError):
                owner.fetch(URL,response_metadata={})


if __name__=='__main__':unittest.main()
