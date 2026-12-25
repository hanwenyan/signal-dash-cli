"""Publisher identity resolution on the cache owner; never decode article JSON.

Workers prepare small immutable addresses. Existing cache IDs/flags are kept
only for a positively matched publisher or a unique legacy body/date match
(including a known empty-Atom-body parser repair).
Unrecoverable legacy rows remain history; their flags are never guessed onto a
new entry. All index predicates are private constants, never feed-supplied SQL.
"""
from dataclasses import replace
import hashlib
import json
import re
import sqlite3

import cache_projection
from cache_snapshot import FeedIdentity
import feed_versions
import hn_metadata
import queue_store
import story_keys


INDEX = 'items_feed_identity'
BATCH = 64
_HEX = re.compile(r'[0-9a-f]{64}')
_EMPTY_BODY = hashlib.sha256(b'').hexdigest()


def _field(name):
    return f"CASE WHEN json_valid(summary) THEN json_extract(summary, '$.{name}') END"


def _small_field(name,limit):
    value=_field(name)
    return f"CASE WHEN json_type(summary, '$.{name}')='text' AND length({value})<={limit} THEN {value} END"


_LEGACY_FIELDS=(('_feed_id_key',64),('_feed_origin_key',64),('_feed_entry_key',64),
                ('_body_digest',64),('published',128),('_feed_content_key',64),('_feed_variant_key',64))
_LEGACY="json_object("+','.join(
    f"'{name}',"+(f"CASE WHEN json_type(summary,'$.published') IS NULL THEN '' ELSE {_small_field(name,limit)} END"
                  if name=='published' else _small_field(name,limit)) for name,limit in _LEGACY_FIELDS)+')'


_URL = _field('url')
PAGE = f"CASE WHEN instr({_URL}, '#') > 0 THEN substr({_URL}, 1, instr({_URL}, '#') - 1) ELSE coalesce({_URL}, '') END"
KEY = f"coalesce({_field('_feed_id_key')}, {_field('_feed_entry_key')})"
_ENTRY = _field('_feed_entry_key')
SPLIT = f"CASE WHEN length({_ENTRY}) = 64 AND {_ENTRY} NOT GLOB '*[^0-9a-f]*' THEN 1 ELSE 0 END"
_VARIANT = _field('_feed_variant_key')
VARIANT = f"CASE WHEN length({_VARIANT}) = 64 AND {_VARIANT} NOT GLOB '*[^0-9a-f]*' THEN {_VARIANT} ELSE '' END"


def version_predicate(version):
    # v1/v2 have identical publisher-ID, original-page and body/date identity
    # fields. Reading those does not certify the old canonical destination.
    return 'summary_version IN (1, 2)' if version == 2 else f'summary_version = {version}'


def predicate(version):
    return (f"{version_predicate(version)} AND {_field('_kind')} = 'feed' "
            f"AND length({KEY}) = 64 AND {KEY} NOT GLOB '*[^0-9a-f]*'")


def initialize(connection, version):
    # Summary v2 changes destination normalization, not publisher-ID fields.
    legacy = (predicate(1),) if version == 2 else ()
    columns = f'source_id, {PAGE}, {SPLIT}, {KEY}'
    cache_projection.ensure_index(connection, INDEX, columns + f', {VARIANT}', predicate(version), legacy,
        legacy_shapes=tuple((columns, where) for where in (predicate(version), *legacy)))


def valid(value):
    return isinstance(value,str) and len(value)==64 and _HEX.fullmatch(value) is not None


def valid_packet(value):
    return (isinstance(value,FeedIdentity) and isinstance(value.legacy,str) and len(value.legacy)==20
            and re.fullmatch(r'[0-9a-f]{20}',value.legacy) is not None
            and all(valid(field) for field in (value.publisher,value.origin,value.body_digest))
            and isinstance(value.page,str) and len(value.page)<=8192
            and (value.published is None or isinstance(value.published,str) and len(value.published)<=128)
            and type(value.empty_body_repair) is bool and valid(value.variant) and type(value.conflict) is bool
            and type(value.volatile_body) is bool)


