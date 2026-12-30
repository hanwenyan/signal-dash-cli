"""UI-owned admission/receipts and one thread-owned cache writer.

The host never reads new rows without frame(). No read transaction survives
input waits. Data flags/preferences are installed from matched snapshots, not
optimistic dictionary edits. Raw writer diagnostics never become display copy.
"""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
import sqlite3
import threading

import author_mutes
import cache_jobs
from cache_writer import SerialWrites
import flag_writes
import queue_handoff


@dataclass(frozen=True)
class Event:
    command: object
    accepted: bool
    effect: cache_jobs.Effect | None
    message: str
    user: bool


@dataclass(frozen=True)
class Frame:
    ready: bool
    changed: bool = False
    content: bool = False
    health: bool = False


class Writes:
    def __init__(self,path,catalog,helpers,store,sources,view,*,pin=None,connect=None,max_pending=8,prepare=None):
        self.path=path
        self.jobs=cache_jobs.Jobs(catalog,helpers)
        self.store,self.sources=store,{source['id']:source for source in sources}
        self.reader=queue_handoff.ReaderFrames(store)
        self.state,self.view,self._published=None,view,None
        self._pending,self._sequence={},0
        self._deferred=None
        self._pin=pin
        self._shape=self._health=None
        self._observe=None
        self.fatal,self.message=False,''
        self._volatile={}
        stopping=self._initial_stop=threading.Event()
        uri=Path(path).resolve().as_uri()+'?mode=rw'
        class Connection(sqlite3.Connection):
            def close(connection):
                super().close()
                if pin is not None:pin.close()
        def factory():
            try:
                connection=(connect() if connect else sqlite3.connect(uri,uri=True,timeout=1,factory=Connection))
            except BaseException:
                if pin is not None:pin.close()
                raise
            return connection
        jobs=self.jobs
        def check():
            if stopping.is_set():raise InterruptedError('Cache preparation cancelled.')
        def initialize(connection):
            check()
            connection.execute('PRAGMA synchronous=FULL').close()
            connection.execute('PRAGMA wal_autocheckpoint=1000').close()
            if prepare is not None:prepare(connection,check)
            check()
            jobs.start(connection)
        try:
            if prepare is not None and not callable(prepare):raise ValueError('cache preparation must be callable')
            self.writer=SerialWrites(factory,max_pending=max_pending,initialize=initialize)
        except BaseException:
            if pin is not None:pin.close()
            raise
        try:
            self.store.connection.execute('PRAGMA query_only=ON').close()
            # A rollback-journal commit may briefly own EXCLUSIVE. Never make
            # input wait for the UI connection's default five-second timeout.
            self.store.connection.execute('PRAGMA busy_timeout=0').close()
            self.observe()
        except BaseException:
            stopping.set()
            self.writer.close()
            raise

    @property
    def pending(self):return bool(self._pending) or self._deferred is not None

    @property
    def user_pending(self):return self._deferred is not None or any(user for _,user in self._pending.values())

    @property
    def deferred(self):return self._deferred is not None

    def automatic_read(self,command):
        """Keep one exact seen receipt under pressure, never silently drop it.

        The controller buffers further input until this is admitted. Identical
        in-flight reads are idempotent; different revision guards are not.
        """
        if self.fatal or self.writer.closed:return False
        if any(prior==command for prior,_ in self._pending.values()):return True
        if self._deferred is not None:return self._deferred==command
        if not self.submit(command):self._deferred=command
        return True

    @property
    def hide_pending(self):
        command=self._deferred
        return bool(isinstance(command,flag_writes.FlagWrite) and command.flag=='hidden' and command.value or
                    any(isinstance(prior,flag_writes.FlagWrite) and prior.flag=='hidden' and prior.value
                        for prior,_ in self._pending.values()))

    def source_pending(self,identity):
        return any((isinstance(command,(cache_jobs.Refresh,cache_jobs.Failure)) and command.source_id==identity or
                    isinstance(command,cache_jobs.RefreshBatch) and any(part.source_id==identity for part in command.commands))
                   for command,_ in self._pending.values())

    @staticmethod
    def targets(command):
        if isinstance(command,flag_writes.FlagWrite):return frozenset((target.source_id,target.item_id) for target in command.targets)
        if isinstance(command,cache_jobs.Undo):return frozenset(command.targets)
        if isinstance(command,cache_jobs.ReadAll):return frozenset(target[:2] for target in command.targets)
        return frozenset()

    def submit(self,command,*,user=True,defer=False):
        """Optionally retain one frozen user action when admission is full.

        This is pending, not a write receipt. The controller preserves further
        input until poll admits the same packet. Conflicts remain rejections;
        never recalculate a toggle against a later row or replay a disk failure.
        """
        if defer and (not user or not isinstance(command,(flag_writes.FlagWrite,cache_jobs.Author,cache_jobs.Undo,cache_jobs.ReadAll))):
            raise ValueError('only frozen user actions may wait for admission')
        if self.fatal or self.writer.closed:return False
        if defer and self._deferred is not None:return self._deferred==command
        targets=self.targets(command)
        if targets and any(targets.intersection(self.targets(prior)) and (
                not isinstance(command,flag_writes.FlagWrite) or not isinstance(prior,flag_writes.FlagWrite) or
                command.flag==prior.flag or 'hidden' in (command.flag,prior.flag))
                for prior,_ in self._pending.values()):return False
        if isinstance(command,cache_jobs.Author) and any(isinstance(prior,cache_jobs.Author) and
                (prior.source_id,prior.author)==(command.source_id,command.author) for prior,_ in self._pending.values()):return False
        key=self._sequence
        if not self.jobs.submit(self.writer,key,command,self.view):
            if not defer or self.writer.closed:return False
            self._deferred=command
            return True
        self._sequence+=1
        self._pending[key]=command,user
        return True

    def observe(self):
        # A failed post-commit snapshot can request another observation. Do
        # not let those reads repeatedly take the sole free admission slot
        # ahead of an already captured user action/seen receipt.
        if self._observe is not None or self._deferred is not None or self.fatal or self.writer.closed:return False
        key=self._sequence
        if self.submit(None,user=False):
            self._observe=key
            return True
        return False

    def want(self,include_filtered,cutoff):
        self.view=cache_jobs.View(include_filtered,cutoff)
        if self.state is not None:self.state=self._for_view(self.state)
        if self.state is None or not self.state.queue.valid_for(queue_handoff.Scope(
                self.state.queue.scope.settings,include_filtered,cutoff)):
            self.observe()

    def _for_view(self,state):
        wanted=queue_handoff.Scope(state.queue.scope.settings,self.view.include_filtered,self.view.cutoff)
        selected=state.queue.for_scope(wanted)
        return replace(state,queue=selected) if selected is not None and selected is not state.queue else state

    def poll(self):
        events=[]
        for result in self.writer.poll(64):
            command,user=self._pending.pop(result.key)
            if result.key==self._observe:self._observe=None
            receipt=result.value if isinstance(result.value,cache_jobs.Receipt) else None
            effect=receipt.effect if receipt else None
            committed=result.outcome=='committed'
            accepted=committed and receipt is not None and receipt.applied.value is not False
            if isinstance(result.state,cache_jobs.State):self.state=self._for_view(result.state)
            elif committed:self.observe()  # Reread, never replay an already committed mutation.
            if result.outcome=='unknown':
                self.fatal=True
                self.message='Cache write outcome unknown. Restart to reload before retrying.'
            elif self.writer.error and not self.fatal:
                self.fatal=True
                self.message='Cache writer stopped. Restart the dashboard before retrying.'
            message=''
            if not committed:
                message=self.message or ('Cache action cancelled.' if result.outcome=='cancelled' else
                    'Cache action not saved. Fix cache storage and retry.')
            elif effect is not None:
                if effect.error:message=effect.error
                elif effect.kind=='flag':
                    if not accepted:message='Item changed or disappeared. Reselect it and retry.'
                    elif command.flag=='read':message='Marked read.' if command.value else 'Marked unread.'
                    elif command.flag=='saved':message='Saved.' if command.value else 'Removed from saved.'
                    else:message='Hidden · z Undo hide' if command.value else 'Hide undone.'
                elif effect.kind=='read-all':message=self._marked_read(command,effect)
                elif effect.kind=='undo' and command.flag=='read':message='Marked unread again.' if effect.count else 'Nothing left to restore.'
                elif effect.kind=='undo':message='Hide undone. Existing filters still apply.' if effect.count else 'Nothing left to restore from that hide.'
                elif effect.kind=='author':message=('Muted' if command.muted else 'Unmuted')+f' u/{command.author}. Saved posts stay visible.'
                elif effect.kind=='refresh':message='Source refreshed.' if accepted else 'Source unchanged; cached items retained.'
            refreshes=(command.commands if isinstance(command,cache_jobs.RefreshBatch) else
                       (command,) if isinstance(command,(cache_jobs.Refresh,cache_jobs.Failure)) else ())
            for part in refreshes:
                if committed:self._volatile.pop(part.source_id,None)
                else:self._volatile[part.source_id]=message
            events.append(Event(command,accepted,effect,message,user))
        if self.writer.error and not self.fatal:
            self.fatal=True
            self.message='Cache writer unavailable. Restart the dashboard.'
        if self._deferred is not None:
            if self.fatal or self.writer.closed:
                events.append(Event(self._deferred,False,None,
                    self.message or 'Item action not saved. Restart and retry.',True))
                self._deferred=None
            elif self.submit(self._deferred):self._deferred=None
        return events

    @staticmethod
    def _marked_read(command,effect):
        # Count stories, as the M question does, not their duplicate rows.
        changed=set(effect.targets)
        stories=len({target[2] or target[:2] for target in command.targets if target[:2] in changed})
        return f'Marked {stories:,} read · z Undo' if stories else 'Everything here was already read.'

    @contextmanager
    def frame(self):
        with ExitStack() as cleanup:
            try:
                frame=cleanup.enter_context(self._frame())
            except sqlite3.Error as error:
                code=getattr(error,'sqlite_errorcode',0)&255
                if code not in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):
                    self.fatal=True
                    self.message='Cached view unavailable. Restart the dashboard.'
                yield Frame(False)
                return
            yield frame

    @contextmanager
    def _frame(self):
        state=self.state
        if state is None or self.fatal:
            yield Frame(False)
            return
        wanted=queue_handoff.Scope(state.queue.scope.settings,self.view.include_filtered,self.view.cutoff)
        with self.reader.frame(state.queue,wanted) as ready:
            if not ready:
                self.observe()
                yield Frame(False)
                return
            previous=self._published
            mark=state.queue.mark
            shape=(self.store.generation,self.store.clock_generation,self.view.include_filtered)
            changed=self._shape!=shape
            content=previous is None or previous.content_revision!=mark.content_revision or previous.session!=mark.session
            health_shape=state.sources,tuple(self._volatile.items())
            health=self._health!=health_shape
            if previous!=mark:
                for identity,fields in state.sources:
                    target=self.sources.get(identity)
                    if target is not None:target.update(fields)
                for identity,authors in state.mutes:
                    target=self.sources.get(identity)
                    if target is not None:author_mutes.merge(target,authors)
                self._published=mark
            self._shape=shape
            self._health=health_shape
            for identity,error in self._volatile.items():
                target=self.sources.get(identity)
                if target is not None:target.update(_error=error,_error_not_saved='1')
            yield Frame(True,changed,content,health)

    def wait(self,timeout=.01):self.writer.received.wait(timeout)

    def close(self,timeout=.25):
        self._initial_stop.set()
        closed=self.writer.close(timeout)
        if closed:
            self.poll()
            self._deferred=None
            if self._pin is not None:self._pin.close()
        return closed
