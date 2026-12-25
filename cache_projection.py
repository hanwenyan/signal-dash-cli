"""Repair only known dashboard-owned derived indexes, never user indexes/data."""
import re


def normalized(sql):
    return re.sub(r'\s+', ' ', sql.casefold().replace('if not exists ', '').strip())


def ensure_index(connection,name,columns,predicate,legacy=(),*,legacy_shapes=()):
    desired=f'CREATE INDEX {name} ON items ({columns}) WHERE {predicate}'
    row=connection.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?",(name,)).fetchone()
    if row and normalized(row[0] or '')==normalized(desired):
        return
    known={normalized(f'CREATE INDEX {name} ON items ({columns}) WHERE {where}') for where in legacy}
    known.update(normalized(f'CREATE INDEX {name} ON items ({old_columns}) WHERE {where}')
                 for old_columns,where in legacy_shapes)
    if row and normalized(row[0] or '') not in known:
        raise ValueError('A reserved derived queue index has an unknown definition; it was not replaced')
    if row:
        connection.execute(f'DROP INDEX {name}')
    connection.execute(desired)


def ensure_trigger(connection, name, desired, legacy=()):
    """Upgrade a reserved trigger only when its complete definition is known."""
    row = connection.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?", (name,)).fetchone()
    if row and normalized(row[0] or '') == normalized(desired):
        return
    if row and normalized(row[0] or '') not in {normalized(sql) for sql in legacy}:
        raise ValueError('A reserved derived queue trigger has an unknown definition; it was not replaced')
    if row:
        connection.execute(f'DROP TRIGGER {name}')
    connection.execute(desired)


def source_trigger_definitions():
    """Canonical item/source triggers, shared by setup and optional count proofs."""
    legacy_summary = """CREATE TRIGGER invalidate_item_summary AFTER UPDATE OF data ON items
           WHEN NEW.data != OLD.data AND NEW.summary IS OLD.summary AND NEW.summary_version = OLD.summary_version
           BEGIN
             UPDATE items SET summary = NULL, summary_version = 0
             WHERE source_id = NEW.source_id AND item_id = NEW.item_id;
           END"""
    summary = legacy_summary.replace('AND NEW.summary_version = OLD.summary_version',
        '''AND NEW.summary_version = OLD.summary_version AND
           CASE WHEN json_valid(NEW.data) AND json_valid(OLD.data)
             THEN json_type(NEW.data, '$.body') IS NOT json_type(OLD.data, '$.body')
               OR json_extract(NEW.data, '$.body') IS NOT json_extract(OLD.data, '$.body')
               OR json_remove(NEW.data, '$.body') IS NOT json_remove(OLD.data, '$.body')
             ELSE 1 END''')
    legacy_projection = """CREATE TRIGGER invalidate_queue_projection AFTER UPDATE OF summary ON items
           WHEN NEW.summary IS NOT OLD.summary AND NEW.queue_digest IS OLD.queue_digest
           BEGIN
             UPDATE items SET queue_version = 0 WHERE source_id = NEW.source_id AND item_id = NEW.item_id;
           END"""
    projection = legacy_projection.replace('AND NEW.queue_digest IS OLD.queue_digest',
        'AND NEW.queue_digest IS OLD.queue_digest AND NEW.queue_version = OLD.queue_version')
    result = [('invalidate_item_summary',summary,(legacy_summary,)),
              ('invalidate_queue_projection',projection,(legacy_projection,))]
    for event,reference,condition in (('INSERT','NEW','1'),
                                      ('UPDATE OF data','NEW','NEW.data IS NOT OLD.data'),
                                      ('DELETE','OLD','1')):
        name = event.split()[0].lower()
        result.append(('invalidate_feed_digest_'+name,
            f"""CREATE TRIGGER IF NOT EXISTS invalidate_feed_digest_{name}
            AFTER {event} ON items WHEN {condition}
            BEGIN UPDATE source_state SET feed_digest = ''
                WHERE source_id = {reference}.source_id AND feed_digest != ''; END""",()))
        result.append(('invalidate_publication_date_'+name,
            f"""CREATE TRIGGER IF NOT EXISTS invalidate_publication_date_{name}
            AFTER {event} ON items WHEN {condition}
            BEGIN UPDATE source_state SET newest_published = NULL
                WHERE source_id = {reference}.source_id AND newest_published IS NOT NULL; END""",()))
    return tuple(result)


def source_triggers_known(connection):
    """Custom triggers may affect unrelated rows; keep their full recount path."""
    expected = {name:normalized(sql) for name,sql,_ in source_trigger_definitions()}
    seen = set()
    cursor = connection.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' UNION ALL "
                                "SELECT name,sql FROM sqlite_temp_master WHERE type='trigger'")
    try:
        for name,sql in cursor:
            if name in seen or name not in expected or normalized(sql or '')!=expected[name]:
                return False
            seen.add(name)
    finally:
        cursor.close()
    return seen==set(expected)
