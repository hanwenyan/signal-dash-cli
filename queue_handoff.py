"""Versioned metadata handoff for the dashboard's leased queued writer.

All runtime mutations use the same leased writer session. Reader frames
require a query-only connection and release their read
transaction before waiting for input. A mismatched mark/scope yields False;
the host must not query new rows or bodies for that frame. Never install an old
snapshot just because its write receipt itself was successful.
"""
from contextlib import contextmanager
from dataclasses import dataclass, replace
import hashlib
import math
import json
import sqlite3
import threading
from uuid import uuid4

import cache_projection
import queue_store
import source_groups
import read_priority
from cache_snapshot import PreparedItems


TABLE='cache_write_epoch'
SCHEMA=f'''CREATE TABLE {TABLE} (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), session TEXT NOT NULL,
    revision INTEGER NOT NULL, items_revision INTEGER NOT NULL, content_revision INTEGER NOT NULL)'''
MAX_STATE_BYTES=1024*1024
SOURCE_PROOF_BYTES=1024*1024


@dataclass(frozen=True)
class Mark:
    session: str
    revision: int
    items_revision: int
    content_revision: int

    def __post_init__(self):
        if (not isinstance(self.session,str) or len(self.session)!=32
                or any(character not in '0123456789abcdef' for character in self.session)
                or any(type(value) is not int for value in (self.revision,self.items_revision,self.content_revision))
                or not 0<=self.content_revision<=self.items_revision<=self.revision<(1<<63)):
            raise ValueError('invalid writer commit mark')


def read_mark(connection):
    row=connection.execute(f'SELECT session,revision,items_revision,content_revision FROM {TABLE} WHERE singleton=1').fetchone()
    if row is None:raise ValueError('writer session is not initialized')
    return Mark(*row)


@dataclass(frozen=True)
class Applied:
    mark: Mark
    value: bool | None

    def __post_init__(self):
        if not isinstance(self.mark,Mark) or self.value is not None and type(self.value) is not bool:
            raise ValueError('handoff mutations must return only a boolean or None')


@dataclass(frozen=True)
class Session:
    key: str

    @classmethod
    def start(cls,connection):
        if connection.in_transaction:raise ValueError('writer session requires an idle connection')
        row=connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(TABLE,)).fetchone()
        if row is not None and cache_projection.normalized(row[0] or '')!=cache_projection.normalized(SCHEMA):
            raise ValueError('Reserved writer epoch table has an unknown definition; it was not replaced')
        key=uuid4().hex
        with connection:
            if row is None:connection.execute(SCHEMA)
            connection.execute(f'''INSERT INTO {TABLE} VALUES(1,?,0,0,0)
                ON CONFLICT(singleton) DO UPDATE SET session=excluded.session,
                revision=0,items_revision=0,content_revision=0''',(key,))
        return cls(key)

    def observe(self,connection):
        mark=read_mark(connection)
        if mark.session!=self.key:raise ValueError('writer session changed')
        return Applied(mark,None)

    def operation(self,write,*,items_changed=True,content_changed=False):
        """Wrap a job inside SerialWrites' outer transaction; never commit here."""
        if not callable(write) or type(items_changed) is not bool or type(content_changed) is not bool:
            raise ValueError('invalid handoff mutation')
        if content_changed and not items_changed:raise ValueError('content changes require item invalidation')
        def apply(connection):
            if not read_mark(connection).session==self.key:raise ValueError('writer session changed')
            value=write(connection)
            if value is not None and type(value) is not bool:raise ValueError('unsupported handoff mutation result')
            changed=items_changed and value is not False
            row=connection.execute(f'''UPDATE {TABLE} SET revision=revision+1,
                items_revision=CASE WHEN ? THEN revision+1 ELSE items_revision END,
                content_revision=CASE WHEN ? THEN revision+1 ELSE content_revision END
                WHERE singleton=1 AND session=? AND revision<?
                RETURNING session,revision,items_revision,content_revision''',
                (changed,changed and content_changed,self.key,(1<<63)-1)).fetchone()
            if row is None:raise ValueError('writer session changed or exhausted its revision counter')
            return Applied(Mark(*row),value)
        return apply


