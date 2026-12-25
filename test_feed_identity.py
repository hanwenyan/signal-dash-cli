"""Publisher identity/cache migration using generated RSS/Atom and owned caches."""
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import dashboard
import cache_jobs
from cache_snapshot import FeedIdentity
import feed_identity
import flag_writes
from item_store import BodyStore, item_body
import rss_sources
from test_dashboard import GridWindow, TerminalHarness
from test_video_playback import drain

URL='https://fixture.invalid/releases.xml'
PAGE='https://fixture.invalid/model-history'
SOURCE={'id':'releases','title':'Publisher releases','type':'rss','url':URL,'group':'AI labs & APIs'}


class RecordingScreen:
    """Mirror actual curses draw calls; not a native-paint or VT emulator."""
    def __init__(self,screen,path):
        self.screen,self.path=screen,Path(path)
        height,width=screen.getmaxyx()
        self.grid=GridWindow(width,height)

    def __getattr__(self,name):return getattr(self.screen,name)

    def erase(self):
        self.grid.erase()
        return self.screen.erase()

    def clear(self):
        self.grid.erase()
        return self.screen.clear()

    def addnstr(self,*args):
        self.grid.addnstr(*args)
        return self.screen.addnstr(*args)

    def hline(self,*args):
        self.grid.hline(*args)
        return self.screen.hline(*args)

    def vline(self,*args):
        self.grid.vline(*args)
        return self.screen.vline(*args)

    def refresh(self):
        result=self.screen.refresh()
        self.path.write_text(json.dumps([self.grid.line(row) for row in range(self.grid.height)]))
        return result


def payload(ids=('a','b'), *, atom=False, same_body=False, same_date=False, links=True):
    prefix=rss_sources.ATOM if atom else ''
    root=ET.Element(prefix+'feed' if atom else 'rss',{} if atom else {'version':'2.0'})
    channel=root if atom else ET.SubElement(root,'channel')
    ET.SubElement(channel,prefix+'title').text='Model releases'
    if atom:
        ET.SubElement(channel,prefix+'id').text=URL
        ET.SubElement(channel,prefix+'updated').text='2026-10-16T12:00:00Z'
        ET.SubElement(ET.SubElement(channel,prefix+'author'),prefix+'name').text='Owned Publisher'
    else:
        ET.SubElement(channel,'link').text=PAGE
        ET.SubElement(channel,'description').text='Owned release fixture'
    for identity in ids:
        entry=ET.SubElement(channel,prefix+('entry' if atom else 'item'))
        ET.SubElement(entry,prefix+'title').text='Model update'
        if links:
            if atom:ET.SubElement(entry,prefix+'link',href=PAGE)
            else:ET.SubElement(entry,'link').text=PAGE
        stamp='2026-10-15T12:00:00Z' if same_date or identity=='a' else '2026-10-16T12:00:00Z'
        if not atom:
            stamp='Thu, 15 Oct 2026 12:00:00 GMT' if same_date or identity=='a' else 'Fri, 16 Oct 2026 12:00:00 GMT'
        ET.SubElement(entry,prefix+('updated' if atom else 'pubDate')).text=stamp
        ET.SubElement(entry,prefix+('content' if atom else 'description')).text='OWN_RELEASE_'+('same' if same_body else identity)+'_COMPLETE_END'
        if identity is not None:
            node=ET.SubElement(entry,prefix+('id' if atom else 'guid'))
            if not atom:node.set('isPermaLink','false')
            node.text='urn:owned:release:'+identity
    return ET.tostring(root)


def load(ids=('a','b'), **kwargs):
    return dashboard.load_feed(URL,lambda _:payload(ids,**kwargs))


