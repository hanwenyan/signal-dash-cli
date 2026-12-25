"""All UI cache mutation plans for one SerialWrites owner.

Freeze complete source updates on the source worker. Admission must not decode
them on the input thread. Other commands contain only IDs/preferences/receipts.
Helpers receive fresh worker-owned source dictionaries, never the UI's objects.
Only install State (including health/mutes) inside its matching ReaderFrames
epoch. A committed write alone does not authorize installing an older State.
The ui_writes owner and dashboard controller manage queue bounds, lease lifetime,
pending/exit behavior and matching event-loop/async-reader integration.
"""
from dataclasses import dataclass, field, replace
import math
import pickle
import sqlite3
import threading
from typing import BinaryIO, Callable
import weakref

import author_mutes
import cache_backend
from cache_snapshot import PreparedItems, PreparedRow
import flag_writes
import feed_identity
import financial_observations
from hide_undo import HideUndo
import queue_handoff
import queue_store
from refresh_errors import cache_error_message


STATE_FIELDS=tuple('_'+name for name in (
    'refreshed_at','checked_at','newest_at','item_count','error','request_key','etag','last_modified',
    'content_at','attempt_key','failures','feed_digest','newest_published','oldest_at','oldest_published',
    'dated_count','cache_available','date_available','date_notice','error_not_saved','finance_articles'))

MAX_REFRESH_BATCH_BYTES = 64 * 1024 * 1024


def _pairs(value):
    return (isinstance(value,tuple) and all(isinstance(pair,tuple) and len(pair)==2
            and all(isinstance(part,str) for part in pair) for pair in value))


@dataclass(frozen=True)
class Source:
    policy: queue_store.SourcePolicy  # Configured rules only; personal mutes load in the read frame.
    kind: str
    retain_unread: bool
    reddit_url: str = ''
    unread_days: int = 0

    def __post_init__(self):
        queue_handoff.Scope((self.policy,),False,0)
        if not self.policy.identity or not isinstance(self.kind,str) or not self.kind or type(self.retain_unread) is not bool:
            raise ValueError('invalid cache source identity/policy')
        if type(self.unread_days) is not int or self.unread_days<0:raise ValueError('invalid unread age limit')
        if not isinstance(self.reddit_url,str) or self.reddit_url and not author_mutes.supports(self.mapping()):
            raise ValueError('only a supported Reddit address is needed by cache author jobs')

    def mapping(self):
        # No credentials, Gmail query/path, SEC contact, media paths or UI state.
        return {'id':self.policy.identity,'type':self.kind,'url':self.reddit_url,
                'retain_unread':'True' if self.retain_unread else 'False','unread_days':str(self.unread_days)}


@dataclass(frozen=True)
class Catalog:
    sources: tuple[Source, ...]

    def __post_init__(self):
        if not isinstance(self.sources,tuple) or not all(isinstance(source,Source) for source in self.sources):
            raise ValueError('cache catalog must contain immutable sources')
        if len({source.policy.identity for source in self.sources})!=len(self.sources):
            raise ValueError('cache catalog source identities must be unique')

    @classmethod
    def freeze(cls,sources,settings,filter_values):
        configured={source['id']:source for source in sources if source.get('type')!='combined'}
        if len(configured)!=len(settings) or set(configured)!={policy.identity for policy in settings}:
            raise ValueError('queue policy and cache catalog disagree')
        result=[]
        for policy in settings:
            source=configured[policy.identity]
            authors=tuple(filter_values(source.get('_configured_exclude_authors',source.get('exclude_authors','[]'))))
            result.append(Source(replace(policy,authors=authors),source['type'],
                source.get('retain_unread','True')=='True',source.get('url','') if author_mutes.supports(source) else '',
                int(source.get('unread_days') or 0)))
        return cls(tuple(result))