@dataclass(frozen=True)
class Scope:
    settings: tuple
    include_filtered: bool
    cutoff: float

    def __post_init__(self):
        if (not isinstance(self.settings,tuple) or type(self.include_filtered) is not bool
                or not _finite(self.cutoff)):
            raise ValueError('invalid queue scope')
        for policy in self.settings:
            if (not isinstance(policy,queue_store.SourcePolicy) or
                    not all(isinstance(value,str) for value in (policy.identity,policy.group)) or
                    type(policy.rank) is not int or type(policy.mail) is not bool or type(policy.local) is not bool or
                    type(policy.overview) is not bool or type(policy.curate) is not bool or type(policy.imported) is not bool or
                    any(not isinstance(values,tuple) or not all(isinstance(value,str) for value in values)
                        for values in (policy.titles,policy.authors,policy.categories))):
                raise ValueError('queue policies must contain immutable values')

    @classmethod
    def from_store(cls,store):
        return cls(tuple(store.settings),store.include_filtered,store.cutoff)

    def same_policy(self,other):
        return isinstance(other,Scope) and (self.settings,self.include_filtered)==(other.settings,other.include_filtered)


@dataclass(frozen=True)
class Boundary:
    cutoff: float
    inclusive: bool

    def __post_init__(self):
        if not _finite(self.cutoff) or type(self.inclusive) is not bool:
            raise ValueError('invalid Today boundary')


def _finite(value):
    if type(value) not in (int,float):return False
    try:return math.isfinite(value)
    except OverflowError:return False


def _freeze_counts(counts):
    result=[]
    size=0
    if not isinstance(counts,tuple) or len(counts)!=2:raise ValueError('invalid queue counts')
    for mapping,width in zip(counts,(4,2)):
        if not isinstance(mapping,dict) or any(not isinstance(key,str) for key in mapping):
            raise ValueError('invalid queue count map')
        entries=[]
        for key,values in sorted(mapping.items()):
            if (not isinstance(key,str) or not isinstance(values,tuple) or len(values)!=width
                    or any(type(value) is not int or not 0<=value<(1<<63) for value in values)):
                raise ValueError('invalid queue count entry')
            size+=4*len(key)+64+32*width
            if size>MAX_STATE_BYTES:raise ValueError('queue state exceeds its metadata budget')
            entries.append((key,values))
        result.append(tuple(entries))
    return tuple(result)


@dataclass(frozen=True)
class ReadChange:
    base: Mark
    keys: tuple

    def __post_init__(self):
        if (not isinstance(self.base,Mark) or not isinstance(self.keys,tuple) or not self.keys or
                any(not isinstance(key,tuple) or len(key)!=2 or not all(isinstance(value,str) for value in key)
                    for key in self.keys) or len(set(self.keys))!=len(self.keys) or
                4*len(json.dumps(self.keys))>64*1024):
            raise ValueError('invalid bounded read-change addresses')

    @property
    def restriction(self):return _FLAG_STORIES

    @property
    def arguments(self):return (json.dumps(self.keys),)


