"""Official company-news metadata must keep own context and fail closed."""
import contextlib
import io
from pathlib import Path
import time
import tempfile
import unittest
from unittest import mock
import urllib.error

import company_sources as company
import dashboard
import feed_sources
from benchmarks import company_news as diagnostic
from item_store import BodyStore, item_body
import source_transport
from test_http_cache import headers, requests, response

URL = 'https://x.ai/news'


def card(slug='release', title='Introducing a voice model', day='Oct 14, 2026', summary='OWN_EXCERPT_END', *, timed=False):
    date = f'<time datetime="{day}">{day}</time>' if timed else f'<div>{day}</div>'
    return (f'<a class="group/card other-style" href="/news/{slug}">{date}<h3>{title}</h3>'
            f'<p>{summary}</p><img src="https://media.x.ai/not-fetched.png"></a>')


PAGE = ('<html><body><nav><a href="/news/menu-only">Menu only</a></nav>'
        '<section>'+card()+card('funding','xAI Raises $20B Series E','Jan 6, 2026','FUNDING_OWN_EXCERPT_END')+
        card('another','Own older workflow','2025-12-31','WORKFLOW_OWN_EXCERPT_END',timed=True)+
        '</section><footer><a href="/news/release">Wrong footer title</a></footer></body></html>').encode()


def configured():
    return next({**source, 'unread_days': '0'} for source in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
                if source['id']=='xai-news')


