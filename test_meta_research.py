"""Keep Meta model-release coverage on its current official research index."""
import contextlib
from pathlib import Path
import time
import unittest
from unittest import mock

import dashboard
import feed_sources
from test_http_cache import requests,response


URL='https://research.meta.ai/'
PAGE=b'''<html><header><a href="/blog/header-model">Header model</a></header>
<main id="main-content"><h1>Latest from Meta AI Research</h1>
<section><a href="/blog/wonder"><time datetime="2026-10-12">October 12, 2026</time>
<h2>Full Wonder Model Title</h2><p class="Card__summary">WONDER_OWN_SUMMARY</p></a></section>
<section><a href="/blog/spark"><h2>Full Spark Model Title</h2>
<time datetime="2026-09-02">September 2, 2026</time></a></section>
<section><a href="https://ai.meta.com/blog/legacy-model/"><h2>Legacy model linked by publisher</h2>
<time datetime="2026-07-07">July 7, 2026</time></a></section>
<section><a href="/blog/undated"><h2>Undated research</h2></a></section>
</main><footer><a href="/blog/wonder">Wonder</a><a href="/blog/footer-only">Footer only model</a></footer>
<script>self.__next_f.push([1,"unsupported scripts are not executed"])</script></html>'''


def current():
    return next(row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
                if row['id']=='meta-ai')


