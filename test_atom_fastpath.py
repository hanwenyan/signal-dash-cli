"""A conservative Atom HTML probe must never hide a required URI rewrite."""
from contextlib import closing
import random
import unittest
from unittest import mock

import dashboard
import feed_urls
import rss_sources
import source_transport
from test_atom_urls import feed,load,ROOT


def unconditional(value):
    budget=feed_urls.RewriteBudget()
    parser=feed_urls._HTMLReferences(value,ROOT,rss_sources.image_url,None,budget)
    parser.feed(value);parser.close()
    parts=[];start=0
    for begin,end,replacement in parser.edits:
        parts.extend((value[start:begin],replacement));start=end
    parts.append(value[start:])
    return ''.join(parts),parser.original_video,budget.remaining


class AtomFastPathTests(unittest.TestCase):
    def tearDown(self):dashboard.clear_content_caches()

    def test_absolute_fields_and_data_uris_do_not_construct_another_html_parser(self):
        for body in ('<A HREF="https://example.invalid/a">Own &amp; complete</A><IMG SRC=HTTPS://images.invalid/a.png>',
                     '<img src="data:image/png;base64,'+'A'*200000+'">',
                     '<a href="mailto:own@example.invalid">Email</a>',
                     '<p>Own complete plain text, without link attributes.</p>'):
            with self.subTest(body=body[:60]),mock.patch.object(feed_urls,'_HTMLReferences',side_effect=AssertionError('unneeded HTML pass')):
                self.assertEqual(feed_urls.html_references(body,ROOT,rss_sources.image_url,None,feed_urls.RewriteBudget())[0],body)

    def test_relative_entity_and_protocol_relative_fields_use_the_real_tokenizer(self):
        for body in ('<img src="chart.png">','<A HrEf=../docs>Own link</A>',
                     '<img src="//images.invalid/chart.png">','<img src="&#x2f;chart.png">',
                     '<img src="h&#116;tps://images.invalid/chart.png">'):
            expected=unconditional(body)
            with self.subTest(body=body),mock.patch.object(feed_urls,'_HTMLReferences',wraps=feed_urls._HTMLReferences) as parser:
                budget=feed_urls.RewriteBudget()
                actual=feed_urls.html_references(body,ROOT,rss_sources.image_url,None,budget)
                self.assertEqual((actual[0],budget.remaining),(expected[0],expected[2]))
                parser.assert_called_once()

    def test_generated_markup_matches_the_unconditional_tokenizer(self):
        rng=random.Random(16)
        values=('one','../chart.png','//images.invalid/one','https://images.invalid/one','https&colon;//images.invalid/one',
                '&#47;chart.png','https://v.redd.it/old','//v.redd.it/new','',':',' data:example','urn:example:own')
        separators=(' ','\t','\n','\r','\f','\v','\u00a0')
        indicators=('=',' = ','==','===',' =\n','\t=\t')
        for number in range(900):
            tag=rng.choice(('a','A','img','IMG','other'))
            name=rng.choice(('href','HREF','src','sRc','data-src','hrefx'))
            value=rng.choice(values);quote=rng.choice(('"',"'",''))
            body='<'+tag+rng.choice(separators)+name+rng.choice(indicators)+quote+value+quote+rng.choice(('>','/>','>own</'+tag+'>'))
            body=rng.choice(('', '<!-- '+body+' -->','<script>'+body+'</script>'))+body
            expected=unconditional(body);budget=feed_urls.RewriteBudget()
            actual=feed_urls.html_references(body,ROOT,rss_sources.image_url,None,budget)
            with self.subTest(number=number,body=body):
                self.assertEqual((actual[0],budget.remaining),(expected[0],expected[2]))
                if actual[0]!=body:self.assertEqual(actual[1],expected[1])

    def test_chunk_edges_and_uncertain_long_attributes_fall_back_safely(self):
        bodies=['x'*length+' <img src="one.png">' for length in range(25,41)]
        bodies+=['<img src'+' '*600+'="one.png">','<a href="'+'s'*600+':example">Own text</a>']
        with mock.patch.object(feed_urls,'_PROBE_CHARS',32),mock.patch.object(feed_urls,'_PROBE_ATTRIBUTE_CHARS',64):
            for body in bodies:
                self.assertEqual(feed_urls.html_references(body,ROOT,rss_sources.image_url,None,feed_urls.RewriteBudget())[0],unconditional(body)[0])

    def test_large_absolute_only_probe_is_cooperatively_cancellable(self):
        checks=[]
        def check():
            checks.append(True)
            if len(checks)==4:raise source_transport.SourceCancelled('owned cancel')
        with mock.patch.object(feed_urls,'_HTMLReferences',side_effect=AssertionError('unneeded HTML pass')),self.assertRaises(source_transport.SourceCancelled):
            feed_urls.html_references('Own complete prose '*100000,ROOT,rss_sources.image_url,check,feed_urls.RewriteBudget())
        self.assertEqual(len(checks),4)

    def test_fast_path_preserves_complete_item_fields_video_identity_and_receipts(self):
        payload=feed(body='<p>OWN_COMPLETE_END</p><a href="https://v.redd.it/own">Own video</a>'
            '<img src="https://images.invalid/chart.png">')
        with mock.patch.object(feed_urls,'_needs_html_rewrite',return_value=True):expected=load(payload)
        actual=load(payload)
        self.assertEqual(actual,expected)
        self.assertEqual(actual['video'],'https://v.redd.it/own')
        self.assertNotIn('_feed_video_key',actual)
        with closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection,'own',[expected],30)
            item=dashboard.cached_items(connection,'own')[0]
            for flag in ('read','saved','hidden'):dashboard.set_item_flag(connection,'own',item,flag,True)
            dashboard.cache_items(connection,'own',[actual],30)
            self.assertEqual(connection.execute('SELECT read,saved,hidden FROM items').fetchall(),[(1,1,1)])


if __name__=='__main__':unittest.main()
