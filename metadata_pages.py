"""One cancellable, read-only metadata owner for cold UI pages.

Commands/results contain immutable metadata only, never UI stores or handles.
The host calls ensure() inside its matched writer frame and releases that frame
before drawing a loading state or waiting for input. No write is acknowledged
here. A health-only epoch can reuse rows; item/content/policy/Today changes cannot.
"""
from array import array
from dataclasses import dataclass,field
from itertools import chain
import sqlite3
import threading

from item_store import BodyReference,BodyStore
import brief
import queue_handoff
import queue_search
import queue_store
from source_groups import viewport_start


def row_epoch(mark):return mark.session,mark.items_revision,mark.content_revision


@dataclass(frozen=True)
class Row:
    fields: tuple
    address: tuple
    members: tuple = ()


def freeze(row,check):
    check()
    reference=row.get('_body_ref')
    if not isinstance(reference,BodyReference) or 'body' in row:
        raise ValueError('metadata must carry an address, not article content')
    fields=tuple((key,value) for key,value in row.items() if key not in {'_body_ref','_group_items'})
    if any(not isinstance(key,str) or not isinstance(value,str) for key,value in fields):
        raise ValueError('metadata fields must be strings')
    return Row(fields,(reference.source_id,reference.item_id,reference.digest,reference.story_url),
               tuple(freeze(member,check) for member in row.get('_group_items',())))


def thaw(row,store):
    data=dict(row.fields)
    reference=BodyReference(store.body_store,*row.address)
    data['_body_ref']=reference
    choice=store._media_choices.get((reference.source_id,reference.item_id,reference.digest))
    if choice:data['_media_index']=choice[0]
    if row.members:data['_group_items']=[thaw(member,store) for member in row.members]
    return data


@dataclass(frozen=True)
class Bookmark:
    fields: tuple
    address: tuple | None
    members: tuple = ()

    @classmethod
    def capture(cls,row,*,members=False):
        reference=row.get('_body_ref')
        address=(reference.source_id,reference.item_id,reference.digest,reference.story_url) if isinstance(reference,BodyReference) else None
        fields=tuple((key,row[key]) for key in ('_source_id','_item_id','_kind','_note_digest','_feed_entry_key','url','_story_url') if key in row)
        return cls(fields,address,tuple(cls.capture(member) for member in row.get('_group_items',())) if members else ())

    def restore(self,store):
        result=dict(self.fields)
        if self.address:result['_body_ref']=BodyReference(store.body_store,*self.address)
        if self.members:result['_group_items']=[member.restore(store) for member in self.members]
        return result


@dataclass(frozen=True)
class Job:
    key: tuple
    snapshot: queue_handoff.Snapshot
    scope: queue_handoff.Scope
    source_id: str
    view: str
    raw: bool
    selected: int
    visible: int
    prefetch: int
    bookmark: Bookmark | None
    shift: int = 0
    matches: bytes | None = None
    groups: tuple = ()
    top: int | None = None
    cancelled: threading.Event = field(default_factory=threading.Event,compare=False)

    def check(self):
        if self.cancelled.is_set():raise Cancelled()


class Cancelled(Exception):pass


@dataclass(frozen=True)
class Result:
    job: Job
    selected: int
    pages: tuple
    error: str = ''


@dataclass(frozen=True)
class Ready:
    ready: bool
    selected: int
    error: str = ''
    key: tuple | None = None


def window(selected,total,visible,prefetch,top=None):
    first=viewport_start(selected,total,visible,top)
    visible_stop=min(total,first+visible)
    selected_stop=min(total,selected+prefetch+1)
    if first<=selected<=visible_stop:
        return range(first,max(visible_stop,selected_stop))
    return chain(range(first,visible_stop),range(selected,selected_stop))


def starts(selected,total,visible,prefetch,top=None):
    return tuple(sorted({index//queue_store.PAGE_SIZE*queue_store.PAGE_SIZE
                         for index in window(selected,total,visible,prefetch,top)}))