@dataclass(frozen=True)
class Snapshot:
    mark: Mark
    scope: Scope
    counts: tuple
    boundary: Boundary | None
    read_change: ReadChange | None = None
    alternate_counts: tuple | None = None
    alternate_boundary: Boundary | None = None

    def __post_init__(self):
        if (not isinstance(self.mark,Mark) or not isinstance(self.scope,Scope) or
                self.boundary is not None and not isinstance(self.boundary,Boundary) or
                not isinstance(self.counts,tuple) or len(self.counts)!=2):
            raise ValueError('invalid queue snapshot')
        if (self.alternate_boundary is not None and not isinstance(self.alternate_boundary,Boundary) or
                self.alternate_counts is None and self.alternate_boundary is not None):
            raise ValueError('invalid alternate queue forecast')
        for counts in (self.counts, self.alternate_counts):
            if counts is None:continue
            if not isinstance(counts,tuple) or len(counts)!=2:raise ValueError('invalid alternate queue counts')
            maps=[]
            for entries in counts:
                if (not isinstance(entries,tuple) or any(not isinstance(entry,tuple) or len(entry)!=2 for entry in entries)):
                    raise ValueError('queue counts must be immutable entries')
                maps.append(dict(entries))
            if _freeze_counts(tuple(maps))!=counts:
                raise ValueError('queue counts must have unique sorted keys')
        if not self.valid_for(self.scope):raise ValueError('queue forecast has already expired')
        change=self.read_change
        if change is not None and (not isinstance(change,ReadChange) or change.base.session!=self.mark.session or
                change.base.revision>=self.mark.revision or change.base.content_revision!=self.mark.content_revision):
            raise ValueError('read-change chain does not match the queue epoch')

    def valid_for(self,wanted):
        return (self.scope.same_policy(wanted) and wanted.cutoff>=self.scope.cutoff and
                (self.boundary is None or wanted.cutoff<self.boundary.cutoff or
                 self.boundary.inclusive and wanted.cutoff==self.boundary.cutoff))

    def count_values(self):
        return tuple(dict(entries) for entries in self.counts)

    def for_scope(self,wanted):
        """Select a certified filter mode without reading or changing its epoch."""
        if self.valid_for(wanted):return self
        if self.alternate_counts is None:return None
        scope=Scope(self.scope.settings,not self.scope.include_filtered,self.scope.cutoff)
        boundary=self.alternate_boundary
        if (not scope.same_policy(wanted) or wanted.cutoff<scope.cutoff or boundary is not None and
                not (wanted.cutoff<boundary.cutoff or boundary.inclusive and wanted.cutoff==boundary.cutoff)):
            return None
        return Snapshot(self.mark,scope,self.alternate_counts,boundary,self.read_change,
                        self.counts,self.boundary)


def _next_boundary(connection,scope,*,both=False):
    return _boundary(connection,scope,both=True) if both else _boundary(connection,scope)


def _boundary(connection,scope,restriction='',arguments=(),*,both=False):
    if type(both) is not bool:raise ValueError('paired forecast mode must be boolean')
    query=queue_store.plan(scope.settings,view='today',include_filtered=True if both else scope.include_filtered,cutoff=scope.cutoff)
    base=query.base
    if restriction:
        # Same bounded integer-primary-key access as targeted flag counts.
        # Resolve affected story peers before evaluating configured policies.
        base=base.replace(f'AND i.queue_version = {queue_store.PROJECTION_VERSION}',
            f'AND i.queue_version = {queue_store.PROJECTION_VERSION}'+restriction)
        base=base.replace('FROM items i CROSS JOIN configured','FROM items i NOT INDEXED CROSS JOIN configured')
    # Today binds its two cutoff parameters after source/filter parameters;
    # a story restriction belongs before those membership parameters.
    parameters=query.arguments[:-2]+arguments+query.arguments[-2:]
    if both:
        current='1' if scope.include_filtered else 'allowed'
        other='allowed' if scope.include_filtered else '1'
        sql=base+''', boundary_rows AS MATERIALIZED (SELECT queue_until,
            queue_until=queue_time AS inclusive,(reason='' OR saved=1) AS allowed
            FROM eligible WHERE is_local=0 AND queue_until IS NOT NULL)'''
        for name,visible in (('current_boundary',current),('other_boundary',other)):
            sql+=f''', {name} AS MATERIALIZED (SELECT queue_until,MIN(inclusive) AS inclusive FROM boundary_rows
                WHERE {visible} GROUP BY queue_until ORDER BY queue_until LIMIT 1)'''
        sql+=''' SELECT (SELECT queue_until FROM current_boundary),(SELECT inclusive FROM current_boundary),
                       (SELECT queue_until FROM other_boundary),(SELECT inclusive FROM other_boundary)'''
        cursor=connection.execute(sql,parameters)
        try:row=cursor.fetchone()
        finally:cursor.close()
        return tuple(Boundary(row[index],bool(row[index+1])) if row[index] is not None else None for index in (0,2))
    cursor=connection.execute(base+''' SELECT queue_until,MIN(queue_until=queue_time)
        FROM eligible WHERE is_local=0 AND queue_until IS NOT NULL
        GROUP BY queue_until ORDER BY queue_until LIMIT 1''',parameters)
    try:row=cursor.fetchone()
    finally:cursor.close()
    return Boundary(row[0],bool(row[1])) if row else None


