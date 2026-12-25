"""Frozen UI receipts cross worker boundaries without live bodies or stores."""
from contextlib import closing
from dataclasses import FrozenInstanceError, asdict
import hashlib
import json
from pathlib import Path
import pickle
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

from cache_writer import SerialWrites
import dashboard
import flag_writes
from item_store import BodyReference, BodyStore


def note(body, *, modern=True):
    result={'id':'owned:note','_kind':'release-note','title':'Owned note',
            'url':'https://fixture.invalid/notes#owned','body':body}
    if modern:result['_note_digest']=hashlib.sha256(body.encode()).hexdigest()
    return result


class FlagWriteTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory(prefix='signal-dash-flag-handoff-')
        self.addCleanup(directory.cleanup)
        self.path=Path(directory.name)/'owned.sqlite3'
        self.connection=dashboard.open_cache(self.path)
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)

    def seed(self, identity, items):
        dashboard.cache_items(self.connection,identity,items,30)
        return dashboard.cached_items(self.connection,identity)

    def frozen(self,item,flag='read',value=True):
        return flag_writes.freeze('a',item,flag,value,dashboard.item_id)

    def result(self,writer):
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            if results:=writer.poll():return results[0]
            time.sleep(.001)
        self.fail('owned flag writer did not return a receipt')

    def test_legacy_body_reference_becomes_only_a_seen_hash_without_loading(self):
        self.seed('a',[note('A'*2097152+'OWN_COMPLETE_END',modern=False)])
        with closing(BodyStore(self.connection)) as bodies:
            item=dashboard.cached_items(self.connection,'a',body_store=bodies)[0]
            with mock.patch.object(BodyReference,'load',side_effect=AssertionError('body loaded')):
                command=self.frozen(item)
            self.assertEqual(command.targets[0].digest,item['_body_ref'].digest)
            self.assertEqual(command.targets[0].guard,'legacy')
            self.assertLess(len(pickle.dumps(command)),1024)
            self.assertNotIn('body',asdict(command)['targets'][0])
            self.assertEqual(bodies.cache_stats()['misses'],0)
        # Applying the packet has no access to the now-closed body store.
        with closing(sqlite3.connect(self.path)) as peer:
            self.assertTrue(flag_writes.apply(peer,pickle.loads(pickle.dumps(command))))
        self.assertEqual(self.connection.execute('SELECT read FROM items').fetchone(),(1,))
        self.assertEqual(item['_read'],'0')

    def test_membership_and_identity_do_not_follow_later_ui_dictionary_edits(self):
        first=self.seed('a',[{'title':'A','body':'OWN_A','url':'https://fixture.invalid/a'}])[0]
        second=self.seed('b',[{'title':'B','body':'OWN_B','url':'https://fixture.invalid/b'}])[0]
        third=self.seed('c',[{'title':'C','body':'OWN_C','url':'https://fixture.invalid/c'}])[0]
        group={'_group_items':[first,second]}
        command=self.frozen(group,'saved')
        group['_group_items'][:]=[third]
        first['_source_id'],first['_item_id']='c',third['_item_id']
        self.assertTrue(flag_writes.apply(self.connection,command))
        self.assertEqual(self.connection.execute('SELECT source_id,saved FROM items ORDER BY source_id').fetchall(),
                         [('a',1),('b',1),('c',0)])
        self.assertNotIn('_saved',group)
        self.assertEqual(second['_saved'],'0')

    def test_modern_and_legacy_stale_reads_reject_the_whole_group(self):
        for modern in (True,False):
            with self.subTest(modern=modern):
                ordinary={'title':'A','body':'OWN_A','url':'https://fixture.invalid/a'}
                items=self.seed('a',[ordinary,note('OWN_OLD_NOTE',modern=modern)])
                command=self.frozen({'_group_items':items})
                self.seed('a',[ordinary,note('OWN_NEW_NOTE',modern=modern)])
                self.assertFalse(flag_writes.apply(self.connection,command))
                self.assertEqual(self.connection.execute('SELECT read FROM items ORDER BY position').fetchall(),[(0,),(0,)])

    def test_worker_rechecks_frozen_receipt_after_an_earlier_queued_source_edit(self):
        item=self.seed('a',[note('OWN_OLD_NOTE')])[0]
        command=self.frozen(item)
        prepared=dashboard.prepare_cache_items('a',[note('OWN_NEW_NOTE')])
        writer=SerialWrites(lambda:sqlite3.connect(self.path))
        self.addCleanup(lambda:self.assertTrue(writer.close(2)))
        self.assertTrue(writer.ready.wait(2))
        writer.submit('refresh',lambda connection:dashboard.cache_items(connection,'a',prepared,30))
        writer.submit('old-read',lambda connection:flag_writes.apply(connection,command))
        self.assertEqual(self.result(writer).outcome,'committed')
        result=self.result(writer)
        self.assertEqual((result.outcome,result.value),('committed',False))
        self.assertEqual(self.connection.execute('SELECT read FROM items').fetchone(),(0,))
        self.assertEqual(item['_read'],'0')

    def test_save_hide_and_manual_unread_do_not_require_current_note_content(self):
        item=self.seed('a',[note('OWN_OLD_NOTE')])[0]
        commands=[self.frozen(item,flag,value) for flag,value in (('saved',True),('hidden',True),('read',False))]
        self.seed('a',[note('OWN_NEW_NOTE')])
        for command in commands:
            self.assertEqual(command.targets[0].guard,'')
            self.assertTrue(flag_writes.apply(self.connection,command))
        self.assertEqual(self.connection.execute('SELECT read,saved,hidden FROM items').fetchone(),(0,1,1))

    def test_capture_does_not_query_sqlite_or_retain_irrelevant_content(self):
        item=self.seed('a',[note('OWN_NOTE')])[0]
        item.update(image='https://fixture.invalid/image',video='https://fixture.invalid/video',sender='PRIVATE_NOT_NEEDED')
        def deny(*args):return sqlite3.SQLITE_DENY
        self.connection.set_authorizer(deny)
        try:
            command=self.frozen(item)
        finally:
            self.connection.set_authorizer(None)
        serialized=json.dumps(asdict(command))
        for value in ('OWN_NOTE','PRIVATE_NOT_NEEDED','https://fixture.invalid','image','video','sender'):
            self.assertNotIn(value,serialized)
        with self.assertRaises(FrozenInstanceError):command.value=False
        with self.assertRaises(FrozenInstanceError):command.targets[0].item_id='changed'

    def test_failed_outer_commit_does_not_publish_success_or_modify_ui_item(self):
        item=self.seed('a',[{'title':'A','body':'OWN_A'}])[0]
        command=self.frozen(item,'saved')
        class Connection(sqlite3.Connection):
            def commit(inner):raise sqlite3.OperationalError('owned commit rejection')
        writer=SerialWrites(lambda:sqlite3.connect(self.path,factory=Connection))
        self.addCleanup(lambda:self.assertTrue(writer.close(2)))
        self.assertTrue(writer.ready.wait(2))
        writer.submit('save',lambda connection:flag_writes.apply(connection,command))
        result=self.result(writer)
        self.assertEqual(result.outcome,'failed')
        self.assertIsNone(result.value)
        self.assertEqual(self.connection.execute('SELECT saved FROM items').fetchone(),(0,))
        self.assertEqual(item['_saved'],'0')

    def test_existing_sync_wrapper_publishes_only_after_the_transaction_succeeds(self):
        item=self.seed('a',[{'title':'A','body':'OWN_A'}])[0]
        with mock.patch.object(flag_writes,'apply',side_effect=sqlite3.OperationalError('owned failure')):
            with self.assertRaises(sqlite3.OperationalError):dashboard.set_item_flag(self.connection,'a',item,'saved',True)
        self.assertEqual(item['_saved'],'0')
        self.assertTrue(dashboard.set_item_flag(self.connection,'a',item,'saved',True))
        self.assertEqual(item['_saved'],'1')

    def test_missing_target_rejects_the_whole_group_without_publishing_ui_flags(self):
        first=self.seed('a',[{'title':'A','body':'OWN_A','url':'https://fixture.invalid/a'}])[0]
        vanished=self.seed('b',[{'title':'B','body':'OWN_B','url':'https://fixture.invalid/b'}])[0]
        with self.connection:
            self.connection.execute("DELETE FROM items WHERE source_id='b'").close()
        group={'_group_items':[first,vanished]}
        before=self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()
        for flag,value in (('saved',True),('saved',False),('hidden',True),('hidden',False),('read',True),('read',False)):
            with self.subTest(flag=flag,value=value):
                self.assertFalse(dashboard.set_item_flag(self.connection,'virtual',group,flag,value))
                self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall(),before)
                self.assertNotIn('_'+flag,group)
                self.assertEqual(first['_'+flag],'0')
                self.assertEqual(vanished['_'+flag],'0')

    def test_empty_frozen_group_is_not_a_successful_write(self):
        group={'_group_items':[]}
        self.assertFalse(flag_writes.apply(self.connection,self.frozen(group,'saved')))
        self.assertFalse(dashboard.set_item_flag(self.connection,'virtual',group,'saved',True))
        self.assertNotIn('_saved',group)

    def test_queued_flag_rechecks_deleted_targets_and_reports_rejection_not_commit_failure(self):
        first=self.seed('a',[{'title':'A','body':'OWN_A'}])[0]
        second=self.seed('b',[{'title':'B','body':'OWN_B'}])[0]
        command=self.frozen({'_group_items':[first,second]},'saved')
        writer=SerialWrites(lambda:sqlite3.connect(self.path))
        self.addCleanup(lambda:self.assertTrue(writer.close(2)))
        self.assertTrue(writer.ready.wait(2))
        def remove(connection):
            connection.execute("DELETE FROM items WHERE source_id='b'").close()
        self.assertTrue(writer.submit('remove',remove))
        self.assertTrue(writer.submit('save',lambda connection:flag_writes.apply(connection,command)))
        self.assertEqual(self.result(writer).outcome,'committed')
        result=self.result(writer)
        self.assertEqual((result.outcome,result.value),('committed',False))
        self.assertEqual(self.connection.execute('SELECT source_id,saved FROM items').fetchall(),[('a',0)])
        self.assertEqual((first['_saved'],second['_saved']),('0','0'))

    def test_repeated_values_and_duplicate_identities_still_match_real_rows(self):
        first=self.seed('a',[{'title':'A','body':'OWN_A'}])[0]
        group={'_group_items':[first,first]}
        for flag in ('read','saved','hidden'):
            for value in (False,False,True,True):
                self.assertTrue(dashboard.set_item_flag(self.connection,'a',group,flag,value))
                self.assertEqual(self.connection.execute(f'SELECT {flag} FROM items').fetchone(),(int(value),))

    def test_ignored_later_update_rolls_back_the_first_member(self):
        first=self.seed('a',[{'title':'A','body':'OWN_A'}])[0]
        second=self.seed('b',[{'title':'B','body':'OWN_B'}])[0]
        self.connection.execute('''CREATE TEMP TRIGGER ignore_owned BEFORE UPDATE OF saved ON items
            WHEN NEW.source_id='b' BEGIN SELECT RAISE(IGNORE); END''').close()
        group={'_group_items':[first,second]}
        self.assertFalse(dashboard.set_item_flag(self.connection,'virtual',group,'saved',True))
        self.assertEqual(self.connection.execute('SELECT saved FROM items ORDER BY source_id').fetchall(),[(0,),(0,)])
        self.assertNotIn('_saved',group)

    def test_invalid_commands_are_rejected_before_sql_and_health_stays_non_actionable(self):
        self.assertIsNone(flag_writes.freeze('a',{'_kind':'health'},'invalid',True,dashboard.item_id))
        self.assertFalse(flag_writes.apply(self.connection,None))
        self.assertFalse(dashboard.set_item_flag(self.connection,'a',{'_kind':'health'},'invalid',True))
        with self.assertRaises(ValueError):self.frozen({'title':'A'},'invalid')
        with self.assertRaises(ValueError):flag_writes.FlagWrite('saved',True,[])
        with self.assertRaises(ValueError):flag_writes.FlagWrite('saved',True,(flag_writes.FlagTarget('a','b','note','digest'),))
        with self.assertRaises(ValueError):flag_writes.FlagTarget('a','b',title={})


if __name__=='__main__':unittest.main()