class FeedIdentityTests(unittest.TestCase):
    def setUp(self):
        self.connection=dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)

    def cache(self,items):
        dashboard.cache_items(self.connection,SOURCE['id'],items,30)
        return dashboard.cached_items(self.connection,SOURCE['id'])

    def test_distinct_rss_and_atom_ids_keep_both_same_title_same_url_bodies(self):
        for atom in (False,True):
            with self.subTest(atom=atom):
                self.connection.execute('DELETE FROM items').close()
                self.connection.commit()
                rows=self.cache(load(atom=atom))
                self.assertEqual(len(rows),2)
                self.assertEqual([row['body'] for row in rows],['OWN_RELEASE_a_COMPLETE_END','OWN_RELEASE_b_COMPLETE_END'])
                self.assertEqual(len({row['_item_id'] for row in rows}),2)
                self.assertEqual(len(dashboard.deduplicate_items(rows)),2)

    def test_new_update_does_not_inherit_read_save_or_hide_from_the_previous_guid(self):
        first=self.cache(load(('a',)))[0]
        original=first['_item_id']
        for flag in ('read','saved','hidden'):
            dashboard.set_item_flag(self.connection,SOURCE['id'],first,flag,True)
        self.cache(load())
        cursor=self.connection.execute('SELECT data,read,saved,hidden,item_id FROM items ORDER BY position')
        rows=[dict(json.loads(data),_read=str(read),_saved=str(saved),_hidden=str(hidden),_item_id=identity)
              for data,read,saved,hidden,identity in cursor]
        cursor.close()
        self.assertEqual(len(rows),2)
        self.assertEqual([(row['body'],row['_read'],row['_saved'],row['_hidden']) for row in rows],
                         [('OWN_RELEASE_a_COMPLETE_END','1','1','1'),('OWN_RELEASE_b_COMPLETE_END','0','0','0')])
        self.assertEqual(rows[0]['_item_id'],original)

    def test_reordering_and_narrow_windows_keep_ids_and_independent_flags(self):
        rows=self.cache(load())
        identities={row['body']:row['_item_id'] for row in rows}
        dashboard.set_item_flag(self.connection,SOURCE['id'],rows[0],'saved',True)
        for ids in (('b','a'),('b',),('a',),('a','b')):
            with self.subTest(ids=ids):
                cached=self.cache(load(ids))
                self.assertEqual({row['body']:row['_item_id'] for row in cached},identities)
                self.assertEqual(sum(row['_saved']=='1' for row in cached),1)
                self.assertEqual(len(dashboard.deduplicate_items(cached)),2)

    def test_separate_single_entry_windows_do_not_overwrite_or_group_the_releases(self):
        first=self.cache(load(('a',)))[0]
        dashboard.set_item_flag(self.connection,SOURCE['id'],first,'read',True)
        rows=self.cache(load(('b',)))
        self.assertEqual(len(rows),2)
        self.assertEqual(len(dashboard.deduplicate_items(rows)),2)
        by_body={row['body']:row for row in rows}
        self.assertEqual(by_body['OWN_RELEASE_a_COMPLETE_END']['_read'],'1')
        self.assertEqual(by_body['OWN_RELEASE_b_COMPLETE_END']['_read'],'0')

    def test_true_legacy_cache_id_and_flags_follow_the_uniquely_matching_complete_entry(self):
        legacy=load(('b',))[0]
        for field in ('_feed_id_key','_feed_origin_key','_feed_entry_key'):
            legacy.pop(field,None)
        old=self.cache([legacy])[0]
        old_id=old['_item_id']
        dashboard.set_item_flag(self.connection,SOURCE['id'],old,'saved',True)
        dashboard.set_item_flag(self.connection,SOURCE['id'],old,'read',True)
        rows=self.cache(load())
        self.assertEqual(len(rows),2)
        by_body={row['body']:row for row in rows}
        kept=by_body['OWN_RELEASE_b_COMPLETE_END']
        self.assertEqual((kept['_item_id'],kept['_read'],kept['_saved']),(old_id,'1','1'))
        self.assertEqual((by_body['OWN_RELEASE_a_COMPLETE_END']['_read'],by_body['OWN_RELEASE_a_COMPLETE_END']['_saved']),('0','0'))

    def test_unrecoverable_legacy_flags_are_preserved_separately_not_guessed(self):
        legacy=load(('a',),same_body=True,same_date=True)[0]
        for field in ('_feed_id_key','_feed_origin_key','_feed_entry_key'):
            legacy.pop(field,None)
        old=self.cache([legacy])[0]
        dashboard.set_item_flag(self.connection,SOURCE['id'],old,'saved',True)
        rows=self.cache(load(same_body=True,same_date=True))
        self.assertEqual(len(rows),3)
        self.assertEqual(sum(row['_saved']=='1' for row in rows),1)
        self.assertEqual(next(row['_item_id'] for row in rows if row['_saved']=='1'),old['_item_id'])

    def test_single_new_guid_cannot_group_with_unmatched_legacy_history(self):
        legacy=load(('a',))[0]
        for field in ('_feed_id_key','_feed_origin_key','_feed_entry_key'):legacy.pop(field,None)
        old=self.cache([legacy])[0]
        dashboard.set_item_flag(self.connection,SOURCE['id'],old,'saved',True)
        dashboard.set_item_flag(self.connection,SOURCE['id'],old,'read',True)
        rows=self.cache(load(('b',)))
        self.assertEqual(len(rows),2)
        self.assertEqual(len(dashboard.deduplicate_items(rows)),2,
                         'unmatched legacy state must not mask the newly identified update')
        by_body={row['body']:row for row in rows}
        self.assertEqual((by_body['OWN_RELEASE_b_COMPLETE_END']['_read'],
                          by_body['OWN_RELEASE_b_COMPLETE_END']['_saved']),('0','0'))
        self.assertEqual(by_body['OWN_RELEASE_a_COMPLETE_END']['_item_id'],old['_item_id'])
        with closing(BodyStore(self.connection)) as bodies, \
             closing(dashboard.make_queue_store(self.connection,[SOURCE],bodies)) as store:
            store.tick(1792155600)
            self.assertEqual(len(store.rows(source_id=SOURCE['id'])),2)
            self.assertEqual([item_body(row) for row in store.rows(view='unread')],['OWN_RELEASE_b_COMPLETE_END'])
            self.assertEqual([item_body(row) for row in store.rows(view='saved')],['OWN_RELEASE_a_COMPLETE_END'])

    def test_untrusted_legacy_metadata_cannot_absorb_the_new_update(self):
        for kind in ('missing','malformed','old-version'):
            with self.subTest(kind=kind):
                self.connection.execute('DELETE FROM items').close()
                self.connection.commit()
                legacy=load(('a',))[0]
                for field in ('_feed_id_key','_feed_origin_key','_feed_entry_key'):legacy.pop(field,None)
                first=self.cache([legacy])[0]
                dashboard.set_item_flag(self.connection,SOURCE['id'],first,'saved',True)
                dashboard.set_item_flag(self.connection,SOURCE['id'],first,'read',True)
                summary=dashboard.item_summary(legacy) if kind=='old-version' else '{invalid' if kind=='malformed' else None
                self.connection.execute('UPDATE items SET summary=?,summary_version=?,queue_version=0',
                                        (summary,0 if kind=='old-version' else dashboard.ITEM_SUMMARY_VERSION)).close()
                self.connection.commit()
                rows=self.cache(load(('b',)))
                self.assertEqual(len(rows),2)
                self.assertEqual(len(dashboard.deduplicate_items(rows)),2)
                self.assertEqual([(row['body'],row['_read'],row['_saved']) for row in rows],
                    [('OWN_RELEASE_b_COMPLETE_END','0','0'),('OWN_RELEASE_a_COMPLETE_END','1','1')])

    def test_ordinary_empty_legacy_body_does_not_claim_unseen_new_content(self):
        legacy=load(('a',))[0]
        for field in ('_feed_id_key','_feed_origin_key','_feed_entry_key'):legacy.pop(field,None)
        legacy['body']=''
        old=self.cache([legacy])[0]
        dashboard.set_item_flag(self.connection,SOURCE['id'],old,'saved',True)
        rows=self.cache(load(('b',),same_date=True))
        self.assertEqual(len(rows),2)
        self.assertEqual(next(row['_saved'] for row in rows if row['body']), '0')

    def test_missing_and_empty_legacy_dates_retain_the_identical_complete_entry(self):
        incoming=load(('a',))[0]
        incoming['published']=''
        legacy={key:value for key,value in incoming.items() if not key.startswith('_feed_') and key!='published'}
        first=self.cache([legacy])[0]
        dashboard.set_item_flag(self.connection,SOURCE['id'],first,'saved',True)
        rows=self.cache([incoming])
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['_item_id'],rows[0]['_saved']),(first['_item_id'],'1'))

    def test_empty_atom_repair_requires_one_unambiguous_incoming_publisher_id(self):
        root=ET.fromstring(payload(atom=True,same_date=True))
        for entry in root.findall(rss_sources.ATOM+'entry'):
            content=entry.find(rss_sources.ATOM+'content')
            text=content.text
            content.text=None
            content.set('type','xhtml')
            ET.SubElement(ET.SubElement(content,rss_sources.XHTML+'div'),rss_sources.XHTML+'p').text=text
        incoming=dashboard.load_feed(URL,lambda _:ET.tostring(root))
        self.assertTrue(all(item.get('_feed_empty_body_repair')=='1' for item in incoming))
        legacy={key:value for key,value in incoming[0].items() if not key.startswith('_feed_')}
        legacy['body']=''
        old=self.cache([legacy])[0]
        dashboard.set_item_flag(self.connection,SOURCE['id'],old,'saved',True)
        rows=self.cache(incoming)
        self.assertEqual(len(rows),3)
        self.assertEqual(len(dashboard.deduplicate_items(rows)),3)
        self.assertEqual(next(row['body'] for row in rows if row['_saved']=='1'),'')

    def test_body_only_entries_can_be_distinct_without_treating_guids_as_urls(self):
        rows=self.cache(load(links=False))
        self.assertEqual(len(rows),2)
        self.assertTrue(all(not row['url'] for row in rows))
        self.assertTrue(all(not row.get('video') and not dashboard.item_images(row) for row in rows))

    def test_no_guid_keeps_the_legacy_identity_policy(self):
        item={'_kind':'feed','title':'Normal article','url':'https://fixture.invalid/article','body':'OWN_BODY'}
        rows=self.cache([item])
        self.assertEqual(rows[0]['_item_id'],dashboard.item_id(SOURCE['id'],item))

    def test_synchronous_uncached_actions_resolve_native_and_preserved_legacy_addresses(self):
        for legacy in (False,True):
            with self.subTest(legacy=legacy):
                self.connection.execute('DELETE FROM items').close()
                self.connection.commit()
                before=load(('a',))[0]
                if legacy:
                    for field in ('_feed_id_key','_feed_origin_key','_feed_entry_key'):before.pop(field,None)
                self.cache([before])
                self.cache(load())
                raw=load(('a',))[0]
                self.assertTrue(dashboard.set_item_flag(self.connection,SOURCE['id'],raw,'saved',True))
                saved=self.connection.execute('SELECT data FROM items WHERE saved=1').fetchall()
                self.assertEqual([json.loads(row[0])['body'] for row in saved],['OWN_RELEASE_a_COMPLETE_END'])
                raw=load(('b',))[0]
                self.assertTrue(dashboard.set_item_flag(self.connection,SOURCE['id'],raw,'read',True))
                read=self.connection.execute('SELECT data FROM items WHERE read=1').fetchall()
                self.assertEqual([json.loads(row[0])['body'] for row in read],['OWN_RELEASE_b_COMPLETE_END'])

    def test_third_single_entry_window_stays_distinct_after_history_is_already_split(self):
        identities={}
        for identity in ('a','b','c','a'):
            rows=self.cache(load((identity,)))
            for row in rows:
                previous=identities.setdefault(row['body'],row['_item_id'])
                self.assertEqual(previous,row['_item_id'])
            self.assertEqual(len(dashboard.deduplicate_items(rows)),len(identities))
        self.assertEqual(len(rows),3)

    def test_existing_guid_keeps_its_address_and_flags_across_headline_and_body_edits(self):
        first=self.cache(load(('a',)))[0]
        dashboard.set_item_flag(self.connection,SOURCE['id'],first,'saved',True)
        dashboard.set_item_flag(self.connection,SOURCE['id'],first,'read',True)
        edited=load(('a',))[0]
        edited.update(title='Corrected release headline',body='OWN_EDITED_COMPLETE_END')
        rows=self.cache([edited])
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['_item_id'],rows[0]['_saved'],rows[0]['_read'],rows[0]['body']),
                         (first['_item_id'],'1','1','OWN_EDITED_COMPLETE_END'))

    def test_filter_query_change_does_not_reset_same_publisher_ids(self):
        first=self.cache(load())
        identities={row['body']:row['_item_id'] for row in first}
        dashboard.set_item_flag(self.connection,SOURCE['id'],first[0],'saved',True)
        incoming=dashboard.load_feed(URL+'?count=50',lambda _:payload())
        rows=self.cache(incoming)
        self.assertEqual({row['body']:row['_item_id'] for row in rows},identities)
        self.assertEqual(sum(row['_saved']=='1' for row in rows),1)

    def test_different_sources_still_deduplicate_ordinary_articles_by_destination(self):
        first=self.cache(load(('a',)))
        dashboard.cache_items(self.connection,'other',load(('b',)),30)
        other=dashboard.cached_items(self.connection,'other')
        grouped=dashboard.deduplicate_items([*first,*other])
        self.assertEqual(len(grouped),1)
        self.assertEqual(grouped[0]['_dedupe_count'],'2')

    def test_different_reddit_permalinks_to_one_external_article_are_not_shared_page_updates(self):
        items=[]
        for identity in ('a','b'):
            item=load((identity,))[0]
            item['url']='https://www.reddit.com/r/owned/comments/'+identity*6+'/post/'
            item['body']='<a href="https://fixture.invalid/article">Source</a>'
            items.append(item)
        rows=self.cache(items)
        self.assertEqual(len(rows),2)
        self.assertEqual(len(dashboard.deduplicate_items(rows)),1)

    def test_stale_read_after_a_split_is_rejected_without_reading_article_payloads(self):
        first=self.cache(load(('a',)))[0]
        command=flag_writes.freeze(SOURCE['id'],first,'read',True,dashboard.item_id)
        self.assertEqual(command.targets[0].digest,'')
        self.cache(load(('b',)))
        import sqlite3
        def authorize(action,table,field,*_):
            return (sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_READ and table=='items'
                    and field in {'data','summary'} else sqlite3.SQLITE_OK)
        self.connection.set_authorizer(authorize)
        try:self.assertIs(flag_writes.apply(self.connection,command),False)
        finally:self.connection.set_authorizer(None)
        self.assertEqual(self.connection.execute('SELECT read FROM items ORDER BY position').fetchall(),[(0,),(0,)])

    def test_pending_preparation_does_not_capture_or_overwrite_later_flags(self):
        legacy=load(('a',))[0]
        for field in ('_feed_id_key','_feed_origin_key','_feed_entry_key'):legacy.pop(field,None)
        first=self.cache([legacy])[0]
        prepared=dashboard.prepare_cache_items(SOURCE['id'],load())
        dashboard.set_item_flag(self.connection,SOURCE['id'],first,'saved',True)
        dashboard.cache_items(self.connection,SOURCE['id'],prepared,30)
        saved=self.connection.execute('SELECT item_id FROM items WHERE saved=1').fetchall()
        self.assertEqual(saved,[(first['_item_id'],)])

    def test_fresh_prepared_import_does_not_decode_article_json_or_repeat_worker_preparation(self):
        prepared=dashboard.prepare_cache_items(SOURCE['id'],load())
        with mock.patch.object(dashboard.json,'loads',side_effect=AssertionError('Python JSON decode on owner')), \
             mock.patch.object(dashboard.json,'dumps',side_effect=AssertionError('Python JSON encoding on owner')), \
             mock.patch.object(dashboard.queue_store,'projection',side_effect=AssertionError('projection on owner')):
            dashboard.cache_items(self.connection,SOURCE['id'],prepared,30)
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone()[0],2)

    def test_history_split_repairs_metadata_after_an_older_data_invalidator(self):
        first=self.cache(load(('a',)))[0]
        self.connection.execute('CREATE TRIGGER owned_old_writer AFTER UPDATE OF data ON items BEGIN '
            'UPDATE items SET summary=NULL,summary_version=0,queue_version=0 WHERE rowid=NEW.rowid; END').close()
        self.cache(load(('b',)))
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone()[0],2)
        for summary,version,*projection in self.connection.execute(
                'SELECT summary,summary_version,'+','.join(dashboard.queue_store.PROJECTION_NAMES)+' FROM items'):
            self.assertEqual(version,dashboard.ITEM_SUMMARY_VERSION)
            self.assertEqual(tuple(projection),dashboard.queue_store.projection(summary,dashboard.timestamp_seconds))
        self.assertEqual(len(dashboard.deduplicate_items(dashboard.cached_items(self.connection,SOURCE['id']))),2)

    def test_late_split_failure_rolls_back_rows_flags_and_source_state(self):
        first=self.cache(load(('a',)))[0]
        dashboard.set_item_flag(self.connection,SOURCE['id'],first,'saved',True)
        before=self.connection.execute('SELECT * FROM items').fetchall(),self.connection.execute('SELECT * FROM source_state').fetchall()
        self.connection.execute("CREATE TRIGGER owned_reject_metadata AFTER UPDATE OF summary ON items "
            "WHEN NEW.item_id='"+first['_item_id']+"' BEGIN SELECT RAISE(ABORT,'owned metadata rejection'); END").close()
        with self.assertRaisesRegex(Exception,'owned metadata rejection'):
            self.cache(load(('b',)))
        self.assertEqual((self.connection.execute('SELECT * FROM items').fetchall(),
                          self.connection.execute('SELECT * FROM source_state').fetchall()),before)

    def test_split_invalidator_cannot_trigger_an_unbounded_retry_loop(self):
        first=self.cache(load(('a',)))[0]
        before=self.connection.execute('SELECT * FROM items').fetchall()
        self.connection.execute('CREATE TRIGGER owned_erase_identity AFTER UPDATE OF summary ON items '
            "BEGIN UPDATE items SET summary=json_remove(NEW.summary,'$._feed_entry_key') WHERE rowid=NEW.rowid; END").close()
        # A regressed loop is interrupted and fails this ValueError assertion,
        # rather than hanging the test process. The production guard must fail
        # atomically after its first rejected metadata update.
        callbacks=0
        def budget():
            nonlocal callbacks
            callbacks+=1
            return int(callbacks>1000)
        self.connection.set_progress_handler(budget,100)
        try:
            with self.assertRaisesRegex(ValueError,'rejected publisher identity metadata'):
                self.cache(load(('b',)))
        finally:self.connection.set_progress_handler(None,0)
        self.assertEqual(self.connection.execute('SELECT * FROM items').fetchall(),before)

    def test_feed_packet_rejects_live_or_unbounded_metadata_without_decoding_originals(self):
        prepared=dashboard.prepare_cache_items(SOURCE['id'],load(('a',)))
        row=prepared.rows[0]
        self.assertIsInstance(row.feed,FeedIdentity)
        for feed in (list(row.feed),row.feed._replace(publisher='x'*64),
                     row.feed._replace(page='x'*8193),row.feed._replace(published='x'*129),
                     row.feed._replace(empty_body_repair=1)):
            with self.subTest(feed=type(feed).__name__),self.assertRaises(ValueError):
                cache_jobs.Refresh(SOURCE['id'],replace(prepared,rows=(row._replace(feed=feed),)))

    def test_opaque_ids_are_fixed_size_and_never_opened_as_links(self):
        root=ET.fromstring(payload())
        for node,value in zip(root.findall('./channel/item/guid'),('file:///private/not-opened','https://fixture.invalid/not-fetched')):
            node.text=value
        with mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('extra network')), \
             mock.patch.object(dashboard,'materialize_image',side_effect=AssertionError('media')):
            items=dashboard.load_feed(URL,lambda _:ET.tostring(root))
            rows=self.cache(items)
        self.assertEqual(len(rows),2)
        self.assertTrue(all(row['url']==PAGE for row in rows))
        for item in items:
            for field in ('_feed_id_key','_feed_origin_key'):
                self.assertRegex(item[field],r'^[0-9a-f]{64}$')

    def test_native_queues_and_counts_keep_each_own_complete_body(self):
        self.cache(load(('a',)))
        self.cache(load(('b',)))
        with closing(BodyStore(self.connection)) as bodies, \
             closing(dashboard.make_queue_store(self.connection,[SOURCE],bodies)) as store:
            store.tick(1792155600)
            rows=store.rows(source_id=SOURCE['id'])
            self.assertEqual(len(rows),2)
            self.assertEqual(bodies.cache_stats()['misses'],0)
            self.assertEqual([item_body(row) for row in rows],['OWN_RELEASE_b_COMPLETE_END','OWN_RELEASE_a_COMPLETE_END'])
            self.assertEqual(bodies.cache_stats()['misses'],2)
            selected=rows[0]
            for flag,value in (('saved',True),('read',True),('hidden',True),('hidden',False)):
                snapshot=store.flag_snapshot(selected)
                self.assertTrue(dashboard.set_item_flag(self.connection,SOURCE['id'],selected,flag,value))
                store.flags_changed(snapshot,flag=flag)
                self.assertEqual(store.counts(),store._count_values())
            self.assertEqual(self.connection.execute('SELECT read,saved,hidden FROM items WHERE item_id!=?',
                             (selected['_item_id'],)).fetchall(),[(0,0,0)])

    def test_body_only_post_can_be_marked_read_without_a_fabricated_group_url(self):
        rows=self.cache(load(links=False))
        self.assertTrue(dashboard.set_item_flag(self.connection,SOURCE['id'],rows[0],'read',True))
        self.assertEqual(self.connection.execute('SELECT SUM(read) FROM items').fetchone(),(1,))

    def test_indexed_alias_and_page_probes_never_scan_the_archive(self):
        self.cache(load(('a',)))
        prepared=dashboard.prepare_cache_items(SOURCE['id'],load(('b',)))
        details=[]
        connection=self.connection
        class Probe:
            def execute(self,sql,args):
                details.extend(row[-1] for row in connection.execute('EXPLAIN QUERY PLAN '+sql,args))
                return connection.execute(sql,args)
        feed_identity._lookup(Probe(),prepared,[(0,prepared.rows[0])])
        searches=[line for line in details if 'items' in line]
        self.assertTrue(searches,details)
        self.assertTrue(all('SEARCH items' in line for line in searches),details)
        self.assertTrue(any('USING INDEX '+feed_identity.INDEX in line for line in searches),details)

    def test_legacy_probe_returns_only_bounded_identity_fields_not_entire_metadata(self):
        legacy=load(('a',))[0]
        for field in ('_feed_id_key','_feed_origin_key','_feed_entry_key'):legacy.pop(field,None)
        first=self.cache([legacy])[0]
        metadata=json.loads(dashboard.item_summary(legacy))
        metadata['large_unrelated_metadata']='X'*(256*1024)
        self.connection.execute('UPDATE items SET summary=? WHERE item_id=?',
                                (json.dumps(metadata),first['_item_id'])).close()
        self.connection.commit()
        prepared=dashboard.prepare_cache_items(SOURCE['id'],load(('b',)))
        found=feed_identity._lookup(self.connection,prepared,[(0,prepared.rows[0])])
        self.assertEqual(len(found),1)
        self.assertLess(len(found[0][3]),1024)
        projected=json.loads(found[0][3])
        self.assertNotIn('large_unrelated_metadata',projected)
        self.assertEqual(projected['_body_digest'],metadata['_body_digest'])
        self.assertEqual(projected['published'],metadata['published'])

    def test_projected_body_reference_keeps_its_explicit_cache_address(self):
        first=self.cache(load(('a',)))[0]
        with self.connection:
            self.connection.execute('UPDATE items SET item_id=? WHERE item_id=?',('owned-explicit-address',first['_item_id'])).close()
        with closing(BodyStore(self.connection)) as bodies:
            projected=dashboard.cached_items(self.connection,SOURCE['id'],body_store=bodies)
            dashboard.cache_items(self.connection,SOURCE['id'],projected,30)
        self.assertEqual(self.connection.execute('SELECT item_id FROM items').fetchall(),[('owned-explicit-address',)])


class FeedIdentityFileTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_index_upgrade_is_metadata_only_and_warm_open_does_not_rebuild_it(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-feed-schema-') as directory:
            path=Path(directory)/'owned.sqlite3'
            with closing(dashboard.open_cache(path)) as connection:
                legacy=load(('a',))[0]
                for field in ('_feed_id_key','_feed_origin_key','_feed_entry_key'):legacy.pop(field,None)
                dashboard.cache_items(connection,SOURCE['id'],[legacy],30)
                connection.execute('DROP INDEX '+feed_identity.INDEX).close()
                connection.commit()
                before=connection.execute('SELECT * FROM items').fetchall()
            with closing(dashboard.open_cache(path)) as connection:
                self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)
                traced=[]
                connection.set_trace_callback(traced.append)
                with connection:
                    connection.execute('BEGIN').close()
                    dashboard._initialize_cache(connection)
                self.assertFalse(any('CREATE INDEX '+feed_identity.INDEX in sql or
                                     'DROP INDEX '+feed_identity.INDEX in sql for sql in traced))
                self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)

    def test_unknown_reserved_index_is_not_replaced_or_allowed_to_rewrite_rows(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-feed-reserved-') as directory:
            path=Path(directory)/'owned.sqlite3'
            with closing(dashboard.open_cache(path)) as connection:
                dashboard.cache_items(connection,SOURCE['id'],load(('a',)),30)
                connection.execute('DROP INDEX '+feed_identity.INDEX).close()
                connection.execute('CREATE INDEX '+feed_identity.INDEX+' ON items(updated_at)').close()
                connection.commit()
                before=connection.execute('SELECT * FROM items').fetchall()
            with self.assertRaisesRegex(ValueError,'unknown definition'):
                dashboard.open_cache(path)
            import sqlite3
            with closing(sqlite3.connect(path)) as connection:
                self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)
                self.assertIn('ON items(updated_at)',connection.execute(
                    'SELECT sql FROM sqlite_master WHERE name=?',(feed_identity.INDEX,)).fetchone()[0])

    def test_real_curses_selects_and_saves_the_new_body_after_legacy_state_migration(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-feed-ui-') as directory:
            root=Path(directory)
            path,fixture,capture=root/'owned.sqlite3',root/'items.json',root/'drawn.json'
            legacy=load(('a',))[0]
            for field in ('_feed_id_key','_feed_origin_key','_feed_entry_key'):legacy.pop(field,None)
            with closing(dashboard.open_cache(path)) as connection:
                dashboard.cache_items(connection,'json',[legacy],30)
                first=dashboard.cached_items(connection,'json')[0]
                dashboard.set_item_flag(connection,'json',first,'read',True)
                dashboard.set_item_flag(connection,'json',first,'saved',True)
            fixture.write_text(json.dumps(load()))
            bootstrap=('import dashboard\nfrom test_feed_identity import RecordingScreen\n'
                       'dashboard.time.time=lambda:1792155600\noriginal_run=dashboard.run_ui\n'
                       'def run(screen,*args,**kwargs):\n'
                       f'    return original_run(RecordingScreen(screen,{str(capture)!r}),*args,**kwargs)\n'
                       'dashboard.run_ui=run\ndashboard.main()\n')
            with TerminalHarness('--json',str(fixture),'--cache',str(path),bootstrap=bootstrap) as terminal:
                def seen(marker):
                    deadline=time.monotonic()+3
                    text=''
                    while time.monotonic()<deadline:
                        drain(terminal,.01)
                        try:text='\n'.join(json.loads(capture.read_text()))
                        except (FileNotFoundError,json.JSONDecodeError):continue
                        if marker in text:return
                    self.fail('Actual draw cells omitted '+repr(marker)+': '+text)
                seen('Cached content ready.')
                terminal.select_source('json')
                seen('OWN_RELEASE_a_COMPLETE_END')
                # A populated JSON cache is not auto-refreshed on startup.
                # Exercise a real refresh before asking the UI for the new row.
                terminal.write(b'r')
                seen('Refreshed items: 2 items.')
                terminal.write(b'\tj')
                seen('OWN_RELEASE_b_COMPLETE_END')
                seen('2/2')
                terminal.write(b'sq')
                self.assertEqual(terminal.wait(),0)
                self.assertNotIn(b'Traceback',terminal.output)
                self.assertNotIn(b'ResourceWarning',terminal.output)
            with closing(dashboard.open_cache(path)) as connection:
                rows=connection.execute('SELECT data,read,saved FROM items ORDER BY position').fetchall()
                self.assertEqual([(json.loads(data)['body'],read,saved) for data,read,saved in rows],
                    [('OWN_RELEASE_a_COMPLETE_END',1,1),('OWN_RELEASE_b_COMPLETE_END',0,1)])


if __name__=='__main__':unittest.main()
