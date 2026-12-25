"""Complete bounded API page snapshots, not silently limited recent windows."""
import contextlib
import copy
import hashlib
import json
import time
import unittest
from unittest import mock

import item_cache
import dashboard
import feed_sources
import release_sources
from test_http_cache import requests, response
from test_release_sources import gemini_page, grok_page
from test_zai_sources import fixture as zai_fixture, page as zai_page, update as zai_update

PROVIDERS = ('gemini-api','grok-api','zai-api')
FIXTURES = {'gemini-api':gemini_page, 'grok-api':grok_page, 'zai-api':zai_fixture}


def archive(provider, count=112):
    if provider == 'gemini-api':
        return ('<html><body><div class="devsite-article-body">'+''.join(
            f'<h2 id="note-{index}">October 8, 2026</h2><p>NOTE {index} OWN_{index}_END</p>'
            for index in range(count))+'</div></body></html>').encode()
    if provider == 'grok-api':
        return ('<html><body><main data-prose-wrapper="true"><h1>Release Notes</h1>'
            '<h2>October 2026</h2>'+''.join(
            f'<div><div>October 2</div><div><h3 id="note-{index}">NOTE {index}</h3><p>OWN_{index}_END</p></div></div>'
            for index in range(count))+'</main></body></html>').encode()
    return zai_page(*(zai_update(title=f'NOTE {index}',body=f'OWN_{index}_END',extra=f' id="note-{index}"')
                      for index in range(count)))


def source(provider):
    return {'id':provider,'type':'index','provider':provider,'title':provider,
            'url':release_sources.RELEASE_URLS[provider],'refresh_minutes':'15'}


class ApiArchiveTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_all_validated_updates_survive_the_generic_index_display_limit(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider), mock.patch.object(feed_sources,'MAX_INDEX_ITEMS',1):
                rows=feed_sources.parse_index(provider,archive(provider))
                self.assertEqual(len(rows),112)
                self.assertIn('OWN_111_END',dashboard.html_to_text(rows[-1]['body']))
                self.assertNotIn('OWN_110_END',dashboard.html_to_text(rows[-1]['body']))
                self.assertEqual(len({row['id'] for row in rows}),112)

    def test_unsupported_large_archives_fail_instead_of_returning_a_partial_success(self):
        for provider in ('gemini-api','grok-api'):
            with self.subTest(provider=provider), mock.patch.object(release_sources,'MAX_DATED_NOTES',2), \
                    self.assertRaisesRegex(ValueError,'supported update count.*keeping cached content'):
                release_sources.parse_notes(provider,archive(provider,3))
        with self.assertRaisesRegex(ValueError,'supported update count.*keeping cached content'):
            release_sources.parse_notes('zai-api',archive('zai-api',201))

    def test_ancestor_close_cannot_certify_an_unclosed_html_article(self):
        broken={'gemini-api':archive('gemini-api',1).replace(b'</div></body>',b'</body>'),
                'grok-api':archive('grok-api',1).replace(b'</main></body>',b'</body>')}
        for provider,payload in broken.items():
            with self.subTest(provider=provider), self.assertRaisesRegex(ValueError,'complete recognizable article'):
                release_sources.parse_notes(provider,payload)

    def test_request_key_invalidates_old_sliced_validators_for_only_affected_providers(self):
        for provider in PROVIDERS:
            row=source(provider)
            fields={key:row.get(key,'') for key in ('type','url','provider','author','limit','title')}
            fields.update(parser=dashboard.SOURCE_PARSER_VERSION,user_agent=dashboard.http_user_agent(),encoding='gzip')
            old_key=hashlib.sha256(json.dumps(fields,sort_keys=True).encode()).hexdigest()
            state={'request_key':old_key,'etag':'"old-slice"','content_at':str(time.time()),'cache_available':'1','date_available':'1'}
            with self.subTest(provider=provider), requests(response(archive(provider),url=row['url'])) as opener:
                result=dashboard.refresh_source(row,state)
                self.assertEqual(len(result.items),112)
                request=opener.open.call_args.args[0]
                self.assertIsNone(request.get_header('If-none-match'))
                self.assertNotEqual(result.attempt_key,old_key)
                self.assertTrue(result.feed_digest)
        for row in ({'id':'feed','title':'Feed','type':'rss','url':'https://fixture.invalid/rss'}, source('openai-api')):
            fields={key:row.get(key,'') for key in ('type','url','provider','author','limit','title')}
            fields.update(parser=dashboard.SOURCE_PARSER_VERSION,user_agent=dashboard.http_user_agent(),encoding='gzip')
            if row['type']=='rss':
                fields['rss_parser']=dashboard.rss_sources.PARSER_VERSION
            self.assertEqual(dashboard.source_request_key(row),hashlib.sha256(json.dumps(fields,sort_keys=True).encode()).hexdigest())

    def test_full_note_change_beyond_excerpt_is_not_a_false_unchanged_page(self):
        for provider in PROVIDERS:
            row=source(provider)
            payload=archive(provider,1).replace(b'OWN_0_END',b'LONG_BODY '*100+b'OLD_TAIL')
            changed=payload.replace(b'OLD_TAIL',b'NEW_TAIL')
            with self.subTest(provider=provider), mock.patch.object(release_sources,'MAX_NOTE_CHARS',24):
                with requests(response(payload,url=row['url'])):
                    first=dashboard.refresh_source(row)
                state={'feed_digest':first.feed_digest,'cache_available':'1','date_available':'1'}
                with requests(response(changed,url=row['url'])):
                    second=dashboard.refresh_source(row,state)
                self.assertIsNotNone(second.items)
                self.assertEqual(first.items[0]['id'],second.items[0]['id'])
                self.assertEqual(first.items[0]['body'],second.items[0]['body'])
                self.assertNotEqual(first.feed_digest,second.feed_digest)

    def test_title_tail_changes_are_detected_before_display_shortening(self):
        for provider in PROVIDERS:
            title='N'*190+'OLD_TITLE_TAIL'
            payload=archive(provider,1).replace(b'NOTE 0',title.encode())
            changed=payload.replace(b'OLD_TITLE_TAIL',b'NEW_TITLE_TAIL')
            with self.subTest(provider=provider):
                before=feed_sources.parse_index(provider,payload)[0]
                after=feed_sources.parse_index(provider,changed)[0]
                self.assertEqual(before['title'],after['title'])
                self.assertNotEqual(before['_note_digest'],after['_note_digest'])

    def test_unchanged_complete_pages_skip_preparation_and_item_writes(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider), contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                row=source(provider)
                payload=archive(provider)
                with requests(response(payload,url=row['url'])):
                    first=dashboard.refresh_source(row)
                self.assertTrue(first.feed_digest)
                dashboard.cache_items(connection,provider,first.items,30,http_state=first)
                dashboard.load_source_state(connection,row)
                state={field:row.get('_'+field,'') for field in dashboard.HTTP_STATE_FIELDS}
                before=connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
                with requests(response(payload,url=row['url'])), \
                     mock.patch.object(item_cache,'prepare_cache_items',side_effect=AssertionError('identical archive prepared')):
                    second=dashboard.refresh_prepared_source(row,state)
                self.assertIsNone(second.items)
                dashboard.record_source_unchanged(connection,provider,second)
                self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(),before)

    def test_changed_older_notes_and_incomplete_cache_cannot_reuse_complete_digest(self):
        for provider in PROVIDERS:
            row=source(provider)
            payload=archive(provider)
            with requests(response(payload,url=row['url'])):
                first=dashboard.refresh_source(row)
            state={'request_key':first.request_key,'feed_digest':first.feed_digest,'content_at':str(time.time()),
                   'cache_available':'1','date_available':'1'}
            for modified,force in (({**state,'cache_available':'0'},False),({**state,'date_available':'0'},False),(state,True)):
                with self.subTest(provider=provider,state=modified,force=force), requests(response(payload,url=row['url'])):
                    self.assertEqual(len(dashboard.refresh_source(row,modified,force).items),112)
            with requests(response(payload.replace(b'OWN_111_END',b'CHANGED_111_END'),url=row['url'])):
                changed=dashboard.refresh_source(row,state)
            self.assertEqual(len(changed.items),112)
            self.assertNotEqual(changed.feed_digest,first.feed_digest)

    def test_flags_and_existing_note_identity_survive_backfill_and_failures(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider), contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                row=source(provider)
                initial=feed_sources.parse_index(provider,FIXTURES[provider]())
                dashboard.cache_items(connection,provider,initial,30)
                selected=dashboard.cached_items(connection,provider)[0]
                for flag in ('read','saved','hidden'):
                    dashboard.set_item_flag(connection,provider,selected,flag,True)
                fields=connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall()
                dashboard.cache_items(connection,provider,copy.deepcopy(initial),30)
                self.assertEqual(connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall(),fields)
                before=connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
                with requests(response(archive(provider).replace(b'id="note-111"',b'id="bad anchor"'),url=row['url'])), \
                     self.assertRaisesRegex(ValueError,'keeping cached content'):
                    dashboard.refresh_source(row)
                self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(),before)


if __name__=='__main__':
    unittest.main()