def native_id(source_id, publisher):
    return hashlib.sha256((source_id+'\0feed-entry\0'+publisher).encode()).hexdigest()[:20]


def summarize(metadata):
    """Worker-only full-record fingerprint, without adding a second body copy."""
    if (metadata.get('_kind') == 'feed' and not metadata.get('_announcement_id')
            and valid(metadata.get('_feed_id_key')) and valid(metadata.get('_feed_origin_key'))
            and valid(metadata.get('_body_digest'))):
        metadata['_feed_content_key'] = feed_versions.content_key(
            metadata['_feed_id_key'], metadata, metadata['_body_digest'])


def _promote(row, connection=None, identity=None):
    """Select a known conflicting record; original JSON stays out of Python on owner."""
    feed = row.feed._replace(conflict=True)
    if connection is not None and row.feed.conflict:
        return row._replace(identity=identity or row.identity)
    metadata = json.loads(row.summary)
    entry = feed_versions.entry_key(feed.origin, feed.variant) if metadata.get('url') else ''
    if metadata.get('_feed_variant_key') == feed.variant and metadata.get('_feed_entry_key', '') == entry:
        return row._replace(feed=feed, identity=identity or row.identity)
    metadata['_feed_variant_key'] = feed.variant
    if entry:
        metadata['_feed_entry_key'] = entry
    else:
        metadata.pop('_feed_entry_key', None)
    summary = json.dumps(metadata)
    projection = list(row.projection)
    projection[queue_store.PROJECTION_NAMES.index('queue_story')] = story_keys.group_key(metadata, metadata['_story_url'])
    projection[queue_store.PROJECTION_NAMES.index('queue_digest')] = hashlib.sha256(summary.encode()).hexdigest()
    if connection is None:
        original = json.loads(row.data)  # Source worker, not the cache/input owner.
        original['_feed_variant_key'] = feed.variant
        if entry:
            original['_feed_entry_key'] = entry
        else:
            original.pop('_feed_entry_key', None)
        data = json.dumps(original)
    else:
        sql = "SELECT json_set(?, '$._feed_variant_key', ?, '$._feed_entry_key', ?)" if entry else \
              "SELECT json_remove(json_set(?, '$._feed_variant_key', ?), '$._feed_entry_key')"
        cursor = connection.execute(sql, (row.data, feed.variant, entry) if entry else (row.data, feed.variant))
        try:
            data = cursor.fetchone()[0]
        finally:
            cursor.close()
    return row._replace(identity=identity or row.identity, data=data, summary=summary,
                        projection=tuple(projection), feed=feed)


def prepare_snapshot(prepared):
    """Also protect identified JSON inputs; parser annotations are not required."""
    first, conflicts = {}, set()
    for row in prepared.rows:
        if row.feed is not None:
            feed = row.feed
            if first.setdefault(feed.publisher, feed.variant) != feed.variant or feed.conflict:
                conflicts.add(feed.publisher)
    if not conflicts:
        return prepared
    rows = tuple(_promote(row, identity=native_id(prepared.source_id, row.feed.variant))
                 if row.feed is not None and row.feed.publisher in conflicts
                 and row.identity in {row.feed.legacy, native_id(prepared.source_id, row.feed.publisher),
                                      native_id(prepared.source_id, row.feed.variant)} else row
                 for row in prepared.rows)
    return replace(prepared, rows=rows)


