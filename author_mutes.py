"""Personal Reddit author filters; no post flags, config edits or network."""
import hashlib
import json
import re
from urllib.parse import urlsplit

MAX_MUTES = 100


def normalize(value):
    return value.strip().casefold().removeprefix('/u/').removeprefix('u/')


def valid_author(value):
    author = normalize(value)
    return author if re.fullmatch(r'[a-z0-9_-]{1,32}', author) else ''


def supports(source):
    try:
        parsed = urlsplit(source.get('url', ''))
        host = (parsed.hostname or '').lower()
        return source.get('type') == 'rss' and parsed.scheme in {'http', 'https'} and (host == 'reddit.com' or host.endswith('.reddit.com'))
    except ValueError:
        return False


def scope(source):
    if not supports(source):
        raise ValueError('Author controls require a Reddit RSS source.')
    return source['id'], hashlib.sha256(json.dumps([source['type'], source['url']]).encode()).hexdigest()


def initialize(connection):
    connection.execute('''CREATE TABLE IF NOT EXISTS author_mutes (
        source_id TEXT NOT NULL, source_key TEXT NOT NULL, author TEXT NOT NULL,
        PRIMARY KEY(source_id, source_key, author))''')


def read(connection, source):
    identity, key = scope(source)
    rows = connection.execute('SELECT author FROM author_mutes WHERE source_id=? AND source_key=? ORDER BY author LIMIT ?',
                              (identity, key, MAX_MUTES + 1)).fetchall()
    if len(rows) > MAX_MUTES or any(valid_author(row[0]) != row[0] for row in rows):
        raise ValueError('Stored author filters are invalid; check the local cache.')
    return tuple(row[0] for row in rows)


def merge(source, authors):
    base = source.setdefault('_configured_exclude_authors', source.get('exclude_authors', '[]'))
    source['exclude_authors'] = json.dumps(list(dict.fromkeys([*json.loads(base or '[]'), *authors])))
    source['_personal_author_mutes'] = json.dumps(authors)


def apply(connection, source):
    if supports(source):
        merge(source, read(connection, source))


def set_muted(connection, source, value, muted):
    author = valid_author(value)
    if not author:
        raise ValueError('The selected post has no usable Reddit author.')
    identity, key = scope(source)
    with connection:
        current = read(connection, source)
        if muted and author not in current:
            if len(current) >= MAX_MUTES:
                raise ValueError('This source has 100 author mutes; remove one before adding another.')
            connection.execute('INSERT INTO author_mutes VALUES(?,?,?)', (identity, key, author))
        elif not muted:
            connection.execute('DELETE FROM author_mutes WHERE source_id=? AND source_key=? AND author=?', (identity, key, author))
        result = read(connection, source)
    merge(source, result)  # Publish only after commit; failures preserve UI state.
    return result


def owner(source, item, sources):
    if supports(source):
        return source
    if item.get('_health_source_id'):
        return next((candidate for candidate in sources if candidate.get('id') == item['_health_source_id'] and supports(candidate)), None)
    members = item.get('_group_items')
    representative = members[0] if isinstance(members, (list, tuple)) and members else item
    identity = representative.get('_source_id', '')
    return next((candidate for candidate in sources if candidate.get('id') == identity and supports(candidate)), None)


def current_author(item, source):
    members = item.get('_group_items')
    representative = members[0] if isinstance(members, (list, tuple)) and members else item
    if representative.get('_source_id') != source['id']:
        return ''
    return valid_author(representative.get('author', ''))