@dataclass(frozen=True)
class Refresh:
    source_id: str
    items: PreparedItems | None
    request_key: str = ''
    etag: str = ''
    last_modified: str = ''
    attempt_key: str = ''
    feed_digest: str = ''
    finance_articles: str = ''
    retained_bytes: int = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if not all(isinstance(value,str) for value in (self.source_id,self.request_key,self.etag,
                self.last_modified,self.attempt_key,self.feed_digest,self.finance_articles)):
            raise ValueError('source refresh identity/validators must be immutable strings')
        size = 512 + sum(4*len(value)+64 for value in (self.source_id,self.request_key,
            self.etag,self.last_modified,self.attempt_key,self.feed_digest,self.finance_articles))
        object.__setattr__(self,'retained_bytes',size)
        if self.items is None:return
        prepared=self.items
        if (not isinstance(prepared,PreparedItems) or prepared.source_id!=self.source_id or
                not isinstance(prepared.rows,tuple) or type(prepared.summary_version) is not int or
                type(prepared.projection_version) is not int or
                not all(isinstance(value,str) for value in (prepared.newest_published,prepared.oldest_published)) or
                any(value is not None and (type(value) not in (int,float) or not math.isfinite(value))
                    for value in (prepared.newest_at,prepared.oldest_at)) or
                prepared.dated_count is not None and (type(prepared.dated_count) is not int or prepared.dated_count<0)):
            raise ValueError('source refresh requires matching prepared rows')
        # Do this once on the source worker, not again at UI admission. Check
        # structure/addresses only: do not decode or copy complete article JSON.
        for row in prepared.rows:
            if (not isinstance(row,PreparedRow) or not all(isinstance(value,str) for value in
                    (row.identity,row.data,row.summary,row.review_digest)) or not isinstance(row.projection,tuple)
                    or any(type(value) not in (str,int,float,type(None)) for value in row.projection)):
                raise ValueError('prepared refresh rows must be immutable values')
            if row.feed is not None and not feed_identity.valid_packet(row.feed):
                raise ValueError('prepared feed identity must contain only immutable metadata')
            if row.article is not None and not financial_observations.valid(row.article):
                raise ValueError('prepared article identity must contain only immutable metadata')
            # Conservative retained-memory accounting, computed once on the
            # source worker. Batch admission must not rescan/decode bodies.
            values = (row.identity,row.data,row.summary,row.review_digest,*row.projection,
                      *(row.feed or ()),*(row.article or ()))
            size += 512 + sum(4*len(value)+64 if isinstance(value,str) else 64 for value in values)
        object.__setattr__(self,'retained_bytes',size)

    @classmethod
    def freeze(cls,source_id,update):
        return cls(source_id,update.items,update.request_key,update.etag,update.last_modified,update.attempt_key,update.feed_digest,update.finance_articles)


@dataclass(frozen=True)
class Failure:
    source_id: str
    message: str
    attempt_key: str = ''

    def __post_init__(self):
        if not all(isinstance(value,str) for value in (self.source_id,self.message,self.attempt_key)) or len(self.message)>1024:
            raise ValueError('source error must contain bounded immutable fields')


@dataclass(frozen=True)
class StagedRefresh:
    """An owned, anonymous temporary file produced by a source worker."""
    source_id: str
    attempt_key: str
    stream: BinaryIO = field(repr=False, compare=False)
    release: Callable[[BinaryIO], None] = field(repr=False, compare=False)
    _finalize: weakref.finalize = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, '_finalize', weakref.finalize(self, self.release, self.stream))

    def close(self):
        self._finalize()

    def load(self):
        self.stream.seek(0)
        update = pickle.load(self.stream)
        if not isinstance(update, Refresh) or update.source_id != self.source_id:
            raise ValueError('staged refresh identity mismatch')
        return update


@dataclass(frozen=True)
class RefreshBatch:
    commands: tuple[Refresh | StagedRefresh | Failure, ...]

    def __post_init__(self):
        if (not isinstance(self.commands,tuple) or not self.commands or
                not all(isinstance(command,(Refresh,StagedRefresh,Failure)) for command in self.commands) or
                len({command.source_id for command in self.commands})!=len(self.commands)):
            raise ValueError('refresh batch requires unique immutable source results')
        if sum(command.retained_bytes for command in self.commands if isinstance(command,Refresh))>MAX_REFRESH_BATCH_BYTES:
            raise ValueError('refresh batch exceeds retained payload budget')


@dataclass(frozen=True)
class Undo:
    targets: tuple
    flag: str = 'hidden'

    def __post_init__(self):
        if not _pairs(self.targets) or self.flag not in {'hidden','read'}:
            raise ValueError('Undo requires immutable row identities')


@dataclass(frozen=True)
class ReadAll:
    """(source, item, story receipt) of every row unread when the user asked."""
    targets: tuple

    def __post_init__(self):
        if (not isinstance(self.targets,tuple) or not self.targets or any(not isinstance(target,tuple) or len(target)!=3
                or not all(isinstance(value,str) for value in target[:2]) or not isinstance(target[2],(str,type(None)))
                for target in self.targets)):
            raise ValueError('mark all read requires immutable row receipts')