def address_for_action(connection, source_id, item, version):
    """Resolve legacy aliases only for synchronous callers with uncached rows.

    The TUI already owns exact cached addresses and takes no metadata read here.
    Frozen background commands must likewise be captured from the cached view.
    Never substitute an old title/URL row for a different publisher identity.
    """
    def address(member):
        key,origin=member.get('_feed_id_key'),member.get('_feed_origin_key')
        if member.get('_item_id') or member.get('_kind')!='feed' or not valid(key) or not valid(origin):
            return member
        owner=member.get('_source_id',source_id)
        page=str(member.get('url','')).split('#',1)[0]
        digest=member.get('_body_digest')
        complete='body' in member or valid(digest)
        variant=(member['_feed_variant_key'] if not complete and valid(member.get('_feed_variant_key')) else
                 feed_versions.content_key(key,member,digest if 'body' not in member and valid(digest) else None))
        root=(f"{predicate(version)} AND source_id=wanted.sid AND {PAGE}=wanted.page "
              f"AND {SPLIT} IN (0,1) AND {KEY} IN (wanted.publisher,wanted.origin)")
        cursor=connection.execute(f"""WITH wanted(sid,page,publisher,origin,variant) AS (VALUES(?,?,?,?,?)),
            state AS MATERIALIZED (SELECT *,
                EXISTS(SELECT 1 FROM items INDEXED BY {INDEX} WHERE {root} AND {VARIANT}>'' LIMIT 1) AS collision,
                (SELECT item_id FROM items INDEXED BY {INDEX} WHERE {root} AND {VARIANT}=wanted.variant LIMIT 1) AS exact
                FROM wanted),
            chosen AS MATERIALIZED (SELECT sid,collision,coalesce(exact,CASE WHEN collision=0 THEN
                (SELECT item_id FROM items INDEXED BY {INDEX} WHERE {predicate(version)} AND source_id=state.sid
                 AND {PAGE}=state.page AND {SPLIT} IN (0,1) AND {KEY} IN (state.publisher,state.origin)
                 AND {VARIANT}='' LIMIT 1) END) AS actual FROM state)
            SELECT actual,(SELECT {_small_field('_feed_entry_key',64)} FROM items
                WHERE source_id=chosen.sid AND item_id=chosen.actual),collision FROM chosen""",
            (owner,page,key,origin,variant))
        try:found=cursor.fetchone()
        finally:cursor.close()
        if found[2] and not complete and not valid(member.get('_feed_variant_key')):
            raise ValueError('Conflicting feed ID requires a complete record or an explicit cached address')
        if found[0] is None and not found[2]:return member
        copied=dict(member,_item_id=found[0] or native_id(owner,variant),_source_id=owner)
        if valid(found[1]):copied['_feed_entry_key']=found[1]
        else:copied.pop('_feed_entry_key',None)
        return copied
    grouped=item.get('_group_items')
    return dict(item,_group_items=[address(member) for member in grouped]) if isinstance(grouped,list) else address(item)


def prepare(source_id, item, summary, identity):
    key=item.get('_feed_id_key')
    origin=item.get('_feed_origin_key')
    if item.get('_kind')!='feed' or item.get('_announcement_id') or not valid(key) or not valid(origin):
        return None
    page=str(item.get('url','')).split('#',1)[0]
    if len(page)>8192:
        raise ValueError('RSS identity link exceeds 8192 characters; keeping cached content')
    metadata=json.loads(summary)  # Worker-owned metadata only, never an original/body.
    original={field:value for field,value in item.items() if field not in {'_item_id','_source_id'}}
    published=item.get('published','')
    return FeedIdentity(identity(source_id,original),key,origin,page,metadata['_body_digest'],
                        published if isinstance(published,str) and len(published)<=128 else None,
                        item.get('_feed_empty_body_repair')=='1', metadata['_feed_content_key'],
                        valid(item.get('_feed_variant_key')),
                        # HN bodies embed live point counts, so an earlier copy
                        # of a story never has the same body. Its address and
                        # exact submission time still identify it.
                        bool(item.get(hn_metadata.FIELD)))