@dataclass(frozen=True)
class CountDelta:
    base: Snapshot
    scope: Scope
    restriction: str
    arguments: tuple
    counts: tuple
    read_only: bool
    keys: tuple
    forward: bool
    boundary: Boundary | None
    boundary_known: bool
    alternate_counts: tuple | None = None
    alternate_boundary: Boundary | None = None


@dataclass(frozen=True)
class SourceProof:
    base: Snapshot
    scope: Scope
    source_id: str
    document: str
    flags: str


def _source_document(prepared):
    """One bounded metadata document; duplicate IDs keep the writer's last row."""
    records,used={},2
    for row in prepared.rows:
        values=(row.identity,*(row.projection[index] for index in queue_store._MEMBERSHIP_INDICES))
        if sum(len(value) for value in values if isinstance(value,str))*12+256>SOURCE_PROOF_BYTES:
            return None
        encoded=json.dumps(values)
        prior=records.get(row.identity)
        used+=len(encoded)+1-(len(prior)+1 if prior is not None else 0)
        if used>SOURCE_PROOF_BYTES:return None
        records[row.identity]=encoded
    return '['+','.join(records.values())+']'


def _source_flags(connection,source_id,document):
    """Certify complete native metadata equality and exact integer flag state.

    REALs are compared in SQLite, not serialized/rounded into a signature.
    Only IDs/integer flags leave SQLite. No article JSON or summary is read.
    """
    if sqlite3.sqlite_version_info<(3,44,0) or not cache_projection.source_triggers_known(connection):return None
    fields=('item_id',*queue_store._MEMBERSHIP_FIELDS)
    expected=','.join(f"json_extract(value,'$[{index}]') AS {field}" for index,field in enumerate(fields))
    matches=' AND '.join(f'i.{field} IS e.{field}' for field in fields)
    sql=(f'WITH expected AS MATERIALIZED (SELECT {expected} FROM json_each(?)), '
         'actual AS NOT MATERIALIZED (SELECT rowid AS ident,item_id,read,saved,hidden,'+
         ','.join(queue_store._MEMBERSHIP_FIELDS)+' FROM items WHERE source_id=?) '
         'SELECT CASE WHEN (SELECT COUNT(*) FROM actual)=(SELECT COUNT(*) FROM expected) '
         'AND NOT EXISTS (SELECT 1 FROM expected e LEFT JOIN actual i ON i.item_id=e.item_id '
         f'WHERE i.ident IS NULL OR NOT ({matches})) THEN '
         "(SELECT CASE WHEN COALESCE(MIN(typeof(read)='integer' AND typeof(saved)='integer' "
         "AND typeof(hidden)='integer'),1)=1 AND COALESCE(SUM(6*length(CAST(item_id AS BLOB))+128),0)<=? "
         'THEN json_group_array(json_array(item_id,read,saved,hidden) ORDER BY item_id) END FROM actual) END')
    cursor=connection.execute(sql,(document,source_id,SOURCE_PROOF_BYTES))
    try:payload=cursor.fetchone()[0]
    finally:cursor.close()
    return hashlib.sha256(payload.encode()).hexdigest() if payload is not None else None


def _delta_boundary(connection,scope,delta,*,forecast=None,after=None,after_known=False):
    """Certify an unaffected global expiry from complete affected-story bounds.

    Removing the earliest affected expiry may expose another source's date,
    or change a day-only/exact tie. Those ambiguous cases keep the full oracle.
    """
    full=forecast or (lambda:_next_boundary(connection,scope))
    if not delta.boundary_known:return full()
    old=delta.base.boundary
    if not after_known:after=_boundary(connection,scope,delta.restriction,delta.arguments)
    if old is None:return after
    before=delta.boundary
    if before is not None and before.cutoff<=old.cutoff and before!=after:
        if after is None or after.cutoff>old.cutoff or after.cutoff==old.cutoff and after.inclusive and not old.inclusive:
            return full()
    if after is None or old.cutoff<after.cutoff:return old
    if after.cutoff<old.cutoff:return after
    return Boundary(old.cutoff,old.inclusive and after.inclusive)


_FLAG_STORIES = f''' AND i.rowid IN (
    WITH targeted AS MATERIALIZED (
      SELECT i.rowid,i.queue_story FROM json_each(?) p JOIN items i
        ON i.source_id=json_extract(p.value,'$[0]') AND i.item_id=json_extract(p.value,'$[1]'))
    SELECT rowid FROM targeted UNION SELECT i.rowid FROM targeted t
      CROSS JOIN items i INDEXED BY items_queue_story ON i.queue_story=t.queue_story
      WHERE t.queue_story!='' AND i.hidden=0 AND i.queue_version={queue_store.PROJECTION_VERSION})'''


