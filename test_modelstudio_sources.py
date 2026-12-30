"""Official regional availability days must be complete, inert and independent."""
import contextlib
from datetime import date, timedelta
import html
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard
import feed_sources
from item_store import BodyStore
import modelstudio_sources as models
from test_dashboard import TerminalHarness
from test_http_cache import requests, response


PROVIDER = 'modelstudio-models'
URL = models.URLS[PROVIDER]


def entry(model='fixture-one', day='2026-10-14', description='FIRST_AVAILABILITY_ONLY_123', scope='International', kind='Text generation'):
    names = model if isinstance(model,tuple) else (model,)
    tags = ([f'Service deployment scope: {scope}'] if scope is not None else []) + [kind]
    return (f'<div class="rkb-update"><div class="rkb-update-meta"><div class="rkb-update-label"><h3>{day}</h3></div></div>'
            '<div class="rkb-update-body">' + ''.join(f'<h4>{html.escape(name)}</h4>' for name in names)
            + '<div class="rkb-update-tags">' + ''.join(f'<span class="rkb-update-tag">{html.escape(tag)}</span>' for tag in tags)
            + f'</div><p>{description}</p><p><a href="https://fixture.invalid/details">Model details</a></p></div></div>')


def region(*entries, name='Singapore'):
    return (f'<section><h4>{html.escape(name)}</h4><h2>2026 <span></span></h2><div class="rkb-updates">'
            + '<hr>'.join(entries or (entry(),)) + '</div></section>')


def page(*regions):
    return ('<html><body><article class="product-description markdown-body"><h1>Model releases</h1><section>'
            + ''.join(regions or (region(),)) + '</section></article></body></html>').encode()


def source():
    return {'id':PROVIDER,'title':'Alibaba fixture','type':'index','provider':PROVIDER,'url':URL,'group':'AI labs & APIs'}


class ModelStudioTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_one_metadata_fetch_groups_by_real_availability_day_without_media_or_model_calls(self):
        data = page(region(entry(),entry('fixture-two',description='SECOND_SAME_DAY_456'),
                          entry('fixture-old','2026-10-13','OLDER_DIFFERENT_NOTE_789')))
        fetch = mock.Mock(return_value=data)
        with mock.patch.object(dashboard,'materialize_image',side_effect=AssertionError('media requested')):
            rows = dashboard.source_items(source(),fetch)
        fetch.assert_called_once_with(URL)
        self.assertEqual([row['published'] for row in rows],['2026-10-14','2026-10-13'])
        self.assertEqual([row['_availability_rows'] for row in rows],['2','1'])
        self.assertIn('SECOND_SAME_DAY_456',rows[0]['body'])
        self.assertNotIn('OLDER_DIFFERENT_NOTE_789',rows[0]['body'])
        self.assertNotIn('FIRST_AVAILABILITY_ONLY_123',rows[1]['body'])
        self.assertTrue(all(row['_date_basis']=='publisher availability day' for row in rows))
        self.assertTrue(all('not necessarily a model' in row['body'] and 'worldwide release' in row['body'] for row in rows))
        self.assertTrue(all(not dashboard.item_images(row) and not row.get('video') for row in rows))

    def test_regions_scope_omissions_and_model_aliases_stay_attached_to_their_own_records(self):
        data = page(region(entry(('fixture-one','fixture-alias')),name='US (Virginia)'),
                    region(entry('fixture-china',scope=None,kind='—',description='CHINA_RECORD_654'),name='China (Beijing)'))
        row = models.parse_updates(PROVIDER,data)[0]
        text = dashboard.html_to_text(row['body'])
        self.assertIn('US (Virginia) · International\nfixture-one, fixture-alias\nType: Text generation\nFIRST_AVAILABILITY_ONLY_123',text)
        self.assertIn('China (Beijing) · service scope not supplied\nfixture-china\nType: not supplied\nCHINA_RECORD_654',text)
        self.assertNotIn('Model details',text)
        self.assertEqual(row['_availability_rows'],'2')
        for label in ('Deployment scope: Global','Deployment scopes: Global'):
            changed = models.parse_updates(PROVIDER,data.replace(b'Service deployment scope: International',label.encode()))[0]
            self.assertIn('US (Virginia) · Global',changed['body'])

    def test_complete_supported_archive_is_not_sliced_to_the_generic_index_limit(self):
        first = date(2025,1,1)
        data = page(region(*(entry(f'fixture-{index}',(first+timedelta(days=index)).isoformat()) for index in range(140))))
        with mock.patch.object(feed_sources,'MAX_INDEX_ITEMS',1):
            rows = feed_sources.parse_index(PROVIDER,data)
        self.assertEqual(len(rows),140)
        self.assertEqual(rows[-1]['published'],'2025-01-01')
        self.assertIn(PROVIDER,feed_sources.COMPLETE_INDEX_PROVIDERS)

    def test_equivalent_order_and_identical_duplicate_rows_do_not_change_notes(self):
        one,two = entry(),entry('fixture-two',description='SECOND_ONLY_456')
        expected = models.parse_updates(PROVIDER,page(region(one,two)))
        self.assertEqual(models.parse_updates(PROVIDER,page(region(two,one,one))),expected)
        self.assertEqual(models.parse_updates(PROVIDER,page(
            region(one,name='US'),region(two,name='Singapore'))),models.parse_updates(PROVIDER,page(
            region(two,name='Singapore'),region(one,name='US'))))

    def test_invalid_late_entries_cannot_hide_behind_an_older_good_region(self):
        bad = (entry(day='2026-02-30'),entry(day='October 14'),entry(day='20261014'),entry(description=''),
               entry(model='unsafe model name'),entry(model=()),entry().replace('<h3>','<h5>').replace('</h3>','</h5>'),
               entry().replace('rkb-update-body','other'))
        for row in bad:
            with self.subTest(row=row[:160]),self.assertRaisesRegex(ValueError,'keeping cached content'):
                models.parse_updates(PROVIDER,page(region(),region(row,name='Later region')))

    def test_two_notes_about_one_model_on_one_day_are_both_kept(self):
        row, = models.parse_updates(PROVIDER,page(region(entry(),entry(description='SECOND_NOTE_987'))))
        self.assertIn('FIRST_AVAILABILITY_ONLY_123',row['body'])
        self.assertIn('SECOND_NOTE_987',row['body'])
        self.assertEqual(row['_availability_rows'],'2')

    def test_ambiguous_roots_missing_regions_and_truncation_fail_visibly(self):
        valid = page()
        cases = (b'<html>Challenge</html>',valid+valid,page('<h4>Empty</h4>'),page(entry()),
                 valid.replace(b'</section>',b'',1),valid.replace(b'</article>',b''),
                 valid[:valid.index(b'</p>')])
        for data in cases:
            with self.subTest(data=data[:80]),self.assertRaisesRegex(ValueError,'keeping cached content'):
                models.parse_updates(PROVIDER,data)

    def test_navigation_hidden_content_scripts_controls_and_images_are_inert(self):
        description = 'Paragraph one.</p><p>Paragraph two.</p><script>EVIL_SCRIPT</script><p>' \
                      '<span hidden>HIDDEN_BODY</span><img src="https://fixture.invalid/must-not-fetch.jpg"> &amp; \x1b[2J plain'
        data = page(region(entry(description=description)))
        data = b'<nav><h4>EVIL_NAV</h4></nav>'+data.replace(b'</article>',
            b'<div aria-hidden="true"><h4>Hidden</h4>'+entry(description='HIDDEN_NOTE').encode()+b'</div></article>')
        row, = models.parse_updates(PROVIDER,data)
        self.assertIn('Paragraph one. Paragraph two.',row['body'])
        for token in ('EVIL_SCRIPT','HIDDEN_BODY','EVIL_NAV','HIDDEN_NOTE','must-not-fetch','\x1b'):
            self.assertNotIn(token,row['body'])
        self.assertIn('&amp;',row['body'])
        self.assertEqual(dashboard.html_images(row['body']),())

    def test_response_rows_days_text_and_description_are_bounded(self):
        for field,value,data in (('MAX_BYTES',1,page()),('MAX_ROWS',1,page(region(entry(),entry('fixture-two')))),
                                 ('MAX_DAYS',1,page(region(entry(),entry('fixture-old','2026-10-13'))))):
            with self.subTest(field=field),mock.patch.object(models,field,value),self.assertRaisesRegex(ValueError,'keeping cached content'):
                models.parse_updates(PROVIDER,data)
        with self.assertRaisesRegex(ValueError,'keeping cached content'):
            models.parse_updates(PROVIDER,page(region(entry(description='x'*20001))))
        with self.assertRaisesRegex(ValueError,'unknown'):
            models.parse_updates('unregistered',page())

    def test_edits_beyond_the_excerpt_reopen_read_state_without_losing_identity_or_saved_hidden_flags(self):
        prefix = 'Long supplied description ' * 400
        old = models.parse_updates(PROVIDER,page(region(entry(description=prefix+' OLD_TAIL'))))[0]
        fresh = models.parse_updates(PROVIDER,page(region(entry(description=prefix+' NEW_TAIL'))))[0]
        self.assertEqual(old['body'],fresh['body'])
        self.assertNotEqual(old['_note_digest'],fresh['_note_digest'])
        self.assertIn('Excerpt shortened',fresh['body'])
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection,PROVIDER,[old])
            cached = dashboard.cached_items(connection,PROVIDER)[0]
            for flag in ('read','saved','hidden'):
                dashboard.set_item_flag(connection,PROVIDER,cached,flag,True)
            dashboard.cache_items(connection,PROVIDER,[fresh])
            identity,read,saved,hidden = connection.execute('SELECT item_id,read,saved,hidden FROM items').fetchone()
            self.assertEqual(identity,cached['_item_id'])
            self.assertEqual((read,saved,hidden),(0,1,1))
            self.assertFalse(dashboard.set_item_flag(connection,PROVIDER,cached,'read',True))

    def test_shared_document_urls_do_not_collapse_independent_days_in_paged_queues(self):
        rows = models.parse_updates(PROVIDER,page(region(entry(),entry('fixture-old','2026-10-13'))))
        self.assertEqual({row['url'] for row in rows},{URL})
        self.assertTrue(all(dashboard.story_url(row)=='' for row in rows))
        self.assertEqual(len(dashboard.deduplicate_items(rows)),2)
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection,contextlib.closing(BodyStore(connection)) as bodies:
            dashboard.cache_items(connection,PROVIDER,rows)
            with contextlib.closing(dashboard.make_queue_store(connection,[source()],bodies)) as store:
                self.assertEqual(len(store.rows(source_id=PROVIDER)),2)
                self.assertEqual(len(store.rows(view='topic:ai labs & apis')),2)

    def test_http_snapshot_fingerprint_detects_edits_beyond_the_displayed_excerpt(self):
        config = source()
        prefix = 'Same long supplied metadata ' * 400
        with requests(response(page(region(entry(description=prefix+' OLD_TAIL'))),url=URL,ETag='"one"')):
            old = dashboard.refresh_source(config)
        state = {'request_key':old.request_key,'etag':old.etag,'feed_digest':old.feed_digest,
                 'cache_available':'1','content_at':str(dashboard.time.time())}
        with requests(response(page(region(entry(description=prefix+' NEW_TAIL'))),url=URL,ETag='"two"')):
            fresh = dashboard.refresh_source(config,state)
        self.assertIsNotNone(fresh.items)
        self.assertNotEqual(fresh.feed_digest,old.feed_digest)
        self.assertEqual(fresh.items[0]['body'],old.items[0]['body'])
        self.assertNotEqual(fresh.items[0]['_note_digest'],old.items[0]['_note_digest'])

    def test_provider_parser_binding_forces_reparse_without_changing_other_sources(self):
        config = source()
        others = [{'id':'rss','type':'rss','url':'https://fixture.invalid/feed'},
                  {'id':'mistral','type':'index','provider':'mistral-api','url':feed_sources.index_url('mistral-api')}]
        keys = [dashboard.source_request_key(row) for row in others]
        with mock.patch.dict(feed_sources.INDEX_ARCHIVE_VERSIONS,{PROVIDER:'old'}):
            old_key = dashboard.source_request_key(config)
            self.assertEqual([dashboard.source_request_key(row) for row in others],keys)
        self.assertNotEqual(dashboard.source_request_key(config),old_key)
        state = {'request_key':old_key,'etag':'"old"','cache_available':'1','content_at':str(dashboard.time.time())}
        with requests(response(page(),url=URL)) as fetch:
            result = dashboard.refresh_source(config,state)
        self.assertIsNone(fetch.open.call_args.args[0].get_header('If-none-match'))
        self.assertEqual(len(result.items),1)

    def test_excessive_nesting_and_elements_fail_before_certifying_a_snapshot(self):
        for markup in ('<div>'*130+region()+'</div>'*130,'<b></b>'*20001+region()):
            with self.subTest(size=len(markup)),self.assertRaisesRegex(ValueError,'keeping cached content'):
                models.parse_updates(PROVIDER,page(markup))

    def test_rejected_partial_import_preserves_the_last_good_cache_flags_and_http_receipt(self):
        config = source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with requests(response(page(),url=URL,ETag='"good"')):
                update = dashboard.refresh_source(config)
            dashboard.commit_source_refresh(connection,config,update)
            cached = dashboard.cached_items(connection,PROVIDER)[0]
            for flag in ('read','saved','hidden'):
                dashboard.set_item_flag(connection,PROVIDER,cached,flag,True)
            before = connection.execute('SELECT * FROM items').fetchall()
            receipt_sql = 'SELECT request_key,etag,content_at,feed_digest,newest_published FROM source_state'
            receipt = connection.execute(receipt_sql).fetchall()
            broken = page(region(),region(entry(day='not a day'),name='Broken'))
            with requests(response(broken,url=URL,ETag='"bad"')),mock.patch.object(dashboard,'collection_due',return_value=True):
                report = dashboard.refresh_once(connection,[config],timeout_seconds=2)
            self.assertEqual((report['failed'],report['updated']),(1,0))
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)
            self.assertEqual(connection.execute(receipt_sql).fetchall(),receipt)

    def test_public_default_keeps_model_repository_signal_and_uses_the_existing_while_open_cadence(self):
        catalog = {row['id']:row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))}
        added = catalog[PROVIDER]
        self.assertEqual((added['type'],added['url'],added['group']),('index',URL,'AI labs & APIs'))
        self.assertEqual(dashboard.refresh_interval(added),900)
        self.assertEqual(catalog['qwen-models']['type'],'huggingface')
        self.assertNotIn('_sec_contact',added)

    def test_own_actual_curses_notes_keep_full_body_isolation_through_arrow_navigation(self):
        today = date.today()
        data = page(region(entry('fixture-one',today.isoformat(),'ALPHA_AVAILABILITY_123'),
                          entry('fixture-two',(today-timedelta(days=1)).isoformat(),'ZZZ_INDEPENDENT_987')))
        with tempfile.TemporaryDirectory(prefix='signal-dash-modelstudio-') as directory:
            root = Path(directory)
            config,cache = root/'sources.toml',root/'cache.sqlite3'
            config.write_text('[[sources]]\nid="modelstudio-models"\ntitle="Availability fixture"\ntype="index"\n'
                              'provider="modelstudio-models"\ngroup=""\n')
            bootstrap = ('import dashboard\ncalls=0\n'
                         'def fetch(*args,**kwargs):\n    global calls\n    calls+=1\n'
                         f'    return {data!r}\n'
                         'dashboard.fetch_url=fetch\ndashboard.main()\n'
                         'print("MODELSTUDIO_REQUESTS="+str(calls))\n')
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Availability fixture')
                terminal.select_source(PROVIDER)
                terminal.read_until(b'ALPHA_AVAILABILITY_123')
                terminal.write(b'\tj')
                terminal.read_until(b'ZZZ_INDEPENDENT_987')
                terminal.write(b'q')
                terminal.read_until(b'MODELSTUDIO_REQUESTS=')
                self.assertEqual(terminal.wait(),0)
                self.assertIn(b'MODELSTUDIO_REQUESTS=1',terminal.output)
                self.assertNotIn(b'Traceback',terminal.output)


if __name__=='__main__':
    unittest.main()
