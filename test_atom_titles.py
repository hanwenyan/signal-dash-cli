"""Readable Atom headlines must preserve legacy flags and selection identity."""
import contextlib
import gc
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import weakref

import dashboard
import rss_sources
from item_store import BodyStore
from test_dashboard import TerminalHarness


SOURCE = {'id': 'releases', 'title': 'Releases', 'type': 'rss', 'url': 'https://fixture.invalid/releases.atom'}
DAY = '2026-10-15T12:00:00Z'
XHTML = 'http://www.w3.org/1999/xhtml'
XHTML_TITLE = f'<title type="xhtml"><div xmlns="{XHTML}">Model <em>Next</em> &amp; tools</div></title>'
HTML_TITLE = '<title type="html">&lt;b&gt;Model Next&lt;/b&gt; &amp;amp; tools</title>'


def feed(titles):
    return ('<feed xmlns="http://www.w3.org/2005/Atom">'+''.join(
        '<entry>'+title+f'<link href="https://fixture.invalid/post/{index}"/>'
        f'<published>{DAY}</published><content type="html">&lt;p&gt;OWN_BODY_{index}_END&lt;/p&gt;</content></entry>'
        for index,title in enumerate(titles))+'</feed>').encode()


def load(titles):
    return dashboard.load_feed(SOURCE['url'], lambda _: feed(titles))


def previous(index, title):
    return {'title':title, 'body':f'<p>OWN_BODY_{index}_END</p>',
            'url':f'https://fixture.invalid/post/{index}', 'published':DAY,
            '_kind':'feed', 'source':SOURCE['url'], 'video':''}


class AtomTitleTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_xhtml_and_html_titles_display_readable_words_not_untitled_or_markup(self):
        for construct,legacy in ((XHTML_TITLE,'Untitled'),(HTML_TITLE,'<b>Model Next</b> &amp; tools')):
            with self.subTest(construct=construct):
                item=load([construct])[0]
                self.assertEqual(item['title'],'Model Next & tools')
                self.assertEqual(item['body'],'<p>OWN_BODY_0_END</p>')
                self.assertEqual(dashboard.item_id(SOURCE['id'],item),
                                 dashboard.item_id(SOURCE['id'],previous(0,legacy)))

    def test_namespace_prefix_does_not_change_headline_identity_or_fingerprint(self):
        prefixed = f'<title type="xhtml"><h:div xmlns:h="{XHTML}">Model <h:em>Next</h:em> &amp; tools</h:div></title>'
        first,second=load([XHTML_TITLE]),load([prefixed])
        self.assertEqual(first,second)
        self.assertEqual(first[0]['title'],'Model Next & tools')
        self.assertEqual(rss_sources.snapshot_digest('fixture',first),rss_sources.snapshot_digest('fixture',second))

    def test_plain_titles_keep_literal_characters_without_an_identity_override(self):
        item=load(['<title>Model &amp; tools &lt;next&gt;</title>'])[0]
        self.assertEqual(item['title'],'Model & tools <next>')
        self.assertNotIn('_feed_title_key',item)
        self.assertEqual(item,previous(0,'Model & tools <next>'))

    def test_empty_and_image_only_titles_stay_untitled_without_asset_requests(self):
        for construct in ('<title/>',f'<title type="xhtml"><div xmlns="{XHTML}"/></title>',
                          f'<title type="xhtml"><div xmlns="{XHTML}"><img src="https://fixture.invalid/title.png"/></div></title>'):
            with self.subTest(construct=construct), \
                 mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('extra request')), \
                 mock.patch.object(dashboard,'materialize_image',side_effect=AssertionError('asset request')):
                item=load([construct])[0]
                self.assertEqual(item['title'],'Untitled')
                self.assertEqual(dashboard.item_images(item),[])

    def test_title_script_and_style_text_is_not_displayed_or_used_as_signal(self):
        for construct in (
            '<title type="html">&lt;script&gt;HIDDEN_NOISE&lt;/script&gt;Useful &lt;style&gt;HIDDEN_CSS&lt;/style&gt;workflow</title>',
            f'<title type="xhtml"><div xmlns="{XHTML}"><script>HIDDEN_NOISE</script>Useful <style>HIDDEN_CSS</style>workflow</div></title>'):
            with self.subTest(construct=construct):
                item=load([construct])[0]
                self.assertEqual(item['title'],'Useful workflow')
                self.assertEqual(dashboard.item_images(item),[])
                self.assertEqual(dashboard.search_items([item],'hidden_noise'),[])

    def test_literal_markup_in_an_html_title_is_text_not_a_media_reference(self):
        construct = '<title type="html">Example &amp;lt;img src="https://fixture.invalid/code.png"/&amp;gt;</title>'
        item=load([construct])[0]
        self.assertEqual(item['title'],'Example <img src="https://fixture.invalid/code.png"/>')
        self.assertEqual(dashboard.item_images(item),[])

    def test_whitespace_normalization_preserves_the_exact_old_raw_title_for_identity(self):
        construct='<title type="html">  Model\n&lt;em&gt; Next&lt;/em&gt;\tlaunch  </title>'
        item=load([construct])[0]
        self.assertEqual(item['title'],'Model Next launch')
        self.assertEqual(dashboard.item_id(SOURCE['id'],item),
                         dashboard.item_id(SOURCE['id'],previous(0,'Model\n<em> Next</em>\tlaunch')))

    def test_rss_titles_and_ignored_atom_extension_titles_keep_existing_precedence(self):
        payload=('<rss xmlns:a="http://www.w3.org/2005/Atom"><channel><item><title>RSS &amp; title</title>'
                 '<a:title type="xhtml"><div>Invalid ignored extension</div></a:title>'
                 '<description>OWN_BODY_END</description></item></channel></rss>').encode()
        item=rss_sources.parse_feed(payload)[0]
        self.assertEqual(item['title'],'RSS & title')
        self.assertNotIn('_feed_title_key',item)

    def test_invalid_xhtml_title_rejects_instead_of_certifying_a_partial_headline(self):
        for inner in ('<div>Wrong namespace</div>',f'Old prefix<div xmlns="{XHTML}">Rest</div>',
                      f'<div xmlns="{XHTML}"/><div xmlns="{XHTML}"/>'):
            with self.subTest(inner=inner),self.assertRaisesRegex(ValueError,'Atom XHTML.*keeping cached'):
                load(['<title type="xhtml">'+inner+'</title>'])

    def test_many_distinct_titles_and_bodies_never_borrow_the_neighbor(self):
        titles=[f'<title type="xhtml"><div xmlns="{XHTML}">Release <b>{index}</b></div></title>' for index in range(120)]
        items=load(titles)
        self.assertEqual([item['title'] for item in items],[f'Release {index}' for index in range(120)])
        self.assertEqual([item['body'] for item in items],[f'<p>OWN_BODY_{index}_END</p>' for index in range(120)])
        self.assertEqual(len({dashboard.item_id(SOURCE['id'],item) for item in items}),120)

    def test_display_title_is_used_for_search_and_filtering(self):
        item=load([XHTML_TITLE])[0]
        self.assertEqual(dashboard.search_items([item],'model next tools'),[item])
        self.assertIn('model next',dashboard.filter_reason({'exclude_title_terms':json.dumps(['model next'])},item))

    def test_block_boundaries_are_spaces_but_inline_word_boundaries_are_not_invented(self):
        title=f'<title type="xhtml"><div xmlns="{XHTML}"><p>First</p><p>Second<br/>line</p><p><em>Next</em>gen</p></div></title>'
        self.assertEqual(load([title])[0]['title'],'First Second line Nextgen')

    def test_title_parsers_are_not_retained_after_a_complete_snapshot(self):
        references=[]
        original=rss_sources._TitleText.__init__
        def initialize(parser):
            original(parser)
            references.append(weakref.ref(parser))
        with mock.patch.object(rss_sources._TitleText,'__init__',initialize):
            items=load([HTML_TITLE]*50)
        gc.collect()
        self.assertEqual(len(items),50)
        self.assertEqual(len(references),50)
        self.assertTrue(all(reference() is None for reference in references))

    def test_identity_override_is_feed_only_and_does_not_change_explicit_note_identity(self):
        for kind in ('local','gmail','release-note'):
            item={'title':'Display','url':'https://fixture.invalid/post','_kind':kind,'id':'note-id'}
            self.assertEqual(dashboard.item_id('fixture',item),
                             dashboard.item_id('fixture',{**item,'_feed_title_key':'Legacy'}))
        for value in (None,False,7,[]):
            item={'title':'Display','url':'https://fixture.invalid/post','_kind':'feed'}
            self.assertEqual(dashboard.item_id('fixture',item),
                             dashboard.item_id('fixture',{**item,'_feed_title_key':value}))


class AtomTitleCacheTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_paged_filters_use_the_display_headline_not_the_legacy_identity_key(self):
        for term,visible in (('model next',0),('<b>',1)):
            source={**SOURCE,'exclude_title_terms':json.dumps([term])}
            with self.subTest(term=term),contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                dashboard.cache_items(connection,source['id'],load([HTML_TITLE]))
                with contextlib.closing(BodyStore(connection)) as bodies, \
                     contextlib.closing(dashboard.make_queue_store(connection,[source],bodies)) as store:
                    self.assertEqual(len(store.rows(source_id=source['id'])),visible)
                    raw=store.rows(source_id=source['id'],raw=True)
                    self.assertEqual(len(raw),1)
                    self.assertEqual(raw[0]['title'],'Model Next & tools')
                    self.assertEqual(bodies.cache_stats()['misses'],0)

    def test_restart_reparse_updates_headlines_not_ids_flags_body_or_row_count(self):
        source=dict(SOURCE)
        titles=[XHTML_TITLE,HTML_TITLE,'<title>Unchanged</title>']
        old=[previous(0,'Untitled'),previous(1,'<b>Model Next</b> &amp; tools'),previous(2,'Unchanged')]
        with mock.patch.object(rss_sources,'PARSER_VERSION','3'):
            old_key=dashboard.source_request_key(source)
        self.assertNotEqual(old_key,dashboard.source_request_key(source))
        old_update=dashboard.SourceRefresh(old,old_key,'"old"','',old_key,
            rss_sources.snapshot_digest(old_key+':True',old))
        def fetch(url,*,response_metadata,**kwargs):
            response_metadata.update(etag='"new"',reusable='1')
            return feed(titles)
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection,source['id'],old,30,http_state=old_update)
            for index,flag in enumerate(('read','saved','hidden')):
                dashboard.set_item_flag(connection,source['id'],old[index],flag,True)
            before=connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY position').fetchall()
            selected=dashboard.cached_items(connection,source['id'])[1]
            dashboard.load_source_state(connection,source)
            state={name:source.get('_'+name,'') for name in dashboard.HTTP_STATE_FIELDS}
            with mock.patch.object(dashboard,'fetch_url',side_effect=fetch) as request:
                update=dashboard.refresh_prepared_source(source,state)
            self.assertEqual(request.call_args.kwargs['headers'],{})
            self.assertTrue(dashboard.commit_source_refresh(connection,source,update))
            after=connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY position').fetchall()
            self.assertEqual(after,before)
            data=[json.loads(row[0]) for row in connection.execute('SELECT data FROM items ORDER BY position')]
            self.assertEqual([item['title'] for item in data],['Model Next & tools','Model Next & tools','Unchanged'])
            self.assertEqual([item['body'] for item in data],[row['body'] for row in old])
            with contextlib.closing(BodyStore(connection)) as bodies, \
                 contextlib.closing(dashboard.make_queue_store(connection,[source],bodies)) as store:
                rows=store.rows(source_id=source['id'],raw=True)
                self.assertEqual(dashboard.selected_item_index(rows,selected),1)
                self.assertEqual(rows[1]['title'],'Model Next & tools')
                self.assertEqual(bodies.cache_stats()['misses'],0)
            dashboard.load_source_state(connection,source)
            state={name:source.get('_'+name,'') for name in dashboard.HTTP_STATE_FIELDS}
            with mock.patch.object(dashboard,'fetch_url',side_effect=fetch):
                unchanged=dashboard.refresh_source(source,state)
            self.assertIsNone(unchanged.items)
            self.assertEqual(unchanged.feed_digest,update.feed_digest)

    def test_invalid_title_refresh_keeps_previous_content_flags_and_http_binding(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            item=previous(0,'Existing')
            dashboard.cache_items(connection,SOURCE['id'],[item])
            dashboard.set_item_flag(connection,SOURCE['id'],item,'saved',True)
            before=connection.execute('SELECT * FROM items').fetchall()
            state=connection.execute('SELECT request_key,etag,feed_digest,content_at FROM source_state').fetchone()
            invalid=feed(['<title type="xhtml"><div>Old prefix</div></title>'])
            with mock.patch.object(dashboard,'fetch_url',return_value=invalid):
                report=dashboard.refresh_once(connection,[dict(SOURCE)],timeout_seconds=3)
            self.assertEqual((report['failed'],report['updated']),(1,0))
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)
            self.assertEqual(connection.execute('SELECT request_key,etag,feed_digest,content_at FROM source_state').fetchone(),state)

    def test_owned_terminal_refresh_keeps_selected_post_body_and_saved_state(self):
        old=[previous(0,'Untitled'),previous(1,'<b>Model Next</b> &amp; tools'),previous(2,'Unchanged')]
        payload=feed([XHTML_TITLE,HTML_TITLE,'<title>Unchanged</title>'])
        with tempfile.TemporaryDirectory(prefix='signal-dash-title-') as directory:
            root=Path(directory)
            cache,config=root/'cache.sqlite3',root/'fixture.toml'
            config.write_text('[[sources]]\nid="releases"\ntitle="Releases"\ntype="rss"\nurl="'+SOURCE['url']+'"\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection,SOURCE['id'],old,30)
                dashboard.set_item_flag(connection,SOURCE['id'],old[1],'read',True)
                dashboard.set_item_flag(connection,SOURCE['id'],old[1],'saved',True)
                dashboard.set_item_flag(connection,SOURCE['id'],old[2],'hidden',True)
            bootstrap=f'''
import json
import dashboard
workers,stats=[],{{}}
original_init,original_draw=dashboard.BackgroundWorker.__init__,dashboard.draw
original_schedule=dashboard.RefreshSchedule
def schedule(*args,**kwargs):
    result=original_schedule(*args,**kwargs)
    result.next_due=dict.fromkeys(result.next_due,float('inf'))
    return result
def initialize(self,*args,**kwargs):
    original_init(self,*args,**kwargs)
    workers.append(self)
def draw(*args,**kwargs):
    result=original_draw(*args,**kwargs)
    if args[3]:
        item=args[3][args[4]]
        if item.get('url')=='https://fixture.invalid/post/1':
            if item['title']!='Model Next & tools':
                stats['before']=item['_item_id']
            elif 'after' not in stats:
                height,width=args[0].getmaxyx()
                cells=b'\\n'.join(args[0].instr(row,0,width-1) for row in range(height))
                if b'OWN_BODY_1_END' in cells:
                    stats.update(after=item['_item_id'],body_visible=True,focus=args[7])
                    print('TITLE_UPGRADE_READY',flush=True)
    return result
dashboard.BackgroundWorker.__init__=initialize
dashboard.draw=draw
dashboard.RefreshSchedule=schedule
def fetch(*args,response_metadata=None,**kwargs):
    if response_metadata is not None:
        response_metadata.update(etag='"new"',reusable='1')
    return {payload!r}
dashboard.fetch_url=fetch
dashboard.main()
for worker in workers:
    for thread in worker.threads:
        thread.join(2)
stats['workers_closed']=all(worker.closed and not worker.pending and not any(thread.is_alive() for thread in worker.threads) for worker in workers)
print('TITLE_UPGRADE_METRICS='+json.dumps(stats),flush=True)
'''
            compile(bootstrap,'<title-upgrade-probe>','exec')
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'SOURCES')
                terminal.select_source(SOURCE['id'])
                terminal.read_until(b'OWN_BODY_0_END')
                terminal.write(b'\t\x1b[B')
                terminal.read_until(b'OWN_BODY_1_END')
                terminal.write(b'r')
                terminal.read_until(b'TITLE_UPGRADE_READY')
                terminal.write(b'q')
                terminal.read_until(b'TITLE_UPGRADE_METRICS=')
                self.assertEqual(terminal.wait(),0)
                self.assertNotIn(b'ResourceWarning',terminal.output)
                stats=json.loads(terminal.output.split(b'TITLE_UPGRADE_METRICS=',1)[1].splitlines()[0])
            self.assertEqual(stats['before'],stats['after'])
            self.assertTrue(stats['body_visible'])
            self.assertTrue(stats['workers_closed'])
            self.assertEqual(stats['focus'],'items')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone()[0],3)
                self.assertEqual(connection.execute('SELECT read,saved,hidden FROM items WHERE item_id=?',(stats['after'],)).fetchone(),(1,1,0))
                hidden_id=dashboard.item_id(SOURCE['id'],old[2])
                self.assertEqual(connection.execute('SELECT hidden FROM items WHERE item_id=?',(hidden_id,)).fetchone(),(1,))


if __name__=='__main__':
    unittest.main()
