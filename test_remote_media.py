"""Remote markup cannot grant local-file media access or waste preview slots."""
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import item_content
import dashboard
from item_store import BodyReference,BodyStore
import queue_store
import rss_sources
from test_dashboard import TerminalHarness


def feed(body):
    return ('<rss><channel><item><title>Remote entry</title><link>https://fixture.invalid/post</link>'
            '<description><![CDATA['+body+']]></description></item></channel></rss>').encode()


def seed_legacy(connection,image):
    """Simulate a summary written before the remote-body admission boundary."""
    item={'title':'Owned legacy entry','url':'https://fixture.invalid/post','_kind':'feed',
          'body':'<p>OWN_INVALID_CONTEXT</p><img src="'+image+'">','published':'2026-10-15'}
    neighbor={'title':'Owned neighbor','url':'https://fixture.invalid/neighbor','_kind':'feed',
              'body':'OWN_NEIGHBOR_CONTEXT','published':'2026-10-15'}
    hidden={'title':'Owned hidden','url':'https://fixture.invalid/hidden','_kind':'feed',
            'body':'OWN_HIDDEN_CONTEXT','published':'2026-10-15'}
    dashboard.cache_items(connection,'owned',[item,neighbor,hidden])
    for flag,row in (('read',item),('saved',item),('hidden',hidden)):
        dashboard.set_item_flag(connection,'owned',row,flag,True)
    identity=dashboard.item_id('owned',item)
    raw={**item,'image':image,'images':json.dumps([image]),'video':''}
    summary=json.loads(dashboard.item_summary(item))
    summary.update(image=image,images=json.dumps([image]))
    encoded=json.dumps(summary)
    projection=queue_store.projection(encoded,dashboard.timestamp_seconds)
    with connection:
        connection.execute('UPDATE items SET data=? WHERE source_id=? AND item_id=?',
                           (json.dumps(raw),'owned',identity))
        connection.execute('UPDATE items SET summary=?,summary_version=?,'+
                           ','.join(name+'=?' for name in queue_store.PROJECTION_NAMES)+
                           ' WHERE source_id=? AND item_id=?',
                           (encoded,dashboard.ITEM_SUMMARY_VERSION,*projection,'owned',identity))
    return identity


class RemoteMediaTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_remote_file_image_never_enters_automatic_prefetch(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-owned-media-') as directory:
            owned=Path(directory)/'owned-private-image.png'
            owned.write_bytes(b'OWNED_FIXTURE_NOT_USER_DATA')
            with mock.patch.object(dashboard,'materialize_image',side_effect=AssertionError('unexpected preview')):
                rows=dashboard.load_feed('https://fixture.invalid/feed',lambda _:feed('<img src="'+owned.as_uri()+'">'))
            self.assertEqual(dashboard.image_prefetch_urls(rows,0,set(),3),[])

    def test_unsafe_body_candidates_do_not_take_preview_slots_or_create_posters(self):
        values=('file:///private/owned.png','/private/owned.png','relative.png','../owned.png',
                'C:\\owned.png','//fixture.invalid/owned.png','data:image/png;base64,AAAA',
                'javascript:alert(1)','ftp://fixture.invalid/a.png','poster:https://fixture.invalid/video',
                'https://user:secret@fixture.invalid/a.png','https://fixture.invalid:bad/a.png',
                'https://[invalid/a.png','https://fixture.invalid/has space.png',
                'https://fixture.invalid/a&#10;b.png','https://fixture.invalid/a\x9bb.png',
                'https://fixture.invalid/'+'x'*8192)
        for value in values:
            with self.subTest(value=value[:100]):
                rows=dashboard.load_feed('https://fixture.invalid/feed',lambda _:feed('<img src="'+value+'">'))
                self.assertEqual(dashboard.item_images(rows[0]),[])
                self.assertFalse(rows[0].get('video'))
                self.assertEqual(dashboard.image_prefetch_urls(rows,0,set(),3),[])

    def test_atom_html_and_xhtml_bodies_use_the_same_remote_policy(self):
        for content in ('<content type="html">&lt;img src="file:///private/owned.png"&gt;OWN_CONTEXT</content>',
                        '<content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">'
                        '<img src="file:///private/owned.png"/>OWN_CONTEXT</div></content>'):
            payload=('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Own</title>'
                     '<link href="https://fixture.invalid/post"/>'+content+'</entry></feed>').encode()
            with self.subTest(content=content):
                row=dashboard.load_feed('https://fixture.invalid/feed',lambda _:payload)[0]
                self.assertEqual(dashboard.item_images(row),[])
                self.assertIn('OWN_CONTEXT',row['body'])

    def test_valid_http_gallery_and_complete_body_keep_their_identity_and_order(self):
        urls=['https://fixture.invalid/one.png?a=1&b=2','http://fixture.invalid/two.jpg']
        body='<p>OWN_BEGIN</p><img src="'+urls[0]+'"><img src="'+urls[1]+'"><p>OWN_END</p>'
        row=dashboard.load_feed('https://fixture.invalid/feed',lambda _:feed(body))[0]
        self.assertEqual(dashboard.item_images(row),urls)
        self.assertEqual(row['body'],body)
        expected={'title':'Remote entry','url':'https://fixture.invalid/post','video':''}
        self.assertEqual(dashboard.item_id('owned',row),dashboard.item_id('owned',expected))

    def test_safe_attachment_is_used_when_all_body_images_are_invalid(self):
        payload=feed('<img src="file:///private/owned.png">').replace(
            b'</item>',b'<enclosure type="image/png" url="https://fixture.invalid/own.png"/></item>')
        row=dashboard.load_feed('https://fixture.invalid/feed',lambda _:payload)[0]
        self.assertEqual(dashboard.item_images(row),['https://fixture.invalid/own.png'])

    def test_all_remote_item_kinds_sanitize_derived_fields_and_keep_body(self):
        for kind in ('feed','model','release-note','filing','gmail','future-provider-kind',True,{},['local']):
            with self.subTest(kind=kind):
                row={'_kind':kind,'title':'Own entry','url':'https://fixture.invalid/post',
                     'image':'file:///private/owned.png','images':json.dumps(['relative.png']),
                     'video':'file:///private/owned.mp4','body':'<p>OWN_BODY</p><img src="file:///private/owned.png">'}
                original=row['body']
                dashboard.enrich_media(row)
                self.assertEqual(row['body'],original)
                self.assertFalse(row.get('image'))
                self.assertFalse(row.get('images'))
                self.assertFalse(row['video'])

    def test_legacy_remote_fields_are_filtered_without_loading_the_body(self):
        invalid={'_kind':'feed','image':'file:///private/owned.png','images':json.dumps([
            '/private/owned.png','https://fixture.invalid/allowed.png','poster:file:///private/owned.mp4'])}
        with mock.patch.object(item_content,'html_images',side_effect=AssertionError('body extraction')):
            self.assertEqual(dashboard.item_images(invalid),['https://fixture.invalid/allowed.png'])
            self.assertEqual(dashboard.current_media_url(invalid),'https://fixture.invalid/allowed.png')

    def test_only_matching_safe_synthetic_video_posters_are_admitted(self):
        video='https://v.redd.it/owned'
        for value,expected in (('poster:'+video,['poster:'+video]),
                               ('poster:https://fixture.invalid/other',[]),
                               ('poster:file:///private/owned.mp4',[])):
            row={'_kind':'feed','video':video,'image':value}
            self.assertEqual(dashboard.item_images(row),expected)
        row=dashboard.load_feed('https://fixture.invalid/feed',lambda _:feed('<a href="'+video+'">video</a>'))[0]
        self.assertEqual((row['video'],dashboard.current_media_url(row)),(video,'poster:'+video))
        invalid=dashboard.load_feed('https://fixture.invalid/feed',lambda _:feed('<a href="file://v.redd.it/owned">video</a>'))[0]
        self.assertFalse(invalid.get('video'))
        self.assertEqual(dashboard.item_images(invalid),[])

    def test_local_and_explicit_json_media_still_support_owned_files(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-owned-local-') as directory:
            root=Path(directory)
            owned=root/'own-image.bin'
            owned.write_bytes(b'OWNED_LOCAL_BYTES')
            for kind in ('local','json','',None):
                row={'_kind':kind,'image':owned.as_uri(),'video':'own-clip.mp4','body':'OWN_BODY'}
                dashboard.enrich_media(row)
                self.assertEqual((dashboard.current_media_url(row),row['video']),(owned.as_uri(),'own-clip.mp4'))
            def prepare(source,target,run):
                self.assertEqual(source.read_bytes(),b'OWNED_LOCAL_BYTES')
                target.write_bytes(b'OWNED_PREPARED_BYTES')
            with mock.patch.object(dashboard,'prepare_preview',side_effect=prepare), \
                 mock.patch.object(dashboard,'fetch_image_bytes',side_effect=AssertionError('local network')):
                path=dashboard.materialize_image(owned.as_uri(),root)
            self.assertEqual(Path(path).read_bytes(),b'OWNED_PREPARED_BYTES')

    def test_summary_does_not_retain_fields_removed_by_remote_sanitization(self):
        row={'_kind':'feed','title':'Own','body':'OWN_BODY','image':'file:///private/owned.png',
             'images':json.dumps(['/private/owned.png']),'url':'https://fixture.invalid/post'}
        summary=json.loads(dashboard.item_summary(row))
        self.assertNotIn('image',summary)
        self.assertNotIn('images',summary)

    def test_http_image_always_uses_http_without_probing_a_local_filename(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-http-route-') as directory:
            root=Path(directory)
            url='https://fixture.invalid/image.png'
            original=Path.open
            def guard(path,*args,**kwargs):
                if path==Path(url):
                    raise RuntimeError('HTTP URL was interpreted as a local filename')
                return original(path,*args,**kwargs)
            def prepare(source,target,run):
                self.assertEqual(source.read_bytes(),b'OWNED_HTTP_BYTES')
                target.write_bytes(b'OWNED_PREPARED_BYTES')
            with mock.patch.object(Path,'is_file',return_value=True) as probe, \
                 mock.patch.object(Path,'open',guard), \
                 mock.patch.object(dashboard,'fetch_image_bytes',return_value=b'OWNED_HTTP_BYTES') as fetch, \
                 mock.patch.object(dashboard,'prepare_preview',side_effect=prepare):
                path=dashboard.materialize_image(url,root)
            fetch.assert_called_once_with(url,None)
            probe.assert_not_called()
            self.assertEqual(Path(path).read_bytes(),b'OWNED_PREPARED_BYTES')

    def test_file_image_url_cannot_ignore_a_remote_authority(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-file-authority-') as directory:
            root=Path(directory)
            owned=root/'owned.png'
            owned.write_bytes(b'OWNED_BYTES')
            url='file://other-host'+owned.as_uri().split('file://',1)[1]
            with mock.patch.object(Path,'is_file',side_effect=AssertionError('local filename probe')), \
                 self.assertRaisesRegex(ValueError,'this computer'):
                dashboard.materialize_image(url,root)

    def test_legacy_paged_metadata_does_not_admit_local_files_or_read_bodies_or_mutate_flags(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-owned-cache-') as directory, \
             contextlib.closing(dashboard.open_cache(Path(directory)/'cache.sqlite3')) as connection:
            identity=seed_legacy(connection,'file:///private/owned.png')
            before=connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall()
            source={'id':'owned','type':'rss','title':'Owned source'}
            with contextlib.closing(BodyStore(connection)) as bodies, \
                 contextlib.closing(dashboard.make_queue_store(connection,[source],bodies)) as store, \
                 mock.patch.object(BodyReference,'load',side_effect=AssertionError('metadata read a body')):
                row=store.rows(source_id='owned')[0]
                self.assertEqual(row['_item_id'],identity)
                self.assertEqual(dashboard.item_images(row),[])
                self.assertEqual(dashboard.image_prefetch_urls([row],0,set(),3),[])
                self.assertEqual(bodies.cache_stats()['misses'],0)
            self.assertEqual(connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall(),before)

    def test_fresh_rss_import_repairs_derived_media_without_changing_ids_or_flags(self):
        source={'id':'owned','title':'Owned source','type':'rss','url':'https://fixture.invalid/feed'}
        with mock.patch.object(rss_sources,'PARSER_VERSION','4'):
            old_key=dashboard.source_request_key(source)
        self.assertNotEqual(dashboard.source_request_key(source),old_key)
        with mock.patch.object(dashboard.time,'time',return_value=1792022400), \
             contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            identity=seed_legacy(connection,'file:///private/owned.png')
            before=connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall()
            row=json.loads(connection.execute('SELECT data FROM items WHERE item_id=?',(identity,)).fetchone()[0])
            encoded=('<rss><channel><item><title>'+row['title']+'</title><link>'+row['url']+'</link>'
                     '<description><![CDATA['+row['body']+']]></description><pubDate>'+row['published']+
                     '</pubDate></item></channel></rss>').encode()
            with mock.patch.object(dashboard,'fetch_url',return_value=encoded), \
                 mock.patch.object(dashboard,'materialize_image',side_effect=AssertionError('preview during import')):
                update=dashboard.refresh_prepared_source(source,{'request_key':old_key,'etag':'"old"',
                    'cache_available':'1','content_at':str(dashboard.time.time())})
            dashboard.commit_source_refresh(connection,source,update)
            self.assertEqual(connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall(),before)
            stored=json.loads(connection.execute('SELECT data FROM items WHERE item_id=?',(identity,)).fetchone()[0])
            self.assertEqual(stored['body'],row['body'])
            self.assertNotIn('image',stored)
            self.assertNotIn('images',stored)
            self.assertEqual(connection.execute('SELECT queue_media FROM items WHERE item_id=?',(identity,)).fetchone()[0],0)


class RemoteMediaControllerTests(unittest.TestCase):
    def test_legacy_local_image_never_reaches_preview_workers_during_navigation(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-remote-media-ui-') as directory:
            root=Path(directory)
            config,cache,owned=root/'owned.toml',root/'cache.sqlite3',root/'owned-image.bin'
            owned.write_bytes(b'OWNED_DATA_MUST_NOT_BE_OPENED')
            config.write_text('[[sources]]\nid="owned"\ntitle="Owned source"\ntype="rss"\n'
                              'url="https://fixture.invalid/feed"\ngroup=""\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                identity=seed_legacy(connection,owned.as_uri())
            bootstrap='''
import dashboard,json
stats={'attempts':[],'seen':[]};workers=[]
initialize,submit,draw,schedule=dashboard.BackgroundWorker.__init__,dashboard.BackgroundWorker.submit,dashboard.draw,dashboard.RefreshSchedule
def worker(self,*args,**kwargs):
    initialize(self,*args,**kwargs)
    workers.append(self)
def denied(url,*args,**kwargs):
    stats['attempts'].append(url)
    raise AssertionError('remote feed reached preview worker')
def admission(self,key,*args,**kwargs):
    if key[0]=='image':
        stats.setdefault('image_submissions',[]).append(key[1])
    return submit(self,key,*args,**kwargs)
def no_due(*args,**kwargs):
    result=schedule(*args,**kwargs)
    result.next_due=dict.fromkeys(result.next_due,float('inf'))
    return result
def frame(*args,**kwargs):
    result=draw(*args,**kwargs)
    if args[3]:
        title=args[3][args[4]]['title']
        if title not in stats['seen']:
            stats['seen'].append(title)
        if title=='Owned legacy entry' and 'Owned neighbor' in stats['seen'] and not stats.get('returned'):
            stats['returned']=True
            print('OWN_RETURNED_SAFE_READY',flush=True)
    return result
dashboard.BackgroundWorker.__init__=worker
dashboard.BackgroundWorker.submit=admission
dashboard.RefreshSchedule=no_due
dashboard.draw=frame
dashboard.materialize_image=denied
dashboard.materialize_video_thumbnail=denied
dashboard.fetch_url=lambda *args,**kwargs:(_ for _ in ()).throw(AssertionError('unexpected network'))
dashboard.main()
for owner in workers:
    for thread in owner.threads:
        thread.join(2)
stats['closed']=all(owner.closed and not owner.pending and not any(thread.is_alive() for thread in owner.threads) for owner in workers)
print('OWN_REMOTE_MEDIA_FINAL='+json.dumps(stats),flush=True)
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'SOURCES')
                terminal.select_source('owned')
                terminal.read_until(b'OWN_INVALID_CONTEXT')
                terminal.write(b'\tj')
                terminal.read_until(b'OWN_NEIGHBOR_CONTEXT')
                terminal.write(b'\x1b[<64;45;10M\x1b[<0;45;3M')
                terminal.read_until(b'OWN_RETURNED_SAFE_READY')
                terminal.write(b'q')
                terminal.read_until(b'OWN_REMOTE_MEDIA_FINAL=')
                self.assertEqual(terminal.wait(),0)
                self.assertNotIn(b'Traceback',terminal.output)
                self.assertNotIn(b'ResourceWarning',terminal.output)
                stats=json.loads(terminal.output.split(b'OWN_REMOTE_MEDIA_FINAL=',1)[1].splitlines()[0])
            self.assertEqual(stats['attempts'],[])
            self.assertEqual(stats.get('image_submissions',[]),[])
            self.assertTrue(stats['closed'])
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT read,saved,hidden FROM items WHERE item_id=?',(identity,)).fetchone(),(1,1,0))


if __name__=='__main__':
    unittest.main()