def _lookup(connection, prepared, batch):
    # Every correlated probe has an indexed prefix and a fixed result bound.
    # MATERIALIZED avoids repeating the alias probe when checking legacy state.
    where=predicate(prepared.summary_version)
    values=[]
    for number,row in batch:
        feed=row.feed
        values.extend((number,prepared.source_id,feed.page,feed.publisher,feed.origin,feed.legacy,row.identity,
                       feed.variant,native_id(prepared.source_id,feed.variant),int(feed.conflict)))
    root = f"{where} AND source_id=wanted.sid AND {PAGE}=wanted.page AND {SPLIT} IN (0,1) AND {KEY} IN (wanted.publisher,wanted.origin)"
    sql=f"""WITH wanted(n,sid,page,publisher,origin,legacy,native,variant,vnative,conflict) AS (VALUES
        {','.join(['(?,?,?,?,?,?,?,?,?,?)']*len(batch))}),
        found AS MATERIALIZED (SELECT *,
            coalesce((SELECT item_id FROM items INDEXED BY {INDEX} WHERE {root} AND {VARIANT}=wanted.variant LIMIT 1),
                     (SELECT item_id FROM items INDEXED BY {INDEX} WHERE {root} AND {VARIANT}='' LIMIT 1)) AS actual,
            (conflict OR EXISTS(SELECT 1 FROM items INDEXED BY {INDEX} WHERE {root} AND {VARIANT}>'' LIMIT 1)) AS collision,
            (EXISTS(SELECT 1 FROM items INDEXED BY {INDEX}
                WHERE {where} AND source_id=wanted.sid AND {PAGE}=wanted.page AND {SPLIT}=1 LIMIT 1)
             OR EXISTS(SELECT 1 FROM items INDEXED BY {INDEX}
                WHERE {where} AND source_id=wanted.sid AND {PAGE}=wanted.page AND {SPLIT}=0 AND {KEY}<wanted.publisher LIMIT 1)
             OR EXISTS(SELECT 1 FROM items INDEXED BY {INDEX}
                WHERE {where} AND source_id=wanted.sid AND {PAGE}=wanted.page AND {SPLIT}=0 AND {KEY}>wanted.publisher LIMIT 1)) AS split
            FROM wanted)
        SELECT n,actual,split,
            CASE WHEN actual IS NULL THEN (SELECT CASE WHEN {version_predicate(prepared.summary_version)} AND json_valid(summary)
                THEN {_LEGACY} ELSE '{{}}' END FROM items
                WHERE source_id=found.sid AND item_id=found.legacy) END,
            CASE WHEN actual IS NULL THEN (SELECT {_small_field('_feed_id_key',64)} FROM items
                WHERE source_id=found.sid AND item_id=found.native) END
            ,(SELECT {_LEGACY} FROM items WHERE source_id=found.sid AND item_id=found.actual),collision,
            (SELECT {_small_field('_feed_id_key',64)} FROM items WHERE source_id=found.sid AND item_id=found.vnative)
        FROM found"""
    cursor=connection.execute(sql,values)
    try:
        return cursor.fetchall()
    finally:
        cursor.close()