@dataclass(frozen=True)
class Author:
    source_id: str
    author: str
    muted: bool

    def __post_init__(self):
        if not isinstance(self.source_id,str) or not isinstance(self.author,str) or not author_mutes.valid_author(self.author) or type(self.muted) is not bool:
            raise ValueError('invalid author preference command')


@dataclass(frozen=True)
class View:
    include_filtered: bool
    cutoff: float

    def __post_init__(self):
        queue_handoff.Scope((),self.include_filtered,self.cutoff)


@dataclass(frozen=True)
class Helpers:
    commit_refresh: object
    make_refresh: object
    record_error: object
    load_state: object

    def __post_init__(self):
        if not all(callable(value) for value in (self.commit_refresh,self.make_refresh,self.record_error,self.load_state)):
            raise ValueError('cache jobs require the existing trusted cache helpers')


@dataclass(frozen=True)
class Effect:
    kind: str
    source_id: str = ''
    count: int = 0
    error: str = ''
    targets: tuple = ()  # Hide receipt, or the restored first identity for Undo.
    sources: tuple = ()
    changed: bool = False
    refreshes: tuple = ()

    def __post_init__(self):
        if (self.kind not in {'refresh','failure','flag','undo','author','observe','refresh-batch','read-all'} or
                not isinstance(self.source_id,str) or type(self.count) is not int or self.count<0 or
                not isinstance(self.error,str) or len(self.error)>1024 or not _pairs(self.targets) or
                not isinstance(self.sources,tuple) or not all(isinstance(value,str) for value in self.sources) or
                type(self.changed) is not bool or not isinstance(self.refreshes,tuple) or
                any(not isinstance(value,Effect) or value.kind not in {'refresh','failure'} or value.refreshes
                    for value in self.refreshes) or self.refreshes and self.kind!='refresh-batch'):
            raise ValueError('invalid materialized cache effect')


@dataclass(frozen=True)
class Receipt:
    applied: queue_handoff.Applied
    effect: Effect

    def __post_init__(self):
        if not isinstance(self.applied,queue_handoff.Applied) or not isinstance(self.effect,Effect):
            raise ValueError('invalid cache action receipt')


@dataclass(frozen=True)
class State:
    queue: queue_handoff.Snapshot
    sources: tuple  # (source_id, ((allowed_field, string), ...))
    mutes: tuple  # (source_id, (author, ...))

    def __post_init__(self):
        if not isinstance(self.queue,queue_handoff.Snapshot):raise ValueError('cache state needs a queue snapshot')
        budget=0
        for entries,preferences in ((self.sources,False),(self.mutes,True)):
            if not isinstance(entries,tuple):
                raise ValueError('invalid source state entries')
            seen=set()
            for entry in entries:
                if not isinstance(entry,tuple) or len(entry)!=2 or not isinstance(entry[0],str) or entry[0] in seen:
                    raise ValueError('invalid source state identity')
                identity,values=entry
                seen.add(identity)
                if not isinstance(values,tuple):raise ValueError('source state must be immutable')
                if preferences:
                    if len(values)>author_mutes.MAX_MUTES or any(not isinstance(value,str) or author_mutes.valid_author(value)!=value for value in values):
                        raise ValueError('invalid committed author preferences')
                    budget+=sum(4*len(value)+64 for value in values)
                else:
                    if not _pairs(values) or len({pair[0] for pair in values})!=len(values) or any(key not in STATE_FIELDS for key,_ in values):
                        raise ValueError('invalid committed source fields')
                    budget+=sum(4*(len(key)+len(value))+128 for key,value in values)
                budget+=4*len(identity)+128
                if budget>queue_handoff.MAX_STATE_BYTES:raise ValueError('source metadata exceeds its packet budget')
        identities={policy.identity for policy in self.queue.scope.settings}
        if {identity for identity,_ in self.sources}!=identities or not {identity for identity,_ in self.mutes}<=identities:
            raise ValueError('source state and queue policy disagree')


class _SafeFailure(Exception):
    def __init__(self,error):
        super().__init__(cache_error_message(error))
        # Preserve SQLite's automatic-rollback classification in SerialWrites;
        # never expose a trigger/row/credential-containing error message.
        if type(getattr(error,'sqlite_errorcode',None)) is int:self.sqlite_errorcode=error.sqlite_errorcode