class Pages:
    """One active + one replaceable pending job, one result, one read handle."""
    def __init__(self,uri,store,deduplicate,*,pin=None,connect=None,prepare=None):
        self.store,self.deduplicate,self._uri,self._pin=store,deduplicate,uri,pin
        self._prior_required=store.require_cached
        store.require_cached=True
        self.owner=threading.get_ident()
        self._connect=connect or (lambda:sqlite3.connect(uri,uri=True,timeout=0))
        self._prepare=prepare or self._read
        self._condition=threading.Condition()
        self._handle_lock=threading.Lock()
        self._connection=None
        self._pending=self._active=self._result=self._job=None
        self._closed=False
        self._failure=''
        self._last_rows=None
        self._brief_key=None
        self._brief_rows=()
        self.received,self.stopped,self.connection_closed=threading.Event(),threading.Event(),threading.Event()
        self.started=self.completed=self.cancelled=self.failed=0
        self.thread=threading.Thread(target=self._run,name='Metadata pages',daemon=False)
        try:self.thread.start()
        except BaseException:
            store.require_cached=self._prior_required
            if pin is not None:pin.close()
            raise

    @staticmethod
    def supported(rows):return isinstance(rows,(queue_store.QueueRows,queue_search.MatchedRows))

    @staticmethod
    def source_rows(rows):return rows.rows if isinstance(rows,queue_search.MatchedRows) else rows

    def _interrupt(self):
        with self._handle_lock:
            if self._connection is not None:self._connection.interrupt()

    def cancel(self):
        with self._condition:
            for job in (self._pending,self._active,self._job):
                if job is not None:job.cancelled.set()
            self._pending=self._result=self._job=None
            self.received.clear()
        self._interrupt()

    def ensure_brief(self, snapshot, selected):
        """Load one short Brief in the same owned reader as ordinary pages."""
        if threading.get_ident()!=self.owner or not self.store.connection.in_transaction:
            raise ValueError('Brief handoff requires a pinned UI read frame')
        scope=queue_handoff.Scope.from_store(self.store)
        if not snapshot.valid_for(scope):raise ValueError('Brief requires a matched live scope')
        key=(brief.VIEW,row_epoch(snapshot.mark),scope.settings,scope.include_filtered,scope.cutoff//60)
        if key==self._brief_key:
            return self._brief_rows,Ready(True,selected,key=key)
        self._brief_key,self._brief_rows=None,()
        with self._condition:
            result=self._result
            if result is not None and result.job.key==key:
                if result.error:
                    return (),Ready(False,selected,result.error,key)
                self._result=self._job=None
                self.received.clear()
                self._brief_key=key
                self._brief_rows=tuple(thaw(row,self.store) for row in result.pages[0][1])
                return self._brief_rows,Ready(True,selected,key=key)
            if self._failure:return (),Ready(False,selected,self._failure,key)
            if self._job is not None and self._job.key==key:return (),Ready(False,selected,key=key)
        self.cancel()
        job=Job(key,snapshot,scope,'',brief.VIEW,False,0,1,0,None)
        with self._condition:
            if self._closed:return (),Ready(False,selected,'Cached item reader is closed. Restart the dashboard.',key)
            self._pending=self._job=job
            self._condition.notify()
        return (),Ready(False,selected,key=key)

    def ensure(self,rows,selected,visible,snapshot,*,previous=None,ticket=None,prefetch=6,shift=0,top=None):
        if threading.get_ident()!=self.owner:raise RuntimeError('metadata UI owner changed')
        if not self.store.connection.in_transaction:raise ValueError('metadata handoff requires a pinned read frame')
        source=self.source_rows(rows)
        selected=min(max(0,selected),max(0,len(rows)-1))
        scope=queue_handoff.Scope.from_store(self.store)
        if not snapshot.valid_for(scope):raise ValueError('metadata requires a matched live scope')
        bookmark=Bookmark.capture(previous,members=isinstance(rows,queue_search.MatchedRows)) if previous else None
        if previous:
            try:
                found=(rows.find_index(previous,hint=selected-shift,ticket=ticket) if isinstance(rows,queue_store.QueueRows)
                          else rows.find_index(previous))
                if found is not None:selected=min(max(0,found+shift),max(0,len(rows)-1))
                bookmark=None
            except queue_store.MetadataPending:pass
        positions=starts(selected,len(rows),visible,prefetch,top)
        identity=(source.source_id,source.view,source.raw,
                  (rows._identity,len(rows.identities)) if isinstance(rows,queue_search.MatchedRows) else None)
        # Navigation within an already requested window must not cancel the
        # same page repeatedly. Bookmarks still require their exact ordinal.
        key=(row_epoch(snapshot.mark),source.token,identity,positions,
             (selected,top) if bookmark else None,visible,prefetch,bookmark,shift)
        if bookmark is None and all(rows.cached_item(index) is not None
                                    for index in window(selected,len(rows),visible,prefetch,top)):
            self.cancel()
            return Ready(True,selected,key=key)
        with self._condition:
            result=self._result
            if result is not None and result.job.key==key:
                self._result=None
                self.received.clear()
                if result.error:
                    self._result=result
                    return Ready(False,selected,result.error,key)
                if result.job.snapshot.valid_for(scope) and result.job.scope.same_policy(scope):
                    self._install(rows,result)
                    self._job=None
                    return Ready(True,result.selected if bookmark else selected,key=key)
                self._job=None
            if self._failure:return Ready(False,selected,self._failure,key)
            if self._job is not None and self._job.key==key:
                return Ready(False,selected,key=key)
        self.cancel()
        matches=rows.identities.tobytes() if isinstance(rows,queue_search.MatchedRows) else None
        groups=tuple((identity,tuple(values)) for identity,values in rows.groups.items()) if matches is not None else ()
        job=Job(key,snapshot,scope,source.source_id,source.view,source.raw,selected,visible,prefetch,bookmark,shift,matches,groups,top)
        with self._condition:
            if self._closed:return Ready(False,selected,'Cached item reader is closed. Restart the dashboard.',key)
            self._pending=self._job=job
            self._condition.notify()
        return Ready(False,selected,key=key)

    def _install(self,rows,result):
        if self._last_rows is not None and isinstance(self._last_rows,queue_search.MatchedRows):
            self._last_rows._page_loans.clear()
        self.store._page_loans.clear()
        self._last_rows=rows
        if isinstance(rows,queue_search.MatchedRows):
            rows._pages.clear()
            rows._bytes=0
            rows._token=rows.rows.token
            rows._page_loans.clear()
        for start,records,edges in result.pages:
            data=tuple(thaw(row,self.store) for row in records)
            self.store._decoded_rows+=sum(len(row.members) if row.members else 1 for row in records)
            self.store._page_queries+=1
            if isinstance(rows,queue_store.QueueRows):
                self.store.cache_page(rows,start,data,edges)
                self.store._page_loans[rows.token,start]=data
            else:
                rows._page_loans[start]=data

    def _read(self,connection,job):
        job.check()
        connection.execute('BEGIN').close()
        bodies=store=None
        try:
            if row_epoch(queue_handoff.read_mark(connection))!=row_epoch(job.snapshot.mark):return None
            bodies=BodyStore(connection,max_bytes=0,max_entries=0)
            store=queue_store.QueueStore(connection,[],bodies,settings=job.scope.settings,deduplicate=self.deduplicate,
                                         max_pages=0,max_bytes=0)
            store.include_filtered,store.cutoff=job.scope.include_filtered,job.scope.cutoff
            store._counts=job.snapshot.count_values()
            if job.view==brief.VIEW:
                data=store.brief_items(job.scope.cutoff+brief.WINDOW,check=job.check)
                return Result(job,0,((0,tuple(freeze(row,job.check) for row in data),()),))
            rows=store.rows(source_id=job.source_id,view=job.view,raw=job.raw)
            if job.matches is not None:
                identities=array('q');identities.frombytes(job.matches)
                rows=queue_search.MatchedRows(rows,identities,dict(job.groups))
            selected=job.selected
            if job.bookmark:
                previous=job.bookmark.restore(store)
                found=rows.find_index(previous,hint=selected) if isinstance(rows,queue_store.QueueRows) else rows.find_index(previous)
                if found is not None:selected=max(0,found+job.shift)
            selected=min(selected,max(0,len(rows)-1))
            pages=[]
            for start in starts(selected,len(rows),job.visible,job.prefetch,job.top):
                job.check()
                if isinstance(rows,queue_store.QueueRows):data,edges=store.read_page(rows,start)
                else:data,edges=rows.read_page(start),()
                if len(data)!=min(queue_store.PAGE_SIZE,len(rows)-start):raise ValueError('metadata page lost members')
                pages.append((start,tuple(freeze(row,job.check) for row in data),edges))
            job.check()
            return Result(job,selected,tuple(pages))
        finally:
            if store is not None:store.close()
            if bodies is not None:bodies.close()
            connection.rollback()

    def _run(self):
        connection=None
        try:
            connection=self._connect()
            connection.execute('PRAGMA query_only=ON').close()
            connection.execute('PRAGMA busy_timeout=0').close()
            def authorize(action,table,column,*_):
                return sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_READ and table=='items' and column=='data' else sqlite3.SQLITE_OK
            connection.set_authorizer(authorize)
            with self._handle_lock:self._connection=connection
            while True:
                with self._condition:
                    self._condition.wait_for(lambda:self._closed or self._pending is not None)
                    if self._closed:break
                    job=self._active=self._pending
                    self._pending=None
                self.started+=1
                connection.set_progress_handler(lambda:int(job.cancelled.is_set()),1000)
                try:
                    result=self._prepare(connection,job)
                except (Cancelled,sqlite3.Error) as error:
                    code=getattr(error,'sqlite_errorcode',0)&255
                    result=None if job.cancelled.is_set() or code in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED) else Result(job,job.selected,(),'Cached items unavailable. r Reloads; q quits.')
                except Exception:
                    result=Result(job,job.selected,(),'Cached items unavailable. r Reloads; q quits.')
                finally:
                    connection.set_progress_handler(None,0)
                with self._condition:
                    if job.cancelled.is_set():self.cancelled+=1
                    elif result is None:
                        self.cancelled+=1
                        if self._job is job:self._job=None
                    else:
                        self._result=result
                        self.failed+=bool(result.error)
                        self.completed+=not result.error
                    self._active=None
                    self.received.set()
                del job,result
        except Exception:
            with self._condition:
                self._failure='Cached item reader unavailable. Restart the dashboard.'
                self.received.set()
        finally:
            with self._handle_lock:self._connection=None
            try:
                if connection is not None:connection.close()
            except Exception:
                self._failure='Cached item reader could not close its cache handle.'
            else:
                self.connection_closed.set()
                if self._pin is not None:self._pin.close()
            finally:self.stopped.set()

    def close(self,timeout=.25):
        with self._condition:
            self._closed=True
            for job in (self._active,self._pending,self._job):
                if job is not None:job.cancelled.set()
            self._pending=self._result=self._job=None
            self._condition.notify()
        self._interrupt()
        self.thread.join(timeout)
        self.store._page_loans.clear()
        if isinstance(self._last_rows,queue_search.MatchedRows):self._last_rows._page_loans.clear()
        self._last_rows=None
        self.store.require_cached=self._prior_required
        return self.stopped.is_set() and self.connection_closed.is_set()