class MetaResearchTests(unittest.TestCase):
    def test_existing_source_moves_to_current_index_without_a_new_source_or_interval(self):
        row=current()
        self.assertEqual((row['id'],row['type'],row['provider'],row['url'],row['refresh_minutes']),
                         ('meta-ai','index','meta-ai',URL,'15'))
        self.assertEqual(row['group'],'AI labs & APIs')

    def test_main_cards_keep_full_titles_own_excerpts_days_and_linked_legacy_articles(self):
        rows=feed_sources.parse_index('meta-ai',PAGE)
        self.assertEqual([row['title'] for row in rows],['Full Wonder Model Title','Full Spark Model Title',
                         'Legacy model linked by publisher','Undated research'])
        self.assertEqual([row['published'] for row in rows],['2026-10-12','2026-09-02','2026-07-07',''])
        self.assertEqual(rows[2]['url'],'https://ai.meta.com/blog/legacy-model')
        self.assertIn('WONDER_OWN_SUMMARY',rows[0]['body'])
        self.assertNotIn('WONDER_OWN_SUMMARY',rows[1]['body'])
        self.assertTrue(all(not dashboard.item_images(row) and not row.get('video') for row in rows))

    def test_footer_navigation_cannot_create_articles_or_overwrite_main_card_titles(self):
        rows=feed_sources.parse_index('meta-ai',PAGE)
        self.assertNotIn('https://research.meta.ai/blog/footer-only',{row['url'] for row in rows})
        self.assertEqual(next(row for row in rows if row['url'].endswith('/wonder'))['title'],'Full Wonder Model Title')

    def test_navigation_inside_main_cannot_donate_a_model_title_or_date(self):
        payload=PAGE.replace(b'<h1>',b'<nav><div><img src="not-fetched"><a href="/blog/wonder">Short nav title</a>'
                             b'<time datetime="2026-12-31"></time></div></nav><h1>')
        rows=feed_sources.parse_index('meta-ai',payload)
        self.assertEqual(rows[0]['title'],'Full Wonder Model Title')
        self.assertEqual(rows[0]['published'],'2026-10-12')

    def test_main_root_is_required_and_must_be_complete_unambiguous_and_bounded(self):
        for payload in (b'<footer><a href="/blog/model">Model</a></footer>',
                        b'<main><a href="/blog/model"><h2>Model</h2></a>',
                        b'<main></main><main><a href="/blog/model">Model</a></main>',
                        b'<main><main><a href="/blog/model">Model</a></main></main>'):
            with self.subTest(payload=payload),self.assertRaisesRegex(ValueError,'keeping cached content'):
                feed_sources.parse_index('meta-ai',payload)
        with self.assertRaisesRegex(ValueError,'nesting'):
            feed_sources.parse_index('meta-ai',b'<main>'+b'<div>'*130)

    def test_links_are_limited_to_publisher_blog_origins_not_arbitrary_domains_or_credentials(self):
        for value in ('https://evil.invalid/blog/a','https://research.meta.ai.evil.invalid/blog/a',
                      'https://ai.meta.com.evil.invalid/blog/a','https://user:secret@research.meta.ai/blog/a',
                      'https://research.meta.ai:443/blog/a','http://ai.meta.com/blog/a','/blog/../private',
                      '/models/muse','/blog/','javascript:alert(1)'):
            with self.subTest(value=value): self.assertEqual(feed_sources.article_url('meta-ai',value),'')
        self.assertEqual(feed_sources.article_url('meta-ai','/blog/safe/?utm_source=x#part'),URL+'blog/safe')

    def test_actual_timestamp_precision_is_preserved_while_calendar_days_stay_days(self):
        payload=b'<main><a href="/blog/timed"><h2>Timed model</h2><time datetime="2026-10-12T17:00:00-03:00"></time></a></main>'
        self.assertEqual(feed_sources.parse_index('meta-ai',payload)[0]['published'],'2026-10-12T20:00:00+00:00')

    def test_url_migration_invalidates_old_conditions_and_makes_only_one_metadata_request(self):
        row=current()
        legacy={**row,'url':'https://ai.meta.com/blog/'}
        state={'request_key':dashboard.source_request_key(legacy),'etag':'"legacy-index"',
               'content_at':str(time.time()),'cache_available':'1'}
        self.assertNotEqual(dashboard.source_request_key(row),state['request_key'])
        with requests(response(PAGE,url=URL)) as opener:
            update=dashboard.refresh_source(row,state)
        self.assertEqual(opener.open.call_count,1)
        self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))
        self.assertEqual(update.items[0]['title'],'Full Wonder Model Title')

    def test_legacy_history_flags_and_new_read_state_survive_the_migration(self):
        row=current()
        legacy=[{'title':'Saved legacy','url':'https://ai.meta.com/blog/saved','body':'SAVED_OWN_BODY'},
                {'title':'Hidden legacy','url':'https://ai.meta.com/blog/hidden','body':'HIDDEN_OWN_BODY'},
                {'title':'Unread legacy','url':'https://ai.meta.com/blog/unread','body':'UNREAD_OWN_BODY'}]
        with contextlib.closing(dashboard.open_cache(':memory:')) as cache:
            dashboard.cache_items(cache,row['id'],legacy,30)
            for item in dashboard.cached_items(cache,row['id']):
                if item['title']=='Saved legacy':
                    dashboard.set_item_flag(cache,row['id'],item,'saved',True)
                    dashboard.set_item_flag(cache,row['id'],item,'read',True)
                elif item['title']=='Hidden legacy': dashboard.set_item_flag(cache,row['id'],item,'hidden',True)
            before=cache.execute("SELECT item_id,data,read,saved,hidden FROM items WHERE source_id='meta-ai' ORDER BY item_id").fetchall()
            rows=feed_sources.parse_index('meta-ai',PAGE)
            dashboard.cache_items(cache,row['id'],rows,30)
            after=cache.execute("SELECT item_id,data,read,saved,hidden FROM items WHERE source_id='meta-ai' AND item_id IN (?,?,?) ORDER BY item_id",
                                tuple(value[0] for value in before)).fetchall()
            self.assertEqual(after,before)
            item=next(item for item in dashboard.cached_items(cache,row['id']) if item['title']=='Full Wonder Model Title')
            dashboard.set_item_flag(cache,row['id'],item,'read',True)
            dashboard.cache_items(cache,row['id'],rows,30)
            self.assertEqual(next(item for item in dashboard.cached_items(cache,row['id']) if item['title']=='Full Wonder Model Title')['_read'],'1')


if __name__=='__main__': unittest.main()