class Collector:
    """One bounded immutable count snapshot, owned by the writer thread."""
    def __init__(self):self._owner,self._last=None,None

    def before_source(self,connection,source_id,prepared,*,include_filtered,cutoff):
        last=self._last
        if last is None or not isinstance(prepared,PreparedItems) or prepared.source_id!=source_id:
            return None
        if self._owner!=threading.get_ident():raise RuntimeError('source proof changed owner')
        wanted=Scope(last.scope.settings,include_filtered,cutoff)
        if (prepared.projection_version!=queue_store.PROJECTION_VERSION or not last.valid_for(wanted)
                or read_mark(connection)!=last.mark):return None
        physical=last.count_values()[0]
        if source_id not in physical or 2*max(physical[source_id][0],len(prepared))>=sum(row[0] for row in physical.values()):
            return None
        try:
            document=_source_document(prepared)
            flags=_source_flags(connection,source_id,document) if document is not None else None
        except (sqlite3.Error,ValueError,TypeError):
            return None
        return SourceProof(last,wanted,source_id,document,flags) if flags is not None else None

    def _same_source_counts(self,connection,mark,scope,proof):
        last=self._last
        if (not isinstance(proof,SourceProof) or proof.base is not last or
                last.mark.session!=mark.session or mark.revision!=last.mark.revision+1 or
                mark.items_revision!=mark.revision or mark.content_revision!=mark.revision or
                not proof.scope.same_policy(scope) or not last.valid_for(scope)):
            return False
        try:
            return _source_flags(connection,proof.source_id,proof.document)==proof.flags
        except (sqlite3.Error,ValueError,TypeError):
            return False  # A missing optional certificate keeps the full oracle.

    def before_flags(self,connection,keys,*,include_filtered,cutoff,read_only=False,forward=False):
        """Capture complete affected stories inside the owner's write transaction.

        Only reuse the previous committed packet at its exact epoch/policy and
        live Today forecast. Large target lists use the ordinary full recount.
        No original article JSON or UI objects enter this count hint.
        """
        last=self._last
        if last is None:return None
        if self._owner!=threading.get_ident():raise RuntimeError('count delta changed owner')
        wanted=Scope(last.scope.settings,include_filtered,cutoff)
        if not last.valid_for(wanted) or read_mark(connection)!=last.mark:return None
        if (not isinstance(keys,tuple) or not keys or any(not isinstance(key,tuple) or len(key)!=2 or
                not all(isinstance(value,str) for value in key) for key in keys)):
            return None
        document=json.dumps(tuple(dict.fromkeys(keys)))
        if 4*len(document)>64*1024:return None
        other=Scope(wanted.settings,not wanted.include_filtered,wanted.cutoff)
        alternate=last.for_scope(other)
        values=queue_store.count_values(connection,wanted.settings,wanted.cutoff,
            _FLAG_STORIES,(document,),include_filtered=wanted.include_filtered,rowid_lookup=True,both=alternate is not None)
        counts=_freeze_counts(values[0] if alternate is not None else values)
        alternate_counts=_freeze_counts(values[1]) if alternate is not None else None
        # Two targeted forecasts are not cheaper than one full forecast when
        # the affected duplicate scope already covers half the unhidden archive.
        small=(not read_only and 2*sum(values[0] for _,values in counts[0])<
               sum(values[0] for _,values in last.counts[0]))
        boundary=alternate_boundary=None
        if small:
            if alternate is not None:boundary,alternate_boundary=_boundary(connection,wanted,_FLAG_STORIES,(document,),both=True)
            else:boundary=_boundary(connection,wanted,_FLAG_STORIES,(document,))
        return CountDelta(last,wanted,_FLAG_STORIES,(document,),counts,bool(read_only),
                          tuple(dict.fromkeys(keys)),bool(forward),boundary,small,alternate_counts,alternate_boundary)

    def capture(self,connection,applied,scope,*,delta=None,preview=False):
        with self.frame(connection,applied,scope,delta=delta,preview=preview) as result:
            return result

    @contextmanager
    def frame(self,connection,applied,scope,*,delta=None,preview=False,prepared=None):
        """Collect additional metadata under the same pinned, read-only epoch.

        A scope resolver runs inside that transaction, so committed author
        preferences and their count policy cannot come from different reads.
        Neither resolver nor context may write or retain a live SQLite handle.
        Preview borrows an already read-only write transaction without closing
        it or adopting its candidate. Post-commit reuse still checks the exact
        live mark and resolved scope before installing any prepared counts.
        """
        owner=threading.get_ident()
        if self._owner is not None and self._owner!=owner:raise RuntimeError('state collector changed thread owner')
        self._owner=owner
        if not isinstance(applied,Applied) or not (isinstance(scope,Scope) or callable(scope)):
            raise ValueError('invalid handoff state request')
        if type(preview) is not bool:raise ValueError('invalid state preview mode')
        if connection.in_transaction!=preview:
            raise ValueError('state preview requires an active transaction' if preview else
                             'state capture requires an idle connection')
        if connection.execute('PRAGMA query_only').fetchone()[0]!=1:raise ValueError('state capture requires read-only mode')
        if not preview:connection.execute('BEGIN').close()
        try:
            mark=read_mark(connection)
            if mark!=applied.mark:raise ValueError('committed writer mark changed before state capture')
            scope=scope(connection) if callable(scope) else scope
            if not isinstance(scope,Scope):raise ValueError('scope resolver did not return immutable queue policy')
            last=self._last
            # Only an exact committed mark and policy can reuse a preview.
            # Never publish it during preparation or trust it across writes.
            basis=(prepared if isinstance(prepared,Snapshot) and prepared.mark==mark and prepared.scope==scope else last)
            selected=basis.for_scope(scope) if basis is not None else None
            other=Scope(scope.settings,not scope.include_filtered,scope.cutoff)
            alternate=basis.for_scope(other) if basis is not None else None
            alternate_counts=alternate_boundary=None
            read_change=None
            if (selected is not None and selected.mark.session==mark.session and
                    selected.mark.items_revision==mark.items_revision):
                counts,boundary=selected.counts,selected.boundary
                read_change=selected.read_change
                if alternate is not None:alternate_counts,alternate_boundary=alternate.counts,alternate.boundary
            elif self._same_source_counts(connection,mark,scope,delta):
                counts,boundary=last.counts,last.boundary
                if alternate is not None:alternate_counts,alternate_boundary=alternate.counts,alternate.boundary
                # Bodies/order still changed. Never carry a read-only page
                # reuse chain through a source-content commit.
            elif (isinstance(delta,CountDelta) and delta.base is last and
                    delta.base.mark.session==mark.session and mark.revision==delta.base.mark.revision+1 and
                    mark.content_revision==delta.base.mark.content_revision and delta.scope.same_policy(scope) and
                    delta.base.valid_for(scope)):
                paired=alternate is not None and delta.alternate_counts is not None
                values=queue_store.count_values(connection,scope.settings,scope.cutoff,delta.restriction,
                    delta.arguments,include_filtered=scope.include_filtered,rowid_lookup=True,both=paired)
                after=values[0] if paired else values
                counts=_freeze_counts(queue_store.QueueStore._count_delta(
                    last.count_values(),tuple(dict(entries) for entries in delta.counts),after))
                forecasts=[]
                def forecast(index):
                    if not forecasts:
                        forecasts.append(_next_boundary(connection,scope,both=True) if paired else
                                         (_next_boundary(connection,scope),None))
                    return forecasts[0][index]
                after_boundaries=(_boundary(connection,scope,delta.restriction,delta.arguments,both=True)
                    if paired and not delta.read_only and delta.boundary_known else None)
                boundary=last.boundary if delta.read_only else _delta_boundary(connection,scope,delta,forecast=lambda:forecast(0),
                    after=after_boundaries[0] if after_boundaries else None,after_known=after_boundaries is not None)
                if paired:
                    after_alternate=values[1]
                    alternate_counts=_freeze_counts(queue_store.QueueStore._count_delta(alternate.count_values(),
                        tuple(dict(entries) for entries in delta.alternate_counts),after_alternate))
                    alternate_delta=replace(delta,base=alternate,scope=other,counts=delta.alternate_counts,
                        boundary=delta.alternate_boundary)
                    alternate_boundary=(alternate.boundary if delta.read_only else
                        _delta_boundary(connection,other,alternate_delta,forecast=lambda:forecast(1),
                            after=after_boundaries[1] if after_boundaries else None,after_known=after_boundaries is not None))
                if delta.forward:
                    prior=last.read_change
                    keys=tuple(dict.fromkeys((*(prior.keys if prior else ()),*delta.keys)))
                    if 4*len(json.dumps(keys))>64*1024:
                        prior,keys=None,delta.keys
                    read_change=ReadChange(prior.base if prior else last.mark,keys)
            else:
                values=queue_store.count_values(connection,scope.settings,scope.cutoff,
                    include_filtered=scope.include_filtered,both=True)
                counts,alternate_counts=map(_freeze_counts,values)
                boundary,alternate_boundary=_next_boundary(connection,scope,both=True)
            result=Snapshot(mark,scope,counts,boundary,read_change,alternate_counts,alternate_boundary)
            yield result
        finally:
            if not preview:connection.rollback()
        if not preview:self._last=result
        return result