class CompanyCardTests(unittest.TestCase):
    def parse(self, payload=PAGE, **options):
        return feed_sources.parse_index('xai-news', payload, **options)

    def test_catalog_uses_one_free_public_metadata_endpoint_separate_from_api_notes(self):
        source=configured()
        self.assertEqual((source['type'],source['provider'],source['url'],source['refresh_minutes']),
                         ('index','xai-news',URL,'15'))
        self.assertEqual(source['group'],'AI labs & APIs')
        self.assertTrue(dashboard.history_retains_unread(source))
        self.assertIn('xai-news',feed_sources.COMPLETE_INDEX_PROVIDERS)
        self.assertEqual(source['include_in_overview'],'True')
        self.assertNotIn('_sec_contact',source)
        api=next(row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml')) if row['id']=='grok-api')
        self.assertEqual(api['url'],'https://docs.x.ai/developers/release-notes')

    def test_cards_preserve_own_titles_excerpts_days_and_no_images_or_scripts(self):
        rows=self.parse()
        self.assertEqual([row['title'] for row in rows],['Introducing a voice model','xAI Raises $20B Series E','Own older workflow'])
        self.assertEqual([row['published'] for row in rows],['2026-10-14','2026-01-06','2025-12-31'])
        for row,own,other in ((rows[0],'OWN_EXCERPT_END','FUNDING_OWN_EXCERPT_END'),
                              (rows[1],'FUNDING_OWN_EXCERPT_END','WORKFLOW_OWN_EXCERPT_END')):
            self.assertIn(own,row['body'])
            self.assertNotIn(other,row['body'])
            self.assertFalse(dashboard.item_images(row))
            self.assertFalse(row.get('video'))
            self.assertEqual(dashboard.reader_tabs(row,'post'),'[ARTICLE]')
        self.assertEqual(rows[0]['_announcement_id'],'xai-news:release')

    def test_hidden_chrome_and_script_links_never_become_articles_or_donate_text(self):
        hidden='<script>"'+card('fake','Wrong script title')+'"</script><style>.fake{}</style>'
        rows=self.parse(PAGE.replace(b'<section>',hidden.encode()+b'<section>'))
        self.assertEqual(len(rows),3)
        self.assertEqual(rows[0]['title'],'Introducing a voice model')
        self.assertNotIn('Wrong footer title',' '.join(row['body'] for row in rows))

    def test_split_inline_dates_unicode_and_literal_examples_keep_their_meaning(self):
        payload=card('unicode','Grok <span>例</span> &amp; agents',
                     '<span>October</span> 14, 2026','Use &lt;tool&gt; &amp; &quot;data&quot;.').encode()
        row=self.parse(payload)[0]
        self.assertEqual((row['title'],row['published']),('Grok 例 & agents','2026-10-14'))
        self.assertIn('Use <tool> & "data".',dashboard.html_to_text(row['body']))

    def test_precise_time_attributes_keep_real_offsets_not_invented_midnight(self):
        row=self.parse(card(day='2026-10-14T12:34:56-03:00',timed=True).encode())[0]
        self.assertEqual(row['published'],'2026-10-14T15:34:56+00:00')
        self.assertEqual(self.parse()[0]['published'],'2026-10-14')

    def test_same_origin_article_addresses_are_canonical_and_unsafe_addresses_rejected(self):
        self.assertEqual(company.article_url('/news/series-e/?utm_source=test#top'),URL+'/series-e')
        for value in ('https://evil.invalid/news/model','https://x.ai.evil.invalid/news/model',
                      'https://user:secret@x.ai/news/model','https://@x.ai/news/model',
                      'https://x.ai:443/news/model','http://x.ai/news/model','/news/../private',
                      '/news/%2e%2e','/news/','/docs/model','javascript:alert(1)','/news/white space'):
            with self.subTest(value=value): self.assertEqual(company.article_url(value),'')

    def test_missing_and_conflicting_dates_fail_instead_of_using_an_excerpt_date(self):
        for payload in (card(day='',summary='Announced on October 14, 2026.'),
                        card(day='Feb 31, 2026'),card(day='2026-10-14',timed=True).replace('</h3>','</h3><div>Oct 15, 2026</div>'),
                        card(day='invalid',timed=True)):
            with self.subTest(payload=payload),self.assertRaisesRegex(ValueError,'keeping cached content'):
                self.parse(payload.encode())

    def test_one_broken_new_card_prevents_a_surviving_old_card_from_certifying_the_snapshot(self):
        for bad in (card('new').replace('group/card','changed-layout'),
                    card('new').replace('<h3>','<div>').replace('</h3>','</div>'),
                    card('new').replace('/news/new','https://evil.invalid/news/new'),
                    card('new')[:-4],card('new').replace('<p>','<p><a href="/news/nested">')):
            with self.subTest(bad=bad),self.assertRaisesRegex(ValueError,'keeping cached content'):
                self.parse((card('old')+bad).encode())

    def test_equal_duplicates_coalesce_but_conflicting_title_excerpt_or_day_fails(self):
        self.assertEqual(len(self.parse((card()+card()).encode())),1)
        for changed in (card(title='Changed title'),card(day='Oct 15, 2026'),card(summary='Changed excerpt')):
            with self.subTest(changed=changed),self.assertRaisesRegex(ValueError,'disagree'):
                self.parse((card()+changed).encode())

    def test_complete_rendered_collection_has_no_silent_hundred_item_cap(self):
        rows=self.parse(''.join(card(str(index),f'Own title {index}') for index in range(140)).encode())
        self.assertEqual(len(rows),140)
        self.assertIn('Own title 139',[row['title'] for row in rows])
        with self.assertRaisesRegex(ValueError,'limit'):
            self.parse(''.join(card(str(index)) for index in range(company.MAX_ITEMS+1)).encode())

    def test_bytes_text_title_excerpt_nesting_and_utf8_are_bounded_not_silently_clipped(self):
        values=(b'x'*(company.MAX_BYTES+1),b'\xff'+PAGE,card(title='T'*2001).encode(),
                card(summary='E'*4001).encode(),card(summary='E'*8001).encode(),
                card(summary='<span>'*130+'nested'+'</span>'*130).encode(),b'<html>No cards</html>')
        for payload in values:
            with self.subTest(size=len(payload)),self.assertRaisesRegex(ValueError,'keeping cached content'):
                self.parse(payload)

    def test_event_cancellation_and_single_feed_prevent_partial_results_and_large_tag_reparse(self):
        checks=[]
        def cancel():
            checks.append(True)
            if len(checks)==3: raise source_transport.SourceCancelled('owned cancellation')
        for payload in (b'<!-- comment -->'*1000+PAGE,b'<!DOCTYPE html>'*1000+PAGE,
                        b'<?fixture?>'*1000+PAGE,(card()*100).encode()):
            checks.clear()
            with self.subTest(payload=len(payload)),self.assertRaises(source_transport.SourceCancelled):
                self.parse(payload,check=cancel)
            self.assertEqual(len(checks),3)
        payload=PAGE.replace(b'<section>',b'<img src="data:image/png;base64,'+b'A'*524288+b'"><section>')
        feeds=[]
        original=company._Cards.feed
        def feed(parser,text):
            feeds.append(len(text))
            return original(parser,text)
        with mock.patch.object(company._Cards,'feed',feed):
            self.assertEqual(len(self.parse(payload)),3)
        self.assertEqual(feeds,[len(payload)])

    def test_independent_inventory_checks_every_title_link_day_and_own_excerpt(self):
        rows=self.parse()
        self.assertEqual(diagnostic.assert_inventory(PAGE,rows),3)
        for key in ('title','url','published','body'):
            changed=[dict(row) for row in rows]
            changed[-1][key]+='WRONG'
            with self.subTest(field=key),self.assertRaisesRegex(AssertionError,'inventory'):
                diagnostic.assert_inventory(PAGE,changed)

    def test_diagnostic_inventory_does_not_depend_on_production_card_css(self):
        changed=PAGE.replace(b'group/card',b'new-publisher-class')
        self.assertEqual(diagnostic.inventory(PAGE),diagnostic.inventory(changed))
        with self.assertRaisesRegex(ValueError,'keeping cached content'):
            self.parse(changed)

    def test_diagnostic_outputs_are_new_temporary_files_not_existing_or_project_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'new.json'
            self.assertEqual(diagnostic.output_path(path),path)
            path.write_text('preserve existing output')
            with self.assertRaises(ValueError):diagnostic.output_path(path)
            self.assertEqual(path.read_text(),'preserve existing output')
        with self.assertRaises(ValueError):
            diagnostic.output_path(Path(dashboard.__file__).with_name('do-not-write-source-report.json'))


class CompanyIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.cache=dashboard.open_cache(':memory:')
        self.addCleanup(self.cache.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.source=configured()

    def state(self):
        dashboard.load_source_state(self.cache,self.source)
        return {field:self.source.get('_'+field,'') for field in dashboard.HTTP_STATE_FIELDS}

    def refresh(self,payload=PAGE,state=None):
        with requests(response(payload,url=URL,ETag='"company-one"')) as opener, \
                mock.patch.object(dashboard,'fetch_url',wraps=dashboard.fetch_url) as fetch:
            update=dashboard.refresh_source(self.source,state)
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args,(URL,))
        self.assertEqual(fetch.call_args.kwargs['max_bytes'],feed_sources.MAX_INDEX_BYTES)
        self.assertEqual(set(fetch.call_args.kwargs)-{'headers'}, {'max_bytes','response_metadata'})
        if state and state.get('etag'):
            self.assertEqual(fetch.call_args.kwargs['headers']['If-None-Match'],state['etag'])
        else:
            self.assertEqual(fetch.call_args.kwargs.get('headers',{}),{})
        self.assertEqual(opener.open.call_count,1)
        self.assertEqual(opener.open.call_args.args[0].full_url,URL)
        self.assertEqual(opener.open.call_args.kwargs['timeout'],15)
        return update

    def test_one_request_and_unchanged_full_snapshot_skip_item_writes_but_keep_flags_and_health(self):
        first=self.refresh()
        dashboard.commit_source_refresh(self.cache,self.source,first)
        row=dashboard.cached_items(self.cache,self.source['id'])[0]
        dashboard.set_item_flag(self.cache,self.source['id'],row,'read',True)
        dashboard.set_item_flag(self.cache,self.source['id'],row,'saved',True)
        before=self.cache.execute('SELECT * FROM items ORDER BY item_id').fetchall()
        second=self.refresh(state=self.state())
        self.assertIsNone(second.items)
        dashboard.commit_source_refresh(self.cache,self.source,second)
        self.assertEqual(self.cache.execute('SELECT * FROM items ORDER BY item_id').fetchall(),before)

    def test_304_closes_response_and_skips_company_parser(self):
        first=self.refresh()
        dashboard.commit_source_refresh(self.cache,self.source,first)
        state=self.state()
        result=urllib.error.HTTPError(URL,304,'Not Modified',headers(ETag='"company-one"'),io.BytesIO())
        body=result.fp
        self.addCleanup(result.close)
        with requests(result),mock.patch.object(company,'parse_news',side_effect=AssertionError('304 parsed')):
            update=dashboard.refresh_source(self.source,state)
        self.assertIsNone(update.items)
        self.assertTrue(body.closed)

    def test_title_excerpt_edits_keep_identity_and_user_flags_and_other_records_unchanged(self):
        first=self.refresh()
        dashboard.commit_source_refresh(self.cache,self.source,first)
        row=dashboard.cached_items(self.cache,self.source['id'])[0]
        for flag in ('read','saved','hidden'):dashboard.set_item_flag(self.cache,self.source['id'],row,flag,True)
        old_id=row['_item_id']
        # Successful snapshots allocate a fresh internal position range and
        # update last-seen metadata. Original content, identities and flags
        # of the other announcements must stay unchanged.
        columns='source_id,item_id,data,summary,read,saved,hidden'
        before=self.cache.execute(f'SELECT {columns} FROM items WHERE item_id!=? ORDER BY item_id',(old_id,)).fetchall()
        changed=PAGE.replace(b'Introducing a voice model',b'Introducing an updated voice model').replace(b'OWN_EXCERPT_END',b'OWN_REVISED_EXCERPT_END',1)
        dashboard.commit_source_refresh(self.cache,self.source,self.refresh(changed))
        flags=self.cache.execute('SELECT read,saved,hidden FROM items WHERE item_id=?',(old_id,)).fetchone()
        self.assertEqual(flags,(1,1,1))
        self.assertEqual(self.cache.execute(f'SELECT {columns} FROM items WHERE item_id!=? ORDER BY item_id',(old_id,)).fetchall(),before)
        self.assertEqual([row[0] for row in self.cache.execute("SELECT json_extract(data,'$.title') FROM items ORDER BY position")],
                         ['Introducing an updated voice model','xAI Raises $20B Series E','Own older workflow'])

    def test_corrupt_layout_keeps_the_last_successful_items_validators_and_flags(self):
        dashboard.commit_source_refresh(self.cache,self.source,self.refresh())
        before=self.cache.execute('SELECT * FROM items ORDER BY item_id').fetchall()
        state=self.state()
        with self.assertRaisesRegex(ValueError,'keeping cached content'):
            self.refresh(PAGE.replace(b'group/card',b'unknown-card',1),state)
        self.assertEqual(self.cache.execute('SELECT * FROM items ORDER BY item_id').fetchall(),before)
        self.assertEqual(self.state(),state)

    def test_company_funding_joins_approved_finance_hints_without_scanning_article_bodies(self):
        dashboard.commit_source_refresh(self.cache,self.source,self.refresh())
        with contextlib.closing(BodyStore(self.cache)) as bodies, \
                contextlib.closing(dashboard.make_queue_store(self.cache,[self.source],bodies)) as store:
            ai,finance=store.rows(view='ai-updates'),store.rows(view='finance-updates')
            self.assertEqual(len(ai),3)
            self.assertEqual([row['title'] for row in finance],['xAI Raises $20B Series E'])
            self.assertEqual(finance[0]['_finance_match'],'funding')
            self.assertIn('FUNDING_OWN_EXCERPT_END',item_body(finance[0]))
            physical={**self.source,'_items':dashboard.cached_items(self.cache,self.source['id'])}
            self.assertEqual([row['title'] for row in finance],
                             [row['title'] for row in dashboard.view_items('finance-updates',[physical])])
            snapshot=store.flag_snapshot(finance[0])
            dashboard.set_item_flag(self.cache,self.source['id'],finance[0],'read',True)
            store.flags_changed(snapshot,flag='read')
            self.assertEqual(len(finance),0)
            self.assertEqual(store.counts(),store._count_values())

    def test_only_company_parser_version_changes_its_http_identity(self):
        key=dashboard.source_request_key(self.source)
        other={**self.source,'provider':'grok-api','url':feed_sources.index_url('grok-api')}
        other_key=dashboard.source_request_key(other)
        with mock.patch.dict(feed_sources.INDEX_ARCHIVE_VERSIONS,{'xai-news':'company-cards/next'}):
            self.assertNotEqual(dashboard.source_request_key(self.source),key)
            self.assertEqual(dashboard.source_request_key(other),other_key)

    def test_closed_production_worker_cannot_parse_or_return_a_new_company_snapshot(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner:
            owner.close()
            with owner.activate(),self.assertRaises(source_transport.SourceCancelled):
                dashboard.source_items(self.source,lambda _:PAGE)
        self.assertEqual(self.cache.execute('SELECT count(*) FROM items').fetchone()[0],0)


if __name__=='__main__':
    unittest.main()
