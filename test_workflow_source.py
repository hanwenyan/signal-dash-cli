"""Retarget curated workflow defaults without rewriting private feeds or state."""
import contextlib
from itertools import product
import json
from pathlib import Path
import time
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import dashboard
import source_audit
import source_groups
from test_http_cache import requests,response

OLD='https://simonwillison.net/tags/ai-assisted-programming.atom'
NEW='https://simonwillison.net/tags/agentic-engineering.atom'
A='{http://www.w3.org/2005/Atom}'


def source():
    return next(row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
                if row['id']=='simon-workflows')


def feed(*identities):
    root=ET.Element(A+'feed')
    ET.SubElement(root,A+'title').text='Workflow feed'
    for identity in identities:
        entry=ET.SubElement(root,A+'entry')
        ET.SubElement(entry,A+'id').text='https://fixture.invalid/'+identity
        ET.SubElement(entry,A+'title').text='Workflow '+identity
        ET.SubElement(entry,A+'link',href='https://fixture.invalid/'+identity,rel='alternate')
        ET.SubElement(entry,A+'published').text='2026-10-13T23:00:06Z'
        author=ET.SubElement(entry,A+'author')
        ET.SubElement(author,A+'name').text='Simon Willison'
        ET.SubElement(entry,A+'category',term='agentic-engineering')
        ET.SubElement(entry,A+'content',type='html').text=f'<p>OWN_{identity}_END <code>example()</code></p>'
    return ET.tostring(root,encoding='utf-8')


class WorkflowSourceTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_shared_default_keeps_id_topic_and_cadence_and_uses_one_publisher_tag_feed(self):
        row=source()
        self.assertEqual((row['id'],row['type'],row['url'],row['group'],row['refresh_minutes']),
                         ('simon-workflows','rss',NEW,'Workflows & ideas','30'))
        fetch=mock.Mock(return_value=feed('shared','new'))
        with mock.patch.object(dashboard,'materialize_image',side_effect=AssertionError('media request')):
            items=dashboard.source_items(row,fetch)
        fetch.assert_called_once_with(NEW)
        for identity,item in zip(('shared','new'),items):
            self.assertIn(f'OWN_{identity}_END',dashboard.html_to_text(item['body']))
            self.assertEqual(item['published'],'2026-10-13T23:00:06Z')
            self.assertEqual(item['author'],'Simon Willison')
            self.assertEqual(json.loads(item['categories']),['agentic-engineering'])
            self.assertFalse(dashboard.item_images(item))

    def test_url_change_invalidates_only_this_feed_key_and_old_http_validators(self):
        current=source()
        old={**current,'url':OLD}
        self.assertNotEqual(dashboard.source_request_key(current),dashboard.source_request_key(old))
        state={'request_key':dashboard.source_request_key(old),'etag':'"old-topic"',
               'last_modified':'Wed, 14 Oct 2026 00:00:00 GMT','content_at':str(time.time()),
               'cache_available':'1','date_available':'1'}
        with requests(response(feed('new'),url=NEW,Content_Type='application/atom+xml')) as opener:
            dashboard.refresh_source(current,state)
        request=opener.open.call_args.args[0]
        self.assertEqual(request.full_url,NEW)
        self.assertFalse({'if-none-match','if-modified-since'} & {key.lower() for key,value in request.header_items()})
        self.assertEqual(opener.open.call_count,1)

    def test_known_legacy_identity_keeps_its_topic_without_retargeting_or_hiding_the_override(self):
        reference={**source(),'url':NEW}
        legacy={'id':'simon-workflows','type':'rss','url':OLD,'title':'My workflow reader'}
        key=dashboard.source_request_key(legacy)
        source_groups.assign_groups([legacy],[reference])
        self.assertEqual(legacy['group'],'Workflows & ideas')
        self.assertEqual(legacy['url'],OLD)
        self.assertEqual(dashboard.source_request_key(legacy),key)
        audit=source_audit.audit_sources([legacy],[reference])
        self.assertEqual(audit['configured_identity_overrides'][0]['different_fields'],['url'])

    def test_explicit_standalone_or_custom_groups_are_not_overwritten(self):
        for group in ('','My custom group'):
            with self.subTest(group=group):
                legacy={'id':'simon-workflows','type':'rss','url':OLD,'group':group}
                source_groups.assign_groups([legacy],[{**source(),'url':NEW}])
                self.assertEqual(legacy['group'],group)
                self.assertEqual(legacy['url'],OLD)

    def test_group_compatibility_does_not_cover_custom_ids_urls_or_other_identity_overrides(self):
        reference={**source(),'url':NEW}
        cases=[{'id':'other'},{'url':OLD+'?custom=1'},{'url':OLD.replace('simonwillison.net','foreign.invalid')},
               {'provider':'custom'},{'author':'someone'},{'limit':'7'}]
        for changes in cases:
            with self.subTest(changes=changes):
                row={'id':'simon-workflows','type':'rss','url':OLD,**changes}
                source_groups.assign_groups([row],[reference])
                self.assertEqual(row['group'],'Other feeds')
        for url in ('https://foreign.invalid/feed',OLD):
            row={'id':'simon-workflows','type':'rss','url':OLD}
            if url==OLD:
                row['url']=NEW  # Never accept the migration in reverse.
            source_groups.assign_groups([row],[{**reference,'url':url}])
            self.assertEqual(row['group'],'Other feeds')

    def test_approved_endpoint_transition_preserves_overlap_flags_and_protected_history(self):
        current={**source(),'url':NEW}
        old={**current,'url':OLD}
        before=dashboard.source_items(old,lambda _:feed('shared','legacy'))
        incoming=dashboard.source_items(current,lambda _:feed('shared','new'))
        self.assertEqual(dashboard.item_id(current['id'],before[0]),dashboard.item_id(current['id'],incoming[0]))
        for read,saved,hidden in product((False,True),repeat=3):
            with self.subTest(read=read,saved=saved,hidden=hidden),contextlib.closing(dashboard.open_cache(':memory:')) as cache:
                dashboard.cache_items(cache,current['id'],before,30)
                shared,legacy=dashboard.cached_items(cache,current['id'])
                for flag,value in (('read',read),('saved',saved),('hidden',hidden)):
                    dashboard.set_item_flag(cache,current['id'],shared,flag,value)
                for flag in ('saved','hidden'):
                    dashboard.set_item_flag(cache,current['id'],legacy,flag,True)
                protected=cache.execute('SELECT * FROM items WHERE item_id=?',(legacy['_item_id'],)).fetchone()
                dashboard.cache_items(cache,current['id'],incoming,30)
                self.assertEqual(cache.execute('SELECT read,saved,hidden FROM items WHERE item_id=?',(shared['_item_id'],)).fetchone(),
                                 (int(read),int(saved),int(hidden)))
                self.assertEqual(cache.execute('SELECT * FROM items WHERE item_id=?',(legacy['_item_id'],)).fetchone(),protected)
                added=next(row for row in dashboard.cached_items(cache,current['id']) if row['title']=='Workflow new')
                self.assertEqual(added['_read'],'0')
                self.assertIn('OWN_new_END',dashboard.item_body(added))

    def test_legacy_topic_resolution_still_refreshes_the_original_endpoint_only(self):
        reference={**source(),'url':NEW}
        legacy={'id':'simon-workflows','type':'rss','url':OLD,'title':reference['title']}
        source_groups.assign_groups([legacy],[reference])
        self.assertEqual(legacy['group'],'Workflows & ideas')
        fetch=mock.Mock(return_value=feed('old'))
        dashboard.source_items(legacy,fetch)
        fetch.assert_called_once_with(OLD)


if __name__=='__main__':
    unittest.main()