class ReaderFrames:
    """Install only same-epoch metadata while a query-only read snapshot is pinned.

    False leaves current UI state untouched. The host must wait for matching
    state instead of issuing new row/body reads against a different revision.
    The host closes the frame before terminal output or input waits.
    """
    def __init__(self,store):self.store,self._mark,self._scope,self._snapshot=store,None,None,None

    @contextmanager
    def frame(self,snapshot,wanted):
        if not isinstance(snapshot,Snapshot) or not snapshot.valid_for(wanted):
            yield False
            return
        connection=self.store.connection
        if connection.in_transaction:raise ValueError('reader frame cannot join an existing transaction')
        if connection.execute('PRAGMA query_only').fetchone()[0]!=1:raise ValueError('reader frame requires a query-only connection')
        priority=read_priority.Turn()
        try:
            connection.execute('BEGIN').close()
            mark=read_mark(connection)
            if mark!=snapshot.mark:
                yield False
                return
            changed=(self._mark is None or self._mark.session!=mark.session or
                     self._mark.items_revision!=mark.items_revision or self._scope is None or not self._scope.same_policy(wanted))
            clock_changed=self._snapshot is not None and not self._snapshot.valid_for(wanted)
            if changed or self.store._counts is None:
                content=(self._mark is None or self._mark.session!=mark.session or
                         self._mark.content_revision!=mark.content_revision)
                change=snapshot.read_change
                reuse=(change is not None and self._mark is not None and self._mark.session==change.base.session and
                    change.base.revision<=self._mark.revision<mark.revision and not content and
                    self._scope is not None and self._scope.same_policy(wanted) and
                    self._snapshot is not None and self._snapshot.valid_for(wanted))
                pages=self.store._pages.copy() if reuse else None
                edges=self.store._page_edges.copy() if pages else None
                self.store.invalidate(content=content)
                self.store.settings,self.store.include_filtered,self.store.cutoff=wanted.settings,wanted.include_filtered,wanted.cutoff
                if pages:
                    try:
                        self.store._restore_read_pages(change,pages,edges,
                            tuple(view for view,_ in snapshot.counts[1] if source_groups.is_unread_view(view)))
                    except Exception:
                        self.store.invalidate(content=False)
                        raise
                self.store._counts=snapshot.count_values()
                self.store._today_counts_dirty=False
                self.store._publish_counts()
            elif clock_changed:
                # A fresh forecast can cross a date boundary without a write.
                # Invalidate Today membership even when its total is unchanged
                # (a duplicate representative or unread member may age out).
                self.store._invalidate_today()
                self.store.cutoff=wanted.cutoff
                self.store._counts=snapshot.count_values()
                self.store._today_counts_dirty=False
                self.store._publish_counts()
            else:
                # The forecast certifies unchanged complete Today membership,
                # including duplicate members, without a foreground recount.
                self.store.cutoff=wanted.cutoff
            self._mark,self._scope,self._snapshot=mark,wanted,snapshot
            yield True
        finally:
            try:connection.rollback()
            finally:priority.close()
