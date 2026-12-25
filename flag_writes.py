"""Immutable flag commands; no body stores, UI objects or implicit body reads."""
from dataclasses import dataclass
import hashlib

from item_store import BodyReference, body_digest
import story_keys
import queue_store


@dataclass(frozen=True)
class FlagTarget:
    source_id: str
    item_id: str
    guard: str = ''
    digest: str = ''
    title: str = ''
    story_digest: str = ''

    def __post_init__(self):
        if (not all(isinstance(value,str) for value in (self.source_id,self.item_id,self.guard,self.digest,self.title,self.story_digest))
                or self.guard not in {'','note','legacy','feed'}
                or self.story_digest and (len(self.story_digest)!=64 or any(value not in '0123456789abcdef' for value in self.story_digest))):
            raise ValueError('flag target must contain only immutable identity/receipt strings')


@dataclass(frozen=True)
class FlagWrite:
    flag: str
    value: bool
    targets: tuple[FlagTarget, ...]

    def __post_init__(self):
        if (self.flag not in {'read','saved','hidden'} or type(self.value) is not bool
                or not isinstance(self.targets,tuple) or not all(isinstance(target,FlagTarget) for target in self.targets)):
            raise ValueError('flag command requires a boolean flag and immutable targets')
        if (self.flag!='read' or not self.value) and any(target.guard or target.story_digest for target in self.targets):
            raise ValueError('only mark-read commands may carry revision guards')


class ChangedReadReceipt(Exception):
    """Roll back a group if a target disappears or its read receipt changes."""


def freeze(source_id, item, flag, value, item_id):
    """Capture only the currently eligible group, without loading its bodies.

    Call on the UI owner before submitting. Later dictionary/group edits cannot
    change these targets, and a legacy BodyReference contributes only its seen
    hash, never its store/connection. Health rows remain non-actionable.
    """
    if item.get('_kind')=='health':
        return None
    if flag not in {'read','saved','hidden'}:
        raise ValueError('invalid item flag')
    grouped=item.get('_group_items')
    members=grouped if isinstance(grouped,list) else [item]
    targets=[]
    for member in members:
        owner=member.get('_source_id',source_id)
        identity=member.get('_item_id') or item_id(owner,member)
        guard,digest,title='','',''
        if flag=='read' and value and member.get('_kind')=='release-note':
            digest=story_keys.review_digest(member)
            if digest:
                guard='note'
            else:
                reference=member.get('_body_ref')
                digest=reference.digest if isinstance(reference,BodyReference) else body_digest(member.get('body',''))
                guard,title='legacy',member.get('title','')
        elif flag=='read' and value and member.get('_kind')=='feed':
            # A later snapshot can reveal independent updates behind a formerly
            # shared page URL. Do not acknowledge the old grouped read after
            # those entries split. Ordinary article edits keep their semantics.
            guard='feed'
            digest=story_keys.feed_entry_key(member)
        story_digest=''
        if flag=='read' and value:
            reference=member.get('_body_ref')
            canonical=reference.story_url if isinstance(reference,BodyReference) else member.get('_story_url')
            if isinstance(canonical,str):
                story_digest=hashlib.sha256(story_keys.group_key(member,canonical).encode()).hexdigest()
        targets.append(FlagTarget(owner,identity,guard,digest,title,story_digest))
    return FlagWrite(flag,value,tuple(targets))


def mark_all_read(connection, targets):
    """Mark frozen (source, item, story) receipts read in one transaction.

    Returns the rows actually changed, for Undo. A release note that was
    revised after the user saw the list has a new story receipt; it stays
    unread, like every row that arrived later.
    """
    changed=[]
    with connection:
        for source_id,item_id,story in targets:
            cursor=connection.execute('UPDATE items SET read=1 WHERE source_id=? AND item_id=? AND read=0 '
                                      'AND queue_story IS ?',(source_id,item_id,story))
            try:
                if cursor.rowcount:changed.append((source_id,item_id))
            finally:
                cursor.close()
    return tuple(changed)


def apply(connection, command):
    """Apply on the owner. False rejects missing targets or stale reads atomically.

    This function never publishes UI flags. The caller can acknowledge them
    only after its enclosing transaction's confirmed commit.
    """
    if command is None:
        return False
    if not isinstance(command,FlagWrite):
        raise ValueError('invalid frozen flag command')
    if not command.targets:
        return False
    try:
        with connection:
            for target in command.targets:
                guard,arguments='',(command.value,target.source_id,target.item_id)
                if target.story_digest:
                    # Compare fixed-size receipts on the worker, without
                    # retaining private URLs in packets or loading bodies.
                    cursor=connection.execute('SELECT queue_story,queue_version FROM items WHERE source_id=? AND item_id=?',
                                              (target.source_id,target.item_id))
                    try: current=cursor.fetchone()
                    finally: cursor.close()
                    if (current is None or current[1]!=queue_store.PROJECTION_VERSION or not isinstance(current[0],str)
                            or hashlib.sha256(current[0].encode()).hexdigest()!=target.story_digest):
                        raise ChangedReadReceipt
                    guard+=' AND queue_version=? AND queue_story IS ?'
                    arguments+=(queue_store.PROJECTION_VERSION,current[0])
                if target.guard=='note':
                    guard+=" AND json_extract(data, '$._note_digest') = ?"
                    arguments+=(target.digest,)
                elif target.guard=='legacy':
                    guard+=" AND json_extract(summary, '$._body_digest') = ? AND json_extract(data, '$.title') IS ?"
                    arguments+=(target.digest,target.title)
                elif target.guard=='feed':
                    # Read only the compact, atomically installed projection,
                    # never full article JSON or even the metadata summary.
                    guard+=' AND queue_version > 0'
                    if target.digest:
                        guard+=' AND queue_story = ?'
                        arguments+=('entry:'+target.digest,)
                    else:
                        guard+=" AND (queue_story IS NULL OR queue_story NOT GLOB 'entry:*')"
                cursor=connection.execute(f'UPDATE items SET {command.flag} = ? WHERE source_id = ? AND item_id = ?'+guard,arguments)
                try:
                    matched=cursor.rowcount
                finally:
                    cursor.close()
                if matched!=1:
                    raise ChangedReadReceipt
    except ChangedReadReceipt:
        return False
    return True