class Jobs:
    """Trusted frozen commands executed and collected by one SerialWrites thread."""
    def __init__(self,catalog,helpers):
        if not isinstance(catalog,Catalog) or not isinstance(helpers,Helpers):raise ValueError('invalid cache jobs configuration')
        self.catalog,self.helpers=catalog,helpers
        self._sources={source.policy.identity:source for source in catalog.sources}
        self._owner,self._session=None,None
        self._collector=queue_handoff.Collector()

    def start(self,connection):
        if self._owner is not None:raise RuntimeError('cache jobs owner already started')
        self._owner=threading.get_ident()
        self._session=queue_handoff.Session.start(connection)

    def _check_owner(self):
        if self._session is None or self._owner!=threading.get_ident():raise RuntimeError('cache jobs require their initialized writer owner')

    def operation(self,command=None,*,view=None,_hint=None):
        hint=[None] if _hint is None else _hint
        if isinstance(command,(Refresh,Failure,Author)):
            identities=(command.source_id,)
        elif isinstance(command,RefreshBatch):identities=tuple(part.source_id for part in command.commands)
        elif isinstance(command,flag_writes.FlagWrite):identities=tuple(target.source_id for target in command.targets)
        elif isinstance(command,(Undo,ReadAll)):identities=tuple({target[0] for target in command.targets})
        elif command is None:identities=()
        else:raise ValueError('unsupported cache mutation command')
        if any(identity not in self._sources for identity in identities):raise ValueError('cache command targets a source outside this session')
        if isinstance(command,Author) and not self._sources[command.source_id].reddit_url:
            raise ValueError('author commands require a Reddit source')
        def operation(connection):
            self._check_owner()
            hint[0]=None
            if command is None:return Receipt(self._session.observe(connection),Effect('observe'))
            effects=[]
            def refresh_source(part):
                if isinstance(part,Failure):
                    self.helpers.record_error(connection,part.source_id,part.message,part.attempt_key)
                    return Effect('failure',part.source_id,error=part.message)
                update=self.helpers.make_refresh(part.items,part.request_key,part.etag,
                    part.last_modified,part.attempt_key,part.feed_digest,part.finance_articles)
                try:
                    with connection:
                        changed=self.helpers.commit_refresh(connection,self._sources[part.source_id].mapping(),update)
                    return Effect('refresh',part.source_id,len(part.items) if part.items is not None else 0,
                                  changed=bool(changed))
                except Exception as error:
                    failure=cache_error_message(error)
                    self.helpers.record_error(connection,part.source_id,failure,part.attempt_key or part.request_key)
                    return Effect('refresh',part.source_id,error=failure)

            def apply_part(part, *, single=False):
                if isinstance(part, StagedRefresh):
                    try:
                        update = part.load()
                    except (OSError, EOFError, ValueError, pickle.UnpicklingError):
                        return refresh_source(Failure(part.source_id,
                            'Could not read staged refresh; cached items retained. r Retry.',
                            part.attempt_key))
                    finally:
                        part.close()
                else:
                    update = part
                if single and isinstance(update, Refresh) and update.items is not None and view is not None:
                    try:
                        hint[0]=self._collector.before_source(connection,update.source_id,update.items,
                            include_filtered=view.include_filtered,cutoff=view.cutoff)
                    except (sqlite3.Error,ValueError,TypeError):hint[0]=None
                return refresh_source(update)

            def write(connection):
                if isinstance(command,RefreshBatch):
                    # One outer transaction and one count/state collection.
                    # Each source still has its own rollback savepoint.
                    completed=tuple(apply_part(part, single=len(command.commands)==1) for part in command.commands)
                    changed=any(part.changed for part in completed)
                    effects.append(Effect('refresh-batch',changed=changed,refreshes=completed))
                    return changed
                if isinstance(command,Refresh):
                    if view is not None and command.items is not None:
                        try:
                            hint[0]=self._collector.before_source(connection,command.source_id,command.items,
                                include_filtered=view.include_filtered,cutoff=view.cutoff)
                        except (sqlite3.Error,ValueError,TypeError):
                            hint[0]=None  # Count hints must not reject valid source writes.
                    effect=refresh_source(command)
                    effects.append(effect)
                    return effect.changed
                if isinstance(command,Failure):
                    self.helpers.record_error(connection,command.source_id,command.message,command.attempt_key)
                    effects.append(Effect('failure',command.source_id,error=command.message))
                    return None
                if isinstance(command,flag_writes.FlagWrite):
                    if view is not None:
                        try:
                            hint[0]=self._collector.before_flags(connection,
                                tuple((target.source_id,target.item_id) for target in command.targets),
                                include_filtered=view.include_filtered,cutoff=view.cutoff,read_only=command.flag=='read',
                                forward=command.flag=='read' and command.value)
                        except (sqlite3.Error,ValueError,TypeError):
                            hint[0]=None  # A count hint must not reject a valid flag write.
                    targets=()
                    if command.flag=='hidden' and command.value:
                        members=[{'_source_id':target.source_id,'_item_id':target.item_id} for target in command.targets]
                        targets=HideUndo().capture(connection,'',{'_group_items':members},lambda *_:None)
                    accepted=flag_writes.apply(connection,command)
                    effects.append(Effect('flag',targets=targets if accepted else ()))
                    return accepted
                if isinstance(command,ReadAll):
                    changed=flag_writes.mark_all_read(connection,command.targets)
                    effects.append(Effect('read-all',count=len(changed),targets=changed))
                    return bool(changed)
                if isinstance(command,Undo):
                    undo=HideUndo()
                    undo.remember(command.targets,command.flag)
                    restored=undo.restore(connection)
                    # Return to a restored hidden post, but keep the reader's
                    # place when a whole list becomes unread again.
                    first=(((restored.bookmark['_source_id'],restored.bookmark['_item_id']),)
                           if restored.bookmark and command.flag=='hidden' else ())
                    effects.append(Effect('undo',count=restored.count,targets=first,sources=tuple(sorted(restored.sources))))
                    return bool(restored.count)
                source=self._sources[command.source_id].mapping()
                author_mutes.set_muted(connection,source,command.author,command.muted)
                effects.append(Effect('author',command.source_id))
                return True
            try:
                applied=self._session.operation(write,items_changed=not isinstance(command,Failure),
                    content_changed=isinstance(command,(Refresh,RefreshBatch)))(connection)
                return Receipt(applied,effects[0])
            except Exception as error:
                hint[0]=None
                raise _SafeFailure(error) from None
        return operation

    def _scope(self,connection,view,preferences=None):
        settings=[]
        for source in self.catalog.sources:
            authors=author_mutes.read(connection,source.mapping()) if source.reddit_url else ()
            if source.reddit_url and preferences is not None:preferences.append((source.policy.identity,authors))
            settings.append(replace(source.policy,authors=tuple(dict.fromkeys((*source.policy.authors,*authors)))))
        return queue_handoff.Scope(tuple(settings),view.include_filtered,view.cutoff)

    def prepare(self,connection,receipt,view,*,_hint):
        self._check_owner()
        # Large rollback-journal writes can already own EXCLUSIVE. Extending
        # those transactions would prolong blocked reads instead of helping.
        if (not cache_backend.wal_reset_fixed() or
                connection.execute('PRAGMA journal_mode').fetchone()[0].lower()!='wal'):
            return
        if not isinstance(receipt,Receipt) or not isinstance(view,View):raise ValueError('invalid cache preparation request')
        return self._collector.capture(connection,receipt.applied,
            lambda connection:self._scope(connection,view),delta=_hint[0],preview=True)

    def collect(self,connection,receipt,view,*,_hint=None,_prepared=None):
        self._check_owner()
        if not isinstance(receipt,Receipt) or not isinstance(view,View):raise ValueError('invalid cache collection request')
        preferences=[]
        def policy(connection):return self._scope(connection,view,preferences)
        try:
            with self._collector.frame(connection,receipt.applied,policy,delta=_hint[0] if _hint else None,
                    prepared=_prepared) as snapshot:
                sources=[]
                for source in self.catalog.sources:
                    scratch=source.mapping()
                    self.helpers.load_state(connection,scratch)
                    sources.append((source.policy.identity,tuple((field,scratch.get(field,'')) for field in STATE_FIELDS)))
                return State(snapshot,tuple(sources),tuple(preferences))
        except Exception as error:
            raise _SafeFailure(error) from None
        finally:
            if _hint is not None:_hint[0]=None

    def submit(self,writer,key,command,view):
        if not isinstance(view,View):raise ValueError('cache collection requires immutable view options')
        # The request owns its hint, not the long-lived Jobs object. Failed or
        # uncertain commits skip collection; releasing the request still drops
        # its bounded document rather than retaining it on an idle writer.
        hint=[None]
        return writer.submit(key,self.operation(command,view=view,_hint=hint),
            prepare=lambda connection,value:self.prepare(connection,value,view,_hint=hint),
            collect=lambda connection,value,prepared:self.collect(connection,value,view,_hint=hint,_prepared=prepared))