def resolve(connection, prepared):
    incoming=[(number,row) for number,row in enumerate(prepared.rows) if row.feed is not None
              and row.identity in {row.feed.legacy,native_id(prepared.source_id,row.feed.publisher),
                                   native_id(prepared.source_id,row.feed.variant)}]
    if not incoming:
        return prepared,set(),set()
    by_legacy,by_page,by_publisher={},{},{}
    for _,row in incoming:
        by_legacy.setdefault(row.feed.legacy,{}).setdefault(row.feed.variant,row.feed)
        by_publisher.setdefault(row.feed.publisher,{}).setdefault(row.feed.variant,row.feed)
        by_page.setdefault(row.feed.page,set()).add(row.feed.variant if row.feed.conflict else row.feed.publisher)
    split_pages={page for page,keys in by_page.items() if len(keys)>1}
    cursor=connection.execute('SELECT 1 FROM items WHERE source_id=? LIMIT 1',(prepared.source_id,))
    try:empty=cursor.fetchone() is None
    finally:cursor.close()
    if empty:
        claimed={}
        for _,row in incoming:
            key = row.feed.variant if row.feed.conflict else row.feed.publisher
            if row.identity in claimed and claimed[row.identity]!=key:
                raise ValueError('Publisher identities conflict; keeping cached content')
            claimed[row.identity]=key
        return prepared,split_pages,set()
    resolved=list(prepared.rows)
    claimed,retired={},set()
    maximum=max(1,min(BATCH,(connection.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)-1)//10))
    start=0
    while start<len(incoming):
        size=1 << (min(maximum,len(incoming)-start).bit_length()-1)
        for number,actual,split,legacy,native_key,actual_metadata,collision,variant_native_key in _lookup(connection,prepared,incoming[start:start+size]):
            row=prepared.rows[number]
            feed=row.feed
            if valid(native_key) and native_key!=feed.publisher:
                raise ValueError('Cached publisher identity disagrees; keeping cached content')
            if split:split_pages.add(feed.page)
            if collision:
                row=_promote(row,connection)
                feed=row.feed
                split_pages.add(feed.page)
                if actual is not None:
                    metadata=json.loads(actual_metadata)
                    retired.add(actual)
                    content=metadata.get('_feed_content_key')
                    if valid(metadata.get('_feed_variant_key')):
                        matches={metadata['_feed_variant_key']}
                    elif valid(content):
                        matches={content}
                    else:
                        matches={candidate.variant for candidate in by_publisher[feed.publisher].values()
                                 if candidate.body_digest==metadata.get('_body_digest')
                                 and candidate.published is not None and candidate.published==metadata.get('published','')}
                    if matches!={feed.variant}:actual=None
            if actual is None and legacy is not None:
                metadata=json.loads(legacy)
                if not isinstance(metadata,dict):metadata={}
                key=metadata.get('_feed_id_key')
                origin=metadata.get('_feed_origin_key') or metadata.get('_feed_entry_key')
                if valid(metadata.get('_feed_variant_key')):
                    matches={feed.publisher} if key==feed.publisher and metadata['_feed_variant_key']==feed.variant else set()
                elif collision:
                    content=metadata.get('_feed_content_key')
                    candidates=by_legacy[feed.legacy].values()
                    matches={candidate.variant for candidate in candidates
                             if (candidate.variant==content if valid(content) else
                                 candidate.body_digest==metadata.get('_body_digest') and candidate.published is not None
                                 and candidate.published==metadata.get('published',''))}
                    matches={feed.publisher} if matches=={feed.variant} else set()
                elif valid(key):
                    matches={key} if key==feed.publisher else set()
                elif valid(origin):
                    matches={candidate.publisher for candidate in by_legacy[feed.legacy].values() if candidate.origin==origin}
                else:
                    matches={candidate.publisher for candidate in by_legacy[feed.legacy].values()
                             if valid(metadata.get('_body_digest')) and
                             (candidate.body_digest==metadata['_body_digest'] or candidate.volatile_body or
                              candidate.empty_body_repair and candidate.published and metadata['_body_digest']==_EMPTY_BODY)
                             and candidate.published is not None and candidate.published==metadata.get('published','')}
                if matches=={feed.publisher}:
                    actual=feed.legacy
                else:
                    # Unknown old publisher IDs cannot safely absorb the new
                    # identified content, including a one-entry feed window.
                    # Keep the old row's flags/history, but split the new row.
                    split_pages.add(feed.page)
                    if collision:retired.add(feed.legacy)
            if collision and actual is None and valid(variant_native_key) and variant_native_key!=feed.publisher:
                raise ValueError('Cached publisher identity disagrees; keeping cached content')
            actual=actual or (native_id(prepared.source_id,feed.variant) if collision else row.identity)
            key=feed.variant if collision else feed.publisher
            if actual in claimed and claimed[actual]!=key:
                raise ValueError('Publisher identities conflict; keeping cached content')
            claimed[actual]=key
            resolved[number]=row._replace(identity=actual)
        start+=size
    return replace(prepared,rows=tuple(resolved)),split_pages,retired-set(claimed)


def _write_history(connection, prepared, identity, metadata, version, timestamp):
    """One metadata record at a time; rejected custom writes roll back the import."""
    columns=','.join(name+' = ?' for name in queue_store.PROJECTION_NAMES)
    entry,variant=metadata.get('_feed_entry_key',''),metadata.get('_feed_variant_key','')
    if valid(variant):
        expression="json_set(data,'$._feed_variant_key',?,'$._feed_entry_key',?)" if entry else \
                   "json_remove(json_set(data,'$._feed_variant_key',?),'$._feed_entry_key')"
        values=(variant,entry) if entry else (variant,)
    else:
        expression="json_set(data,'$._feed_entry_key',?)"
        values=(entry,)
    connection.execute(f'UPDATE items SET data={expression} WHERE source_id=? AND item_id=?',
                       (*values,prepared.source_id,identity)).close()
    changed=json.dumps(metadata)
    if version!=prepared.summary_version or not isinstance(metadata.get('_story_url'),str):
        # Old destination semantics remain pending, not certified as current.
        connection.execute('UPDATE items SET summary=?,summary_version=?,queue_digest=?,queue_version=0 '
            'WHERE source_id=? AND item_id=?',
            (changed,version,hashlib.sha256(changed.encode()).hexdigest(),prepared.source_id,identity)).close()
        queue_version=0
    else:
        projection=queue_store.projection(changed,timestamp)
        connection.execute(f"UPDATE items SET summary=?,summary_version=?,{columns} WHERE source_id=? AND item_id=?",
            (changed,prepared.summary_version,*projection,prepared.source_id,identity)).close()
        queue_version=prepared.projection_version
    check=connection.execute(f'SELECT summary_version,queue_version,{SPLIT},{VARIANT} FROM items WHERE source_id=? AND item_id=?',
        (prepared.source_id,identity))
    try:current=check.fetchone()
    finally:check.close()
    if current!=(version,queue_version,int(valid(entry)),variant if valid(variant) else ''):
        raise ValueError('Source rejected publisher identity metadata; keeping cached content')


def split_history(connection, prepared, pages, timestamp, retired=()):
    where=predicate(prepared.summary_version)
    for identity in retired:
        cursor=connection.execute('SELECT summary,summary_version FROM items WHERE source_id=? AND item_id=?',
                                  (prepared.source_id,identity))
        try:found=cursor.fetchone()
        finally:cursor.close()
        if found is None:continue
        summary,version=found
        try:metadata=json.loads(summary)
        except (ValueError,TypeError):metadata=None
        # An unmatched historical record is not a newly certified content
        # version. Its private placeholder never matches a future feed variant.
        variant=hashlib.sha256((prepared.source_id+'\0unmatched-feed-history\0'+identity).encode()).hexdigest()
        if not isinstance(metadata,dict) or version not in (1,2):
            connection.execute("UPDATE items SET data=json_set(data,'$._feed_variant_key',?), "
                               'summary=NULL,summary_version=0,queue_version=0 WHERE source_id=? AND item_id=?',
                               (variant,prepared.source_id,identity)).close()
            continue
        if valid(metadata.get('_feed_variant_key')):continue
        metadata['_feed_variant_key']=variant
        if metadata.get('_story_url'):
            metadata['_feed_entry_key']=feed_versions.entry_key(identity,variant)
        else:
            metadata.pop('_feed_entry_key',None)
        _write_history(connection,prepared,identity,metadata,version,timestamp)
    for page in pages:
        while True:
            cursor=connection.execute(f"SELECT item_id,summary,summary_version FROM items INDEXED BY {INDEX} "
                f"WHERE {where} AND source_id=? AND {PAGE}=? AND {SPLIT}=0 "
                f"AND coalesce({_field('_story_url')}, '') != '' LIMIT ?",
                (prepared.source_id,page,1))
            try:rows=cursor.fetchall()
            finally:cursor.close()
            if not rows:break  # One metadata record at a time, even for large old summaries.
            for identity,summary,version in rows:
                metadata=json.loads(summary)
                origin=metadata.get('_feed_origin_key')
                if not valid(origin):
                    origin=hashlib.sha256((prepared.source_id+'\0stored-feed\0'+str(metadata.get('_feed_id_key',''))).encode()).hexdigest()
                if not metadata.get('_story_url'):
                    # Empty destinations already use row identity, not a shared
                    # URL group. There is no safe link authority to manufacture.
                    continue
                variant=metadata.get('_feed_variant_key')
                metadata['_feed_entry_key']=feed_versions.entry_key(origin,variant) if valid(variant) else origin
                _write_history(connection,prepared,identity,metadata,version,timestamp)
