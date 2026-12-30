"""SQLite-backed queues with bounded decoded pages and complete lazy bodies.

Only derived ordering/filter fields are indexed. Original JSON, item identities,
and read/save/hide flags remain in the existing items table. No archive-wide
Python metadata list is required for counting, selection, or navigation.
"""

from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import json
import sqlite3
import time

from content_cache import retained_size
from cache_snapshot import PreparedItems
from item_store import BodyReference
import date_rules
import financial_signals
import model_signals
import source_groups
import content_filters
import brief
import story_keys


PROJECTION_VERSION = 4
PAGE_SIZE = 64
KEY_PACKET_BYTES = 64 * 1024
SOURCE_SIGNATURE_BYTES = 1024 * 1024
PAGE_CACHE_ENTRIES = 8
PAGE_CACHE_BYTES = 4 * 1024 * 1024


class MetadataPending(Exception):
    """The UI must request this cold metadata from its reader, never block."""
PROJECTION_COLUMNS = (
    ('queue_story', 'TEXT'), ('queue_time', 'REAL'), ('queue_media', 'INTEGER'),
    ('queue_title', 'TEXT'), ('queue_author', 'TEXT'), ('queue_categories', 'TEXT'),
    ('queue_digest', 'TEXT'),
    ('queue_until', 'REAL'),
    # Existing v4 summaries cannot contain article hints, so the empty default
    # is already correct for them; no archive-wide body/projection rewrite.
    ('queue_finance', "TEXT NOT NULL DEFAULT ''"),
    ('queue_version', 'INTEGER NOT NULL DEFAULT 0'),
)
PROJECTION_NAMES = tuple(name for name, _ in PROJECTION_COLUMNS)
_MEMBERSHIP_FIELDS = tuple(name for name in PROJECTION_NAMES if name != 'queue_digest')
_MEMBERSHIP_INDICES = tuple(index for index,name in enumerate(PROJECTION_NAMES) if name != 'queue_digest')


def normalized_filters(item):
    """Runtime casefold rules shared by full projection and legacy validation."""
    try:
        categories = json.loads(item.get('categories', '[]'))
    except (TypeError, ValueError):
        categories = []
    categories = sorted({category.strip().casefold() for category in categories if isinstance(category, str)}) if isinstance(categories, list) else []
    author = str(item.get('author') or item.get('sender', '')).strip().casefold().removeprefix('/u/').removeprefix('u/')
    return str(item.get('title', '')).casefold(), author, json.dumps(categories)


def projection(summary: str, timestamp) -> tuple:
    item = json.loads(summary)
    article = financial_signals.article_match(item)
    filters = normalized_filters(item)
    try:
        images = json.loads(item.get('images', '[]'))
    except (TypeError, ValueError):
        images = []
    has_image = bool(item.get('image')) or (isinstance(images, list) and any(images))
    published = str(item.get('published',''))
    stamp = timestamp(published)
    return (story_keys.group_key(item, item['_story_url']), stamp,
            int(has_image or bool(item.get('video'))), *filters,
            hashlib.sha256(summary.encode()).hexdigest(), date_rules.until(published,stamp),
            financial_signals.ARTICLE_VERSION + ':' + article if article else '', PROJECTION_VERSION)


@dataclass(frozen=True)
class SourcePolicy:
    identity: str
    rank: int
    mail: bool
    local: bool
    titles: tuple[str, ...]
    authors: tuple[str, ...]
    categories: tuple[str, ...]
    group: str = ''
    overview: bool = True
    curate: bool = False
    imported: bool = False


def policies(sources, filter_values) -> tuple[SourcePolicy, ...]:
    return tuple(SourcePolicy(source['id'], rank, source['type'] == 'gmail', source['type'] == 'local',
                              *(filter_values(source.get(field, '')) for field in
                                ('exclude_title_terms', 'exclude_authors', 'exclude_categories')),
                              group=source_groups.group_key(source), overview=source_groups.overview_enabled(source),
                              curate=content_filters.enabled(source) and source['type'] in {'rss', 'index', 'huggingface', 'sec'},
                              imported=source['type'] == 'json')
                 for rank, source in enumerate(sources) if source.get('type') != 'combined')


def today_membership(settings, cutoff='?'):
    # Explicit --json imports can be previewed immediately without fake dates.
    dated = f'queue_until IS NOT NULL AND queue_until >= {cutoff} AND (queue_until > {cutoff} OR queue_until = queue_time)'
    if any(policy.imported for policy in settings):
        dated = f'(is_import = 1 AND queue_time IS NULL) OR ({dated})'
    return f'(is_local = 0 AND ({dated}))'


def overview_exclusions(settings):
    # Production source IDs are unique; opt-out still wins for repeated legacy
    # policies, consistently in page plans and the shared badge/delta query.
    return tuple(dict.fromkeys(policy.identity for policy in settings if not policy.overview))


def filter_expression(settings: tuple[SourcePolicy, ...]) -> tuple[str, tuple]:
    grouped = {}
    for source in settings:
        clauses, arguments = grouped.setdefault(source.identity, ([], []))
        for term in source.titles:
            clauses.append('WHEN instr(i.queue_title, ?) > 0 THEN ?')
            arguments.extend((term, f'Title contains {term!r}'))
        for term in source.authors:
            author = term.strip().casefold().removeprefix('/u/').removeprefix('u/')
            clauses.append("WHEN i.queue_author != '' AND i.queue_author = ? THEN ?")
            arguments.extend((author, f'Author matches {term!r}'))
        for term in source.categories:
            clauses.append('WHEN EXISTS (SELECT 1 FROM json_each(i.queue_categories) WHERE value = ?) THEN ?')
            arguments.extend((term, f'Category matches {term!r}'))
    dispatch, arguments = [], []
    for identity, (clauses, terms) in grouped.items():
        if clauses:
            dispatch.append('WHEN ? THEN CASE ' + ' '.join(clauses) + " ELSE '' END")
            arguments.extend((identity, *terms))
    expression = 'CASE i.source_id ' + ' '.join(dispatch) + " ELSE '' END" if dispatch else "''"
    curated = tuple(dict.fromkeys(source.identity for source in settings if source.curate))
    if curated:
        # Compile the shared rules once, not once per configured source. User
        # mutes/literal filters short-circuit before the optional noise hints.
        expression = ("COALESCE(NULLIF(" + expression + ", ''), CASE WHEN i.source_id IN ("
                      + ','.join('?' for _ in curated) + ') THEN '
                      + content_filters.sql_reason() + " ELSE '' END)")
        arguments.extend(curated)
    return expression, tuple(arguments)


@dataclass(frozen=True)
class QueryPlan:
    base: str
    arguments: tuple
    order: str
    raw: bool
    page_base: str = ''
    page_arguments: tuple = ()
    view: str = ''

    @property
    def winners(self) -> str:
        if self.raw:
            return self.base + ', winners AS (SELECT * FROM eligible) '
        return (self.base + ', ranked AS (SELECT *, ROW_NUMBER() OVER '
                f'(PARTITION BY group_key ORDER BY {self.order}) AS representative FROM eligible), '
                'winners AS (SELECT * FROM ranked WHERE representative = 1) ')

    def keys_sql(self, identities: tuple | None = None) -> str:
        return self._keys_sql(identities)

    def _keys_sql(self, identities=None, *, boundary='', reverse=False, anchors=False, paged=False):
        # Window-ranking every archived record defeats LIMIT at the top of a
        # queue. An indexed predecessor lookup chooses the same representative
        # while allowing source-position scans to stop at the requested page.
        if self.order == 'position, ident':
            before = '(r.position < e.position OR (r.position = e.position AND r.ident < e.ident))'
            order = 'e.position DESC, e.ident DESC' if reverse else 'e.position, e.ident'
        else:
            before = ('(COALESCE(r.queue_time,0) > COALESCE(e.queue_time,0) OR '
                      '(COALESCE(r.queue_time,0) = COALESCE(e.queue_time,0) AND '
                      '(r.source_rank < e.source_rank OR (r.source_rank = e.source_rank AND '
                      '(r.position < e.position OR (r.position = e.position AND r.ident < e.ident))))))')
            order = ('COALESCE(e.queue_time,0), e.source_rank DESC, e.position DESC, e.ident DESC' if reverse else
                     'COALESCE(e.queue_time,0) DESC, e.source_rank, e.position, e.ident')
        indexed = paged and bool(self.page_base)
        predecessors = 'predecessors' if indexed else 'eligible'
        predicate = '1' if self.raw else (f"(e.queue_story = '' OR NOT EXISTS (SELECT 1 FROM {predecessors} r "
                                           f'WHERE r.queue_story = e.queue_story AND r.ident != e.ident AND {before}))')
        if identities is not None:
            predicate += ' AND e.ident IN (' + ','.join('?' for _ in identities) + ')'
        if boundary:
            # Only restrict the displayed candidate. The predecessor lookup
            # must still see earlier members so a later duplicate cannot become
            # a new representative merely because it is beyond the cursor.
            predicate += ' AND (' + boundary + ')'
        if indexed:
            base = self.page_base
        elif self.order == 'position, ident' or self.raw or identities is not None:
            base = self.base.replace('eligible AS (', 'eligible AS NOT MATERIALIZED (')
        else:
            # Combined ordering already visits the eligible scope. Share its
            # compact keys so each duplicate's predecessor check does not
            # repeat configured-source joins and filters. Source/raw/targeted
            # scans keep their indexed early exit; no body or summary is shared.
            base = self.base
            if self.page_base and self.view in {'unread', 'today'}:
                # A complete Unread prefix (OFFSET/full-key enumeration) is
                # cheaper as one shared scope than repeated ordered probes.
                # Visit each configured source once even with the order index.
                base = base.replace('FROM items i JOIN configured c ON c.source_id = i.source_id',
                                    'FROM configured c CROSS JOIN items i INDEXED BY items_source_position ON c.source_id = i.source_id')
            base = base.replace('eligible AS (SELECT * FROM candidates',
                                     'eligible AS MATERIALIZED (SELECT ident, group_key, queue_story, '
                                     'queue_time, source_rank, position FROM candidates')
        fields = 'e.ident, e.group_key' + (', COALESCE(e.queue_time,0), e.source_rank, e.position' if anchors else '')
        return base + f' SELECT {fields} FROM eligible e WHERE {predicate} ORDER BY {order}'

    def key_page(self, limit, *, offset=0, after=None, before=None):
        """Return bounded keys and ordering anchors, without earlier OFFSET work.

        Reverse pages are closest-first; callers reverse them for display.
        Anchors are (rowid, group key, coalesced time, source rank, position).
        """
        if limit < 1 or offset < 0 or (after is not None and before is not None):
            raise ValueError('invalid key page')
        anchor = before if before is not None else after
        if anchor is not None and (offset or len(anchor) != 5):
            raise ValueError('a cursor cannot be combined with an offset')
        indexed = bool(self.page_base) and offset == 0
        boundary, parameters = '', self.page_arguments if indexed else self.arguments
        reverse = before is not None
        if anchor is not None:
            identity, _, stamp, rank, position = anchor
            comparison = '<' if reverse else '>'
            if self.order == 'position, ident':
                boundary = f'(e.position,e.ident) {comparison} (?,?)'
                parameters += (position, identity)
            else:
                date_comparison = '>' if reverse else '<'
                boundary = (f'COALESCE(e.queue_time,0) {date_comparison} ? OR '
                            f'(COALESCE(e.queue_time,0) = ? AND (e.source_rank,e.position,e.ident) {comparison} (?,?,?))')
                if indexed:
                    # The inclusive date range permits an index seek in either
                    # direction. The complete cursor still resolves ties; only
                    # displayed candidates are bounded, never predecessors.
                    boundary = f'COALESCE(e.queue_time,0) {date_comparison}= ? AND ({boundary})'
                    parameters += (stamp,)
                parameters += (stamp, stamp, rank, position, identity)
        sql = self._keys_sql(boundary=boundary, reverse=reverse, anchors=True, paged=indexed) + ' LIMIT ?'
        parameters += (limit,)
        if offset:
            sql += ' OFFSET ?'
            parameters += (offset,)
        return sql, parameters

    def ordinal_sql(self, predicate):
        # Resolve one eligible target through its story/item index first. A
        # group's representative precedes the target exactly when any eligible
        # member does, so counting distinct prefix groups needs no full ranking.
        # The bounded target and prefix share one SQLite statement/snapshot.
        base = self.base.replace('eligible AS (', 'eligible AS NOT MATERIALIZED (')
        before = ('(e.position,e.ident) < (t.position,t.ident)' if self.order == 'position, ident' else
                  '(COALESCE(e.queue_time,0) > t.stamp OR (COALESCE(e.queue_time,0) = t.stamp '
                  'AND (e.source_rank,e.position,e.ident) < (t.source_rank,t.position,t.ident)))')
        if self.order != 'position, ident':
            # Implied by the exact prefix below, but the explicit range lets
            # SQLite seek the existing time index instead of visiting older rows.
            before = 'COALESCE(e.queue_time,0) >= t.stamp AND ' + before
        # An identity-only lookup must not promote a nonrepresentative member.
        # Canonical lookups choose the earliest eligible member of that story.
        ordinal = ('COUNT(*)' if self.raw else 'CASE WHEN COALESCE(MAX(e.group_key = t.group_key),0) '
                   'THEN NULL ELSE COUNT(DISTINCT e.group_key) END')
        return (base + ', selected AS MATERIALIZED (SELECT ident, group_key, COALESCE(queue_time,0) AS stamp, '
                f'source_rank, position FROM eligible WHERE {predicate} ORDER BY {self.order} LIMIT 1) '
                f'SELECT (SELECT {ordinal} FROM eligible e WHERE {before}) FROM selected t')


@dataclass(frozen=True)
class FlagSnapshot:
    generation: int
    clock_generation: int
    restriction: str
    arguments: tuple
    counts: tuple
    alternate: tuple | None = None


@dataclass(frozen=True)
class SourceMembershipSnapshot:
    generation: int
    clock_generation: int
    source_id: str
    signature: str
    order_signature: str


@dataclass(frozen=True)
class SelectionTicket:
    version: tuple
    index: int
    key: tuple


@dataclass(frozen=True)
class AuthorSnapshot:
    source_id: str
    author: str
    settings: tuple[SourcePolicy, ...]
    revision: int
    delta: FlagSnapshot | None


def plan(settings: tuple[SourcePolicy, ...], *, source_id: str = '', view: str = '',
         raw: bool = False, include_filtered: bool = False, cutoff: float = 0) -> QueryPlan:
    topic = source_groups.topic_key(view)
    if topic:
        if raw:
            raise ValueError('raw rows require an individual source')
        settings = tuple(policy for policy in settings if policy.group in source_groups.view_groups(view))
        if not settings:
            raise ValueError('unknown topic view')
    elif view not in {'', 'today', 'unread', 'saved', 'media', 'mail'}:
        raise ValueError('unknown queue view')
    if view in {'today', 'unread'}:
        excluded = set(overview_exclusions(settings))
        settings = tuple(policy for policy in settings if policy.identity not in excluded)
    expression, filter_arguments = filter_expression(settings)
    source_rows = [(policy.identity, policy.rank, policy.mail, policy.local, policy.group, policy.imported)
                   for policy in settings]
    values = ','.join('(?,?,?,?,?,?)' for _ in source_rows) or '(NULL,0,0,0,\'\',0)'
    arguments = tuple(value for row in source_rows for value in row) + filter_arguments
    restriction = ''
    if source_id:
        restriction = ' AND i.source_id = ?'
        arguments += (source_id,)
    membership = ['1'] if raw or include_filtered else ["(reason = '' OR saved = 1)"]
    if view == 'today':
        membership.append(today_membership(settings))
        arguments += (cutoff,cutoff)
    elif source_groups.is_unread_view(view):
        membership.append('read = 0')
    elif view == 'saved':
        membership.append('saved = 1')
    elif view == 'media':
        membership.append('queue_media = 1')
    elif view == 'mail':
        membership.append('is_mail = 1')
    if view == 'finance-updates':
        membership.append("(topic = 'business & finance' OR finance_match != '')")
    elif view == 'ai-updates':
        membership.append("(topic = 'ai labs & apis' OR model_match != '')")
    key = ("'row:' || i.rowid" if raw else
           "CASE WHEN i.queue_story != '' THEN 'url:' || i.queue_story "
           "ELSE 'item:' || i.source_id || char(0) || i.item_id END")
    # Date-bounded Today work must start with the items time index, not scan
    # every archived position once per configured source before checking dates.
    join = 'CROSS JOIN' if view == 'today' else 'JOIN'
    configured = f'WITH configured(source_id, source_rank, is_mail, is_local, topic, is_import) AS (VALUES {values})'
    finance_match = ("CASE WHEN c.topic = 'ai labs & apis' AND i.read = 0 THEN " + financial_signals.sql_item_match('i.queue_title', 'i.queue_finance') + " ELSE '' END"
                     if any(policy.group == 'ai labs & apis' for policy in settings) else "''")
    model_match = ("CASE WHEN c.topic = 'business & finance' AND i.read = 0 THEN " + model_signals.sql_match('i.queue_title') + " ELSE '' END"
                   if any(policy.group == 'business & finance' for policy in settings) else "''")
    candidates = ('SELECT i.rowid AS ident, i.source_id, i.item_id, i.position, '
                  'i.queue_story, i.queue_time, i.queue_until, i.queue_media, i.read, i.saved, c.source_rank, c.is_mail, c.is_local, c.topic, c.is_import, '
                  f'{finance_match} AS finance_match, {model_match} AS model_match, {expression} AS reason, {key} AS group_key FROM items i {join} configured c ON c.source_id = i.source_id '
                  f'WHERE i.hidden = 0 AND i.queue_version = {PROJECTION_VERSION}{restriction}')
    membership_sql = ' AND '.join(membership)
    base = configured + ', candidates AS (' + candidates + '), eligible AS (SELECT * FROM candidates WHERE ' + membership_sql + ')'
    order = 'position, ident' if source_id else 'COALESCE(queue_time,0) DESC, source_rank, position, ident'
    page_base, page_arguments = '', ()
    if (view == 'today' or source_groups.is_unread_view(view)) and not source_id and not raw:
        page_configured, page_prefix_arguments = configured, arguments
        if all(isinstance(identity, str) and type(rank) is int and -(1 << 63) <= rank < (1 << 63)
               and type(mail) is bool and type(local) is bool and isinstance(topic, str) and type(imported) is bool
               for identity, rank, mail, local, topic, imported in source_rows):
            # VALUES IDs have no text affinity. A small typed source projection
            # allows indexed joins on both page candidates and predecessors.
            # Nonstandard scalar callers keep the original binding semantics.
            page_configured = ('WITH configured(source_id,source_rank,is_mail,is_local,topic,is_import) AS MATERIALIZED '
                               "(SELECT CAST(json_extract(value,'$[0]') AS TEXT)," +
                               ','.join(f"json_extract(value,'$[{index}]')" for index in range(1, 6)) +
                               ' FROM json_each(?))')
            page_prefix_arguments = ((json.dumps(source_rows),) + filter_arguments +
                                     ((cutoff, cutoff) if view == 'today' else ()))
        # Update shortcuts share Unread's read=0 ordering, but retain their
        # full topic/headline/filter scope in both candidate definitions.
        # Keep the ordinary base for counts, member loads and targeted search.
        # Pages scan in date order and stop at LIMIT, while a separate
        # indexed story probe finds earlier eligible duplicates. Sharing that
        # scan with the probe made SQLite choose a date-range scan per member.
        table = f'FROM items i {join} configured'
        index = 'INDEXED BY items_today_order ' if view == 'today' else ''
        ordered = candidates.replace(table, f'FROM items i {index}CROSS JOIN configured')
        earlier = candidates.replace(table,
                                     'FROM items i INDEXED BY items_queue_story JOIN configured')
        page_base = (page_configured + ', candidates AS NOT MATERIALIZED (' + ordered +
                     '), eligible AS NOT MATERIALIZED (SELECT * FROM candidates WHERE ' + membership_sql +
                     '), duplicate_candidates AS NOT MATERIALIZED (' + earlier +
                     '), predecessors AS NOT MATERIALIZED (SELECT * FROM duplicate_candidates WHERE ' + membership_sql + ')')
        # Both candidate definitions bind the same literal filter policy. The
        # configured-source values are shared. Today's cutoff predicate must
        # also be bound for the separate complete predecessor scope.
        page_arguments = page_prefix_arguments + filter_arguments + ((cutoff, cutoff) if view == 'today' else ())
    return QueryPlan(base, arguments, order, raw, page_base, page_arguments, view)


def count_values(connection, settings, cutoff, restriction='', arguments=(), *, include_filtered=False,rowid_lookup=False,both=False):
    if type(both) is not bool:raise ValueError('paired count mode must be boolean')
    query = plan(settings, include_filtered=True)
    if type(rowid_lookup) is not bool or rowid_lookup and not restriction:
        raise ValueError('rowid count access needs a bounded restriction')
    base = query.base.replace(f'WHERE i.hidden = 0 AND i.queue_version = {PROJECTION_VERSION}',
                              f'WHERE i.hidden = 0 AND i.queue_version = {PROJECTION_VERSION}' + restriction)
    if rowid_lookup:
        # A configured-source join can otherwise choose a full source-index
        # scan before testing the sparse rowid set. Match load_keys' bounded
        # integer-primary-key path; membership/filter expressions are unchanged.
        base=base.replace('FROM items i JOIN configured','FROM items i NOT INDEXED CROSS JOIN configured')
    # Counts consume every eligible member, unlike LIMIT-driven pages. Share
    # one compact projection so each source filter runs once, not once for
    # every badge expression. Retain booleans, not reason strings/dates.
    # Keep story restrictions ahead of the fence; flag deltas still touch
    # only their indexed canonical story.
    recent = today_membership(settings, repr(cutoff))
    base = base.replace('eligible AS (SELECT * FROM candidates',
                        'eligible AS MATERIALIZED (SELECT source_id, group_key, read, saved, '
                        "(reason != '') AS excluded, " + recent +
                        " AS recent, queue_media, is_mail, topic, (finance_match != '') AS finance_match, (model_match != '') AS model_match FROM candidates")
    parameters = query.arguments + arguments
    include = include_filtered
    visible = '1' if include else '(excluded = 0 OR saved = 1)'
    alternate_visible = '(excluded = 0 OR saved = 1)' if include else '1'
    alternate_physical=(f', COUNT(DISTINCT CASE WHEN {alternate_visible} THEN group_key END) AS other_total, '
                        f'COUNT(DISTINCT CASE WHEN {alternate_visible} AND read = 0 THEN group_key END) AS other_unread'
                        if both else '')
    physical = f''', physical AS (SELECT source_id, COUNT(*) AS raw,
        COUNT(DISTINCT CASE WHEN {visible} THEN group_key END) AS total,
        COUNT(DISTINCT CASE WHEN {visible} AND read = 0 THEN group_key END) AS unread,
        SUM(excluded = 1 AND saved = 0) AS filtered {alternate_physical} FROM eligible GROUP BY source_id)'''
    memberships = {
        'today': 'recent = 1',
        'unread': 'read = 0', 'saved': 'saved = 1', 'media': 'queue_media = 1', 'mail': 'is_mail = 1',
    }
    memberships = {view: (predicate, ()) for view, predicate in memberships.items()}
    if excluded := overview_exclusions(settings):
        restriction = ' AND source_id NOT IN (' + ','.join('?' for _ in excluded) + ')'
        for view in ('today', 'unread'):
            predicate, _ = memberships[view]
            memberships[view] = (predicate + restriction, excluded)
    groups = dict.fromkeys(policy.group for policy in settings if policy.group)
    for group in groups:
        memberships[source_groups.TOPIC_PREFIX + group] = ('topic = ?', (group,))
    if any(group in groups for group in source_groups.view_groups('finance-updates')):
        memberships['finance-updates'] = ("read = 0 AND (topic = 'business & finance' OR finance_match = 1)", ())
    if any(group in groups for group in source_groups.view_groups('ai-updates')):
        memberships['ai-updates'] = ("read = 0 AND (topic = 'ai labs & apis' OR model_match = 1)", ())
    expressions, totals, outputs, labels = [], [], [], []
    for index, (view, (predicate, binds)) in enumerate(memberships.items()):
        # Only generated numeric aliases enter SQL. User group names and
        # source IDs are values, never SQL identifiers or predicates.
        alias = f'v{index}'
        # One state per story/view: absent=0, read-only=1, any unread=2.
        # MAX preserves both badges with one membership evaluation and
        # aggregate instead of independently computing total and unread.
        expressions.append(f'MAX(CASE WHEN {visible} AND {predicate} THEN 1 + (read = 0) ELSE 0 END) AS {alias}')
        parameters += binds
        totals.extend((f'COALESCE(SUM({alias} > 0),0) AS {alias}_total',
                       f'COALESCE(SUM({alias} = 2),0) AS {alias}_unread'))
        extra=''
        if both:
            other=f'w{index}'
            expressions.append(f'MAX(CASE WHEN {alternate_visible} AND {predicate} THEN 1 + (read = 0) ELSE 0 END) AS {other}')
            parameters += binds
            totals.extend((f'COALESCE(SUM({other} > 0),0) AS {other}_total',
                           f'COALESCE(SUM({other} = 2),0) AS {other}_unread'))
            extra=f',{other}_total,{other}_unread'
        outputs.append(f"SELECT 'view',?,0,{alias}_total,{alias}_unread,0{extra} FROM combined")
        labels.append(view)
    columns=',other_total,other_unread' if both else ''
    sql = (base + physical + ', combined_groups AS (SELECT ' + ','.join(expressions) +
           ' FROM eligible GROUP BY group_key), combined AS (SELECT ' + ','.join(totals) +
           f' FROM combined_groups), badge_rows(kind,identity,raw,total,unread,filtered{columns}) AS (' +
           f"SELECT 'source',source_id,raw,total,unread,filtered{columns} FROM physical UNION ALL " +
           ' UNION ALL '.join(outputs) +
           f') SELECT json_group_array(json_array(kind,identity,raw,total,unread,filtered{columns})) FROM badge_rows')
    cursor = connection.execute(sql, parameters + tuple(labels))
    physical, combined = {}, {}
    alternate_physical,alternate_combined={},{}
    try:
        # sqlite3 releases/reacquires the GIL while returning columns/rows.
        # One small badge result avoids dozens of foreground handoffs to
        # busy parsers. This encodes counts/IDs, never article bodies.
        for row in json.loads(cursor.fetchone()[0]):
            kind,identity,raw,total,unread,filtered=row[:6]
            if kind == 'source':
                physical[identity] = raw, total, unread, filtered
                if both:alternate_physical[identity]=raw,row[6],row[7],filtered
            else:
                combined[identity] = total, unread
                if both:alternate_combined[identity]=row[6],row[7]
    finally:
        cursor.close()
    # Both shortcuts share the compact count scan, including targeted flag/
    # source deltas. Cross-feed hints never read original article bodies.
    return ((physical,combined),(alternate_physical,alternate_combined)) if both else (physical,combined)


class QueueStore:
    def __init__(self, connection, sources, body_store, *, settings, deduplicate,
                 max_pages=PAGE_CACHE_ENTRIES, max_bytes=PAGE_CACHE_BYTES):
        if body_store.connection is not connection:
            raise ValueError('queue body store must belong to the current connection')
        self.connection, self.sources, self.body_store = connection, sources, body_store
        self.settings, self.deduplicate = settings, deduplicate
        self.max_pages, self.max_bytes = max_pages, max_bytes
        self.page_size = PAGE_SIZE
        self.include_filtered = False
        self.cutoff = time.time() - 86400
        self.generation = 0
        self.order_generation = 0
        self._order_identity = object()
        self.content_generation = 0
        self.clock_generation = 0
        self._revision = connection.total_changes
        self._pages = OrderedDict()
        self._page_loans = {}
        self.require_cached = False
        self._page_edges = {}
        self._media_choices = OrderedDict()
        self._media_bytes = 0
        self._bytes = self._decoded_rows = self._page_queries = 0
        self._counts = None
        self._filter_counts = {}
        self._today_counts_dirty = False
        self.closed = False

    def sync(self):
        if self.closed:
            raise RuntimeError('Queue session is closed')
        if self.connection.total_changes != self._revision:
            self.invalidate()

    def invalidate(self, *, content=True):
        self.generation += 1
        self.order_generation += 1
        self.content_generation += bool(content)
        self._revision = self.connection.total_changes
        for rows, _ in self._pages.values():
            for row in rows:
                self.remember_media(row)
        self._pages.clear()
        self._page_loans.clear()
        self._page_edges.clear()
        self._bytes = 0
        self._counts = None
        self._filter_counts.clear()
        self._today_counts_dirty = False

    def acknowledge_health(self):
        # Health-only commits must not invalidate unchanged item pages/searches.
        self._revision = self.connection.total_changes

    def tick(self, now=None):
        self.sync()
        cutoff = (time.time() if now is None else now) - 86400
        if cutoff == self.cutoff:
            return
        lower, upper = sorted((self.cutoff, cutoff))
        self.cutoff = cutoff
        if not self._today_boundary_changed(lower, upper):
            return
        self._invalidate_today()

    def _invalidate_today(self):
        """Expire only clock-dependent state; a handoff may supply fresh counts."""
        self.clock_generation += 1
        # Only Today depends on the rolling date. Keep source, Unread, Saved,
        # Media and Mail pages (and their search results) warm.
        for stamp in list(self._pages):
            if stamp[0][2] == 'today':
                rows, cost = self._pages.pop(stamp)
                self._page_edges.pop(stamp, None)
                for row in rows:
                    self.remember_media(row)
                self._bytes -= cost
        self._today_counts_dirty = self._counts is not None

    def _today_boundary_changed(self, lower, upper):
        excluded = set(overview_exclusions(self.settings))
        if not any(not policy.local and policy.identity not in excluded for policy in self.settings):
            return False
        query = plan(self.settings, view='today', include_filtered=self.include_filtered, cutoff=lower)
        cursor = self.connection.execute(query.base +
            ' SELECT 1 FROM eligible WHERE is_local = 0 AND queue_until >= ? AND queue_until <= ? AND '
            '((queue_until = queue_time AND queue_until < ?) OR '
            '(queue_until > queue_time AND queue_until > ?)) LIMIT 1',
            query.arguments + (lower,upper,upper,lower))
        try:
            # Any visible member can change a representative, unread badge or
            # search match, even if its duplicate group remains in Today.
            return cursor.fetchone() is not None
        finally:
            cursor.close()

    def set_include_filtered(self, include):
        self.sync()
        include = bool(include)
        if self.include_filtered != include:
            if self._counts is not None:
                self._filter_counts[self.include_filtered] = self.counts(), self.cutoff
            alternate = self._filter_counts.copy()
            self.include_filtered = include
            # Rows and search membership still change. Only aggregate badges
            # survive this mode switch; all other invalidations discard them.
            self.invalidate()
            self._filter_counts = alternate
            cached = self._filter_counts.pop(include, None)
            if cached is not None:
                self._counts, cutoff = cached
                # A hidden filtered item can cross Today without changing the
                # active mode's clock generation. Check the cached cutoff too.
                self._today_counts_dirty = cutoff != self.cutoff
                if not self._today_counts_dirty:
                    self._publish_counts()

    def rows(self, *, source_id='', view='', raw=False):
        if not source_id and not view:
            raise ValueError('a source or view is required')
        return QueueRows(self, source_id, view, raw)

    def query_plan(self, source_id='', view='', raw=False):
        self.sync()
        return plan(self.settings, source_id=source_id, view=view, raw=raw,
                    include_filtered=self.include_filtered, cutoff=self.cutoff)

    def brief_cards(self, now, *, check=lambda: None):
        settings = tuple(policy for policy in self.settings if
                         brief.accepts(policy.group, policy.overview, policy.mail, policy.local))
        if not settings:
            return ()
        query = plan(settings, include_filtered=self.include_filtered)
        fields = """ SELECT e.ident, json_extract(i.summary, '$.title'),
            json_extract(i.summary, '$.url'), json_extract(i.summary, '$._kind'), e.topic,
            e.source_id, e.queue_time, COALESCE(e.queue_until, e.queue_time), e.queue_story, i.queue_finance,
            CASE WHEN i.queue_finance != '' THEN json_extract(i.summary, '$._finance_article') END
            FROM eligible e JOIN items i ON i.rowid = e.ident"""
        rows = []
        def collect(base, restriction, arguments, order, limit):
            base = base.replace(f'i.queue_version = {PROJECTION_VERSION}',
                                f'i.queue_version = {PROJECTION_VERSION} AND ' + restriction)
            cursor = self.connection.execute(base + fields + ' ORDER BY ' + order + ' LIMIT ?',
                                             (*query.arguments, *arguments, limit))
            try:
                for identity, title, url, kind, group, source, start, until, story, finance, raw in cursor:
                    check()
                    hint = finance.removeprefix(financial_signals.ARTICLE_VERSION + ':')
                    title, url = str(title or ''), str(url or '')
                    claim = financial_signals.article_claim(raw, financial_signals.article_url(url),
                                                              financial_signals.article_identity({'title': title})) if raw else None
                    observed = claim.get('observed', 0) if claim and claim['label'] == hint else 0
                    rows.append(brief.Headline(identity, title, url, kind or '', group, source,
                                               start or 0, until or 0, story or '', hint, observed))
            finally:
                cursor.close()

        lower = now - brief.CONTEXT - brief.WINDOW
        collect(query.base.replace('FROM items i JOIN configured', 'FROM items i CROSS JOIN configured'),
                'i.queue_time >= ? AND i.queue_time <= ?', (lower, now),
                'e.queue_time DESC, e.source_rank, e.position', brief.CANDIDATE_LIMIT)
        articles = tuple(policy for policy in settings if policy.group == 'ai labs & apis')
        if articles:
            # Optional body classifications can be learned after the original
            # post ages out. Use a separate bounded pull so these entries
            # cannot displace the dated headline candidates above.
            query = plan(articles, include_filtered=self.include_filtered)
            collect(query.base, "i.queue_finance != '' AND i.updated_at >= ? "
                    "AND (i.queue_time IS NULL OR i.queue_time < ?)",
                    (now - brief.WINDOW, lower), 'i.updated_at DESC, e.source_rank, e.position', 128)
        return brief.build(rows, now)

    def brief_items(self, now, *, check=lambda: None):
        cards = brief.shortlist(self.brief_cards(now, check=check))
        if not cards:
            return ()
        ids = tuple(card.lead.identity for card in cards)
        binds = ','.join('?' for _ in ids)
        cursor = self.connection.execute(
            'SELECT rowid,source_id,item_id,summary,read,saved FROM items WHERE rowid IN (' + binds + ')', ids)
        try:
            items = {row[0]: self.decode(*row, '') for row in cursor}
        finally:
            cursor.close()
        return tuple(brief.annotate(items[card.lead.identity], card) for card in cards)

    def newest(self, source_id):
        cursor = self.connection.execute('SELECT MAX(queue_time) FROM items WHERE source_id = ? AND hidden = 0 AND queue_version = ?',
                                         (source_id, PROJECTION_VERSION))
        try:
            return cursor.fetchone()[0] or 0
        finally:
            cursor.close()

    def newest_publication(self, source_id):
        """Preserve supplied precision in legacy cache diagnostics; no body reads."""
        cursor = self.connection.execute(
            f"SELECT json_extract(summary, '$.published') FROM items WHERE source_id = ? "
            f"AND hidden = 0 AND queue_version = {PROJECTION_VERSION} AND queue_time IS NOT NULL "
            "ORDER BY queue_time DESC, position LIMIT 1", (source_id,))
        try:
            row = cursor.fetchone()
            return (row[0] or '') if row else ''
        finally:
            cursor.close()

    def counts(self):
        self.sync()
        if self._counts is not None and not self._today_counts_dirty:
            return self._counts
        if self._counts is None:
            self._counts = self._count_values()
        else:
            physical, combined = self._counts
            self._counts = physical, {**combined, 'today': self._today_count_values()}
        self._today_counts_dirty = False
        self._publish_counts()
        return self._counts

    def _today_count_values(self):
        query = plan(self.settings, view='today', include_filtered=self.include_filtered, cutoff=self.cutoff)
        cursor = self.connection.execute(query.base + ', grouped AS '
            '(SELECT MAX(read = 0) AS unread FROM eligible GROUP BY group_key) '
            'SELECT COUNT(*), COALESCE(SUM(unread), 0) FROM grouped', query.arguments)
        try:
            return cursor.fetchone()
        finally:
            cursor.close()

    def _count_values(self, restriction='', arguments=(), *, include_filtered=None):
        include = self.include_filtered if include_filtered is None else include_filtered
        return count_values(self.connection, self.settings, self.cutoff, restriction, arguments, include_filtered=include)

    def _publish_counts(self):
        physical, combined = self._counts
        for source in self.sources:
            if source.get('type') == 'combined':
                source['_queue_unread'] = str(combined.get(source.get('view'), (0, 0))[1])
            else:
                stats = physical.get(source['id'], (0, 0, 0, 0))
                source['_queue_unread'], source['_filtered_count'] = str(stats[2]), str(stats[3])

    def flag_snapshot(self, item):
        self.counts()
        reference = item.get('_body_ref')
        if not isinstance(reference, BodyReference):
            return None
        if key := story_keys.group_key(item, reference.story_url):
            restriction, arguments = ' AND i.queue_story = ?', (key,)
        else:
            restriction, arguments = ' AND i.source_id = ? AND i.item_id = ?', (reference.source_id, reference.item_id)
        counts = self._count_values(restriction, arguments)
        alternate = None
        mode = not self.include_filtered
        if cached := self._filter_counts.get(mode):
            # Only the complete affected story is counted again. Do not warm
            # an unused mode or retain another archive-wide count dictionary.
            alternate = mode, cached[1], self._count_values(restriction, arguments, include_filtered=mode)
        return FlagSnapshot(self.generation, self.clock_generation, restriction, arguments, counts, alternate)

    def source_snapshot(self, source_id, prepared):
        """Capture complete affected groups before one atomic source import.

        Include old and incoming canonical links: replacing/removing a source
        member can change a duplicate group in any configured source/view.
        Keep only ephemeral link keys and aggregate counts, never full bodies.
        An unprepared caller or entirely cold badge cache keeps the full-
        recount path. A filter switch can leave only the other mode warm.
        """
        self.sync()
        if (not isinstance(prepared, PreparedItems) or
                prepared.source_id != source_id or prepared.projection_version != PROJECTION_VERSION):
            return None
        if self._counts is not None:
            self.counts()  # Bring any pending Today boundary change up to date.
            physical = self._counts[0]
        elif self._filter_counts:
            # Raw source totals do not depend on visibility mode or Today.
            # Do not warm the newly selected mode merely to protect the old one.
            physical = next(iter(self._filter_counts.values()))[0][0]
        else:
            return None
        raw_total = sum(stats[0] for stats in physical.values())
        # Two scoped counts are not worth replacing one full count when the
        # refreshed source itself covers at least half the archive, or a large
        # incoming snapshot does. This is a cost fallback, not a content limit.
        if 2 * max(physical.get(source_id, (0,))[0], len(prepared)) >= raw_total:
            return None
        # Publisher notes can automatically reopen read entries. Keep their
        # existing scoped before/after counts, rather than risking a full
        # archive recount when the post-import signature detects that change.
        signature = (self._source_membership_signature(source_id, prepared)
                     if not any(row.review_digest for row in prepared.rows) else None)
        if signature is not None:
            return SourceMembershipSnapshot(self.generation, self.clock_generation, source_id, signature,
                                            self._source_order_signature(source_id))
        if self._counts is None:
            return None  # A changed scope still needs its normal full recount.
        cursor = self.connection.execute(
            f"SELECT DISTINCT queue_story FROM items WHERE source_id = ? AND hidden = 0 "
            f"AND queue_version = {PROJECTION_VERSION} AND queue_story != ''", (source_id,))
        try:
            stories = {row[0] for row in cursor}
        finally:
            cursor.close()
        stories.update(row.projection[0] for row in prepared.rows if row.projection[0])
        # Resolve affected rowids with the existing source/story indexes before
        # the materialization fence. An OR in the configured-source join can
        # otherwise inspect every archived source even for a small refresh.
        restriction = (" AND i.rowid IN (SELECT rowid FROM items WHERE source_id = ? "
                       f"AND hidden = 0 AND queue_version = {PROJECTION_VERSION} UNION "
                       "SELECT rowid FROM items WHERE hidden = 0 "
                       f"AND queue_version = {PROJECTION_VERSION} AND queue_story IN "
                       "(SELECT value FROM json_each(?)))")
        arguments = source_id, json.dumps(sorted(stories))
        return FlagSnapshot(self.generation, self.clock_generation, restriction, arguments,
                            self._count_values(restriction, arguments))

    def _source_membership_rows(self, source_id):
        """One bounded native result, or None for complete legacy streaming.

        Only ordinary projection types are packed. Encode REALs as decimal
        strings to preserve their exact doubles; keep all other scalar types.
        The byte/type guard surrounds a scalar subquery so oversized metadata
        never constructs the JSON first. No article bodies/summaries are read.
        """
        # Older formatters can change a double when rendered with %.26g.
        # Keep their exact native-row path, not an approximate signature.
        if sqlite3.sqlite_version_info < (3, 53, 0):
            return None
        fields = ('item_id', 'read', 'saved', 'hidden', *_MEMBERSHIP_FIELDS)
        real_fields = {'queue_time', 'queue_until'}
        text_fields = {'item_id', 'queue_story', 'queue_title', 'queue_author', 'queue_categories', 'queue_finance'}
        kinds = {name: 'real' if name in real_fields else 'text' if name in text_fields else 'integer'
                 for name in fields}
        ordinary = ' AND '.join(f"({name} IS NULL OR typeof({name})='{kind}')" for name, kind in kinds.items())
        # Six bytes cover worst-case JSON escaping of each source byte; the
        # per-row allowance covers fields, precision, sequence and delimiters.
        estimate = '6*(' + '+'.join(f'COALESCE(length(CAST({name} AS BLOB)),0)' for name in fields) + ')+160'
        values = ','.join((f"CASE WHEN {name} IS NOT NULL THEN printf('%!.26g',{name}) END" if name in real_fields
                           else name) + f' AS v{index}' for index, name in enumerate(fields))
        sql = ('WITH signature_rows AS NOT MATERIALIZED (SELECT ' + ','.join(fields) +
               ' FROM items WHERE source_id=?) SELECT CASE WHEN COALESCE(SUM(' + estimate + '),0)<=? '
               'AND COALESCE(MIN(' + ordinary + '),1)=1 THEN '
               '(SELECT json_group_array(json_array(sequence,' + ','.join('v'+str(index) for index in range(len(fields))) + ')) '
               'FROM (SELECT ROW_NUMBER() OVER (ORDER BY item_id) AS sequence,' + values +
               ' FROM signature_rows)) END FROM signature_rows')
        cursor = self.connection.execute(sql, (source_id, SOURCE_SIGNATURE_BYTES))
        try:
            payload = cursor.fetchone()[0]
        finally:
            cursor.close()
        if payload is None:
            return None
        rows = json.loads(payload)
        # Aggregate input order is not a contract; preserve SQLite's explicit
        # order even for unusual IDs, without relying on Python comparisons.
        rows.sort(key=lambda row: row[0])
        real_indices = tuple(fields.index(name) + 1 for name in real_fields)
        for row in rows:
            for index in real_indices:
                if row[index] is not None:
                    row[index] = float(row[index])
        return [tuple(row[1:]) for row in rows]

    def _source_membership_signature(self, source_id, prepared=None):
        """Check one source's count fields/flags, never its article JSON.

        Before import, accept only the complete same-ID/same-projection source.
        After import, flags are checked again: edited publisher notes may have
        become unread. Position and summary/body digests do not affect counts.
        Duplicate input identities use the writer's last-occurrence semantics.
        Only the resulting digest survives the call.
        """
        expected = ({row.identity: tuple(row.projection[index] for index in _MEMBERSHIP_INDICES)
                     for row in prepared.rows} if prepared is not None else None)
        digest = hashlib.sha256()
        rows = self._source_membership_rows(source_id)
        cursor = None
        if rows is None:
            cursor = self.connection.execute(
                f'SELECT item_id,read,saved,hidden,{",".join(_MEMBERSHIP_FIELDS)} '
                'FROM items WHERE source_id = ? ORDER BY item_id', (source_id,))
            rows = cursor
        try:
            for row in rows:
                if expected is not None and expected.pop(row[0], None) != row[4:]:
                    return None
                digest.update(json.dumps(row).encode())
                digest.update(b'\n')
        finally:
            if cursor is not None:
                cursor.close()
        return None if expected else digest.hexdigest()

    def _source_order_signature(self, source_id):
        """Relative source order, including the row-ID tie breaker; no bodies."""
        digest = hashlib.sha256()
        cursor = self.connection.execute('SELECT item_id FROM items WHERE source_id=? ORDER BY position,rowid', (source_id,))
        try:
            for row in cursor:
                digest.update(json.dumps(row[0]).encode())
                digest.update(b'\n')
        finally:
            cursor.close()
        return digest.hexdigest()

    def source_changed(self, snapshot):
        self._counts_changed(snapshot, content=True)

    def author_snapshot(self, source_id, author):
        """Capture the complete duplicate closure before one author-rule write.

        Item rows/flags must not change between capture and consumption. The
        preference transaction can change one row; no bodies or story-key list
        is retained. Cold/large scopes use the existing full-recount fallback.
        """
        self.sync()
        author = author.strip().casefold().removeprefix('/u/').removeprefix('u/')
        snapshot = AuthorSnapshot(source_id, author, self.settings, self.connection.total_changes, None)
        if self._counts is None or not author or source_id not in {policy.identity for policy in self.settings}:
            return snapshot
        self.counts()  # Resolve a pending Today boundary before the delta.
        target = (f'source_id = ? AND queue_author = ? AND hidden = 0 AND saved = 0 '
                  f'AND queue_version = {PROJECTION_VERSION}')
        restriction = (' AND i.rowid IN (SELECT rowid FROM items WHERE ' + target +
                       ' UNION SELECT rowid FROM items WHERE hidden = 0 '
                       f'AND queue_version = {PROJECTION_VERSION} '
                       'AND source_id IN (SELECT value FROM json_each(?)) '
                       "AND queue_story != '' AND queue_story IN (SELECT queue_story FROM items WHERE " +
                       target + " AND queue_story != ''))")
        arguments = (source_id, author, json.dumps(list(dict.fromkeys(policy.identity for policy in self.settings))),
                     source_id, author)
        cursor = self.connection.execute('SELECT COUNT(*) FROM items i WHERE hidden = 0 '
                                         f'AND queue_version = {PROJECTION_VERSION}' + restriction, arguments)
        try:
            affected = cursor.fetchone()[0]
        finally:
            cursor.close()
        total = sum(stats[0] for stats in self._counts[0].values())
        if 2 * affected >= total:
            return snapshot
        delta = FlagSnapshot(self.generation, self.clock_generation, restriction, arguments,
                             self._count_values(restriction, arguments))
        return AuthorSnapshot(source_id, author, self.settings, self.connection.total_changes, delta)

    def authors_changed(self, snapshot, settings):
        """Publish new policy after commit, reusing only a proven author delta."""
        settings = tuple(settings)
        safe = (isinstance(snapshot, AuthorSnapshot) and snapshot.settings == self.settings
                and 0 <= self.connection.total_changes - snapshot.revision <= 1
                and len(self.settings) == len(settings))
        if safe:
            def normalize(values):
                return {value.strip().casefold().removeprefix('/u/').removeprefix('u/') for value in values}
            for old, new in zip(self.settings, settings):
                # Rank affects ordering, not badge membership. Pages/searches
                # are invalidated below, including the normal virtual-row offset.
                if ((old.identity, old.mail, old.local, old.titles, old.categories, old.group, old.overview, old.curate) !=
                        (new.identity, new.mail, new.local, new.titles, new.categories, new.group, new.overview, new.curate)
                        or (old.identity != snapshot.source_id and old.authors != new.authors)
                        or (old.identity == snapshot.source_id and
                            (normalize(old.authors) ^ normalize(new.authors)) - {snapshot.author})):
                    safe = False
                    break
        self.settings = settings
        self._counts_changed(snapshot.delta if safe else None, content=True)

    def flags_changed(self, snapshot, *, flag=''):
        if flag not in {'', 'read', 'saved', 'hidden'}:
            raise ValueError('unknown item flag')
        self._counts_changed(snapshot, content=False, flag=flag)

    def _counts_changed(self, snapshot, *, content, flag=''):
        warm_alternate = isinstance(snapshot, SourceMembershipSnapshot) and bool(self._filter_counts)
        if (snapshot is None or snapshot.generation != self.generation or
                snapshot.clock_generation != self.clock_generation or
                self._counts is None and not warm_alternate):
            self.invalidate(content=content)
            return
        current = self._counts
        alternate_counts = self._filter_counts.copy() if isinstance(snapshot, SourceMembershipSnapshot) else None
        flag_alternate = None
        if not content and isinstance(snapshot, FlagSnapshot) and snapshot.alternate is not None:
            mode, cutoff, before = snapshot.alternate
            cached = self._filter_counts.get(mode)
            if cached is not None and cached[1] == cutoff:
                flag_alternate = mode, cached[0], cutoff, before
        previous_order_generation = self.order_generation
        # Reading changes only Unread membership. Keep bounded, already-decoded
        # pages in the other views instead of rerunning full combined ordering.
        pages = self._pages.copy() if flag == 'read' and not content else None
        edges = self._page_edges.copy() if pages else None
        # A failed targeted recount must leave no stale counts/pages. The
        # durable transaction has already completed; a later full recount can
        # recover without reapplying content or flag writes.
        self.invalidate(content=content)
        if isinstance(snapshot, SourceMembershipSnapshot):
            if self._source_membership_signature(snapshot.source_id) == snapshot.signature:
                if self._source_order_signature(snapshot.source_id) == snapshot.order_signature:
                    # The tentative invalidation changed content, not ordering.
                    # Publish a stable order version only after both guards pass.
                    self.order_generation = previous_order_generation
                self._counts = current
                # The same metadata/flag guard covers both visibility modes.
                # Keep each cached cutoff so Today can recheck an expired one.
                self._filter_counts = alternate_counts
                if self._counts is not None:
                    self._publish_counts()
            # Any membership/flag change keeps the normal full-recount path.
            # Invalidation already happened, including when the guard raises.
            return
        after = self._count_values(snapshot.restriction, snapshot.arguments)
        updated = self._count_delta(current, snapshot.counts, after)
        removed_views = {view for view, before in snapshot.counts[1].items()
                         if source_groups.is_unread_view(view) and before == (1, 1)
                         and after[1].get(view, (0, 0)) == (0, 0)} if pages else ()
        alternate_updated = None
        if flag_alternate is not None:
            mode, cached, cutoff, before = flag_alternate
            after = self._count_values(snapshot.restriction, snapshot.arguments, include_filtered=mode)
            alternate_updated = mode, (self._count_delta(cached, before, after), cutoff)
        # Publish only after both scoped recounts succeed. A failure leaves all
        # counts invalidated so a normal full recount can safely recover.
        self._counts = updated
        if alternate_updated is not None:
            mode, cached = alternate_updated
            # Keep the cached cutoff: switching to a stale mode still rechecks
            # Today before exposing badges, including filtered-only boundaries.
            self._filter_counts[mode] = cached
        if pages:
            try:
                self._restore_read_pages(snapshot, pages, edges, removed_views)
            except Exception:
                self.invalidate(content=False)
                raise
        self._publish_counts()

    @staticmethod
    def _count_delta(current, before, after):
        updated = []
        for kind, (cached, previous, now) in enumerate(zip(current, before, after)):
            values = dict(cached)
            for key in previous.keys() | now.keys():
                size = len(previous.get(key, now.get(key)))
                zeros = (0,) * size
                values[key] = tuple(total - old + new for total, old, new in
                                    zip(cached.get(key, zeros), previous.get(key, zeros), now.get(key, zeros)))
                if kind == 0 and values[key][0] == 0:
                    values.pop(key)  # Full recounts omit sources with no visible raw rows.
            updated.append(values)
        return tuple(updated)

    def _restore_read_pages(self, snapshot, pages, edges, removed_views=()):
        """Refresh cached flags; retain only proven complete-story Unread prefixes."""
        retained = {stamp: value for stamp, value in pages.items()
                    if not source_groups.is_unread_view(stamp[0][2]) or
                    (stamp[1] == 0 and not stamp[0][1] and not stamp[0][3] and stamp[0][2] in removed_views)}
        members, touched = {}, set()
        for stamp, (rows, _) in retained.items():
            for row in rows:
                for member in row.get('_group_items', [row]):
                    identity = member['_source_id'], member['_item_id']
                    members.setdefault(identity, []).append((member, stamp))
        if not members:
            return
        cursor = self.connection.execute(
            'SELECT i.source_id,i.item_id,i.read FROM items i WHERE i.hidden=0 '
            f'AND i.queue_version={PROJECTION_VERSION}' + snapshot.restriction,
            snapshot.arguments)
        try:
            for source_id, item_id, read in cursor:
                for member, stamp in members.get((source_id, item_id), ()):
                    member['_read'] = str(read)
                    touched.add(stamp)
        finally:
            cursor.close()
        for stamp, (rows, cost) in retained.items():
            token, start = stamp
            new_stamp = (self.generation, *token[1:]), start
            anchors = edges.get(stamp, ())
            if stamp in touched:
                for row in rows:
                    if grouped := row.get('_group_items'):
                        row['_read'] = '1' if all(member.get('_read') == '1' for member in grouped) else '0'
            if source_groups.is_unread_view(token[2]):
                remaining = tuple(row for row in rows if row.get('_read') != '1')
                if not remaining or len(rows) - len(remaining) > 1:
                    continue
                if len(remaining) != len(rows):
                    rows, anchors = remaining, None
                    # A shorter prefix is valid at index zero, not a complete
                    # page or a cursor for the next page's shifted ordinal.
            if stamp in touched or anchors is None:
                cost = self.page_cost((new_stamp, anchors), rows)
            else:
                cost += retained_size(new_stamp, self.max_bytes) - retained_size(stamp, self.max_bytes)
            if not self.max_pages or cost > self.max_bytes:
                continue
            while self._pages and (len(self._pages) >= self.max_pages or self._bytes + cost > self.max_bytes):
                removed_stamp, (_, removed) = self._pages.popitem(last=False)
                self._page_edges.pop(removed_stamp, None)
                self._bytes -= removed
            self._pages[new_stamp] = rows, cost
            if anchors or anchors is None:
                self._page_edges[new_stamp] = anchors
            self._bytes += cost

    def decode(self, identity, source_id, item_id, payload, read, saved, reason):
        row = {str(key): str(value) for key, value in json.loads(payload).items()}
        digest, canonical = row.pop('_body_digest'), row.pop('_story_url')
        row['_body_ref'] = BodyReference(self.body_store, source_id, item_id, digest, canonical)
        choice = self._media_choices.get((source_id, item_id, digest))
        if choice:
            row['_media_index'] = choice[0]
        row.update(_source_id=source_id, _item_id=item_id, _read=str(read), _saved=str(saved), _hidden='0')
        row.pop('_finance_match', None)
        row.pop('_model_match', None)
        if reason:
            row['_filter_reason'] = reason
        else:
            row.pop('_filter_reason', None)
        self._decoded_rows += 1
        return row

    def remember_media(self, row):
        reference, index = row.get('_body_ref'), row.get('_media_index')
        if not isinstance(reference, BodyReference) or index is None:
            return
        key = reference.source_id, reference.item_id, reference.digest
        cost = retained_size((key, index), 64 * 1024)
        previous = self._media_choices.pop(key, None)
        if previous:
            self._media_bytes -= previous[1]
        if cost > 64 * 1024:
            return
        while self._media_choices and (len(self._media_choices) >= 128 or self._media_bytes + cost > 64 * 1024):
            _, (_, removed) = self._media_choices.popitem(last=False)
            self._media_bytes -= removed
        self._media_choices[key] = index, cost
        self._media_bytes += cost

    def load_keys(self, query, keys, *, identities=None, member_positions=None):
        if not keys:
            return ()
        identities = tuple(identities) if identities is not None else None
        canonical = tuple(dict.fromkeys(key[4:] for _, key in keys if key.startswith('url:')))
        plain_ids = tuple(identity for identity, key in keys if not key.startswith('url:'))
        selectors = []
        if canonical and not query.raw:
            selectors.append(('INDEXED BY items_queue_story',
                              'e.queue_story IN (' + ','.join('?' for _ in canonical) + ')', canonical))
        if plain_ids or query.raw:
            plain_ids = tuple(identity for identity, _ in keys) if query.raw else plain_ids
            # NOT INDEXED still permits integer-primary-key lookups. A mixed
            # story/row-ID OR let the Unread-order index replace both bounded
            # probes with an archive-wide read=0 scan.
            selectors.append(('NOT INDEXED', 'e.ident IN (' + ','.join('?' for _ in plain_ids) + ')', plain_ids))
        matching = ''
        if identities is not None:
            matching = ' AND e.ident IN (' + ','.join('?' for _ in identities) + ')'
        order = ('e.position, e.ident' if query.order == 'position, ident' else
                 'COALESCE(e.queue_time,0) DESC, e.source_rank, e.position, e.ident')
        grouped = {}
        for access, predicate, selected in selectors:
            # Source order, view membership and literal filters stay in the
            # ordinary plan. Only these bounded member-access paths change.
            table = f'FROM items i {access} CROSS JOIN configured'
            base = query.base.replace('FROM items i CROSS JOIN configured', table)
            base = base.replace('FROM items i JOIN configured', table)
            hint_key = '_finance_match' if query.view == 'finance-updates' else '_model_match' if query.view == 'ai-updates' else ''
            headline_match = 'e.finance_match' if query.view == 'finance-updates' else 'e.model_match' if query.view == 'ai-updates' else "''"
            sql = (base + ' SELECT e.ident, e.source_id, e.item_id, i.summary, e.read, e.saved, e.reason, e.group_key, e.position, ' + headline_match + ' '
                   'FROM eligible e JOIN items i ON i.rowid = e.ident WHERE (' + predicate + ')' + matching + ' ORDER BY ' + order)
            arguments = query.arguments + selected + (identities if identities is not None else ())
            cursor = self.connection.execute(sql, arguments)
            try:
                for identity, source_id, item_id, payload, read, saved, reason, key, position, match in cursor:
                    row = self.decode(identity, source_id, item_id, payload, read, saved, reason)
                    if match:
                        row[hint_key] = match
                    grouped.setdefault(key, []).append(row)
                    if member_positions is not None:
                        member_positions[source_id, item_id] = identity, position
            finally:
                cursor.close()
        return tuple(self.deduplicate(grouped[key])[0] if not query.raw else grouped[key][0]
                     for _, key in keys if key in grouped)

    def _page_keys(self, query, sql, arguments, *, reverse=False):
        # Only the bounded key page is packed, never its potentially unbounded
        # duplicate members or summaries. Six bytes per UTF-8 byte covers JSON
        # escaping (including embedded NUL); 160 covers numeric anchors/syntax.
        # Guard the scalar aggregate itself, not merely its finished result.
        payload = None
        # Older SQLite formatters can move REAL anchors by an ULP, causing
        # cursor pages to skip/repeat posts. Keep their native double values.
        if sqlite3.sqlite_version_info >= (3, 53, 0):
            packed = ("WITH key_rows(ident,story,stamp,rank,position) AS MATERIALIZED (" + sql + ") "
                      f"SELECT CASE WHEN COUNT(*) <= {PAGE_SIZE} AND "
                      f"COALESCE(SUM(6*length(CAST(story AS BLOB))+160),0) <= {KEY_PACKET_BYTES} "
                      "THEN (SELECT json_group_array(json_array(ident,story,CASE WHEN typeof(stamp)='real' "
                      "THEN printf('%!.26g',stamp) ELSE stamp END,rank,position)) FROM key_rows) END FROM key_rows")
            cursor = self.connection.execute(packed, arguments)
            try:
                payload = cursor.fetchone()[0]
            finally:
                cursor.close()
        if payload is None:
            # Older formatters/oversized keys keep the complete original path,
            # not a truncated page. Failures propagate after cursor cleanup.
            cursor = self.connection.execute(sql, arguments)
            try:
                return cursor.fetchall()
            finally:
                cursor.close()
        # Default JSON REAL formatting can round close publication times and
        # skip/repeat records at a cursor boundary. Keep ints exact and format
        # only REAL anchors with SQLite's round-trippable 26-digit conversion.
        keys = [(identity, key, float(stamp) if isinstance(stamp, str) else stamp, rank, position)
                for identity, key, stamp, rank, position in json.loads(payload)]
        # Native ORDER/LIMIT chooses the set. Reconstruct its total order here
        # rather than relying on an aggregate's unspecified input order.
        order = ((lambda key: (key[4], key[0])) if query.order == 'position, ident' else
                 (lambda key: (-key[2], key[3], key[4], key[0])))
        keys.sort(key=order, reverse=reverse)
        return keys

    def _sparse_today_keys(self, query):
        """Use date-index row IDs only when the complete candidate set is tiny.

        The guard is global and bounded, including out-of-scope/local/filtered
        records. A dense candidate set keeps the ordinary complete page path.
        Original membership and predecessor checks still choose the result.
        """
        ordered = 'FROM items i INDEXED BY items_today_order CROSS JOIN configured'
        if query.view != 'today' or ordered not in query.page_base:
            return None
        candidates = (f'SELECT rowid FROM items INDEXED BY items_queue_until WHERE hidden=0 '
                      f'AND queue_version={PROJECTION_VERSION} AND queue_time IS NOT NULL AND queue_until>=?')
        if any(policy.imported and policy.overview for policy in self.settings):
            candidates += (f' UNION ALL SELECT rowid FROM items INDEXED BY items_queue_time WHERE hidden=0 '
                           f'AND queue_version={PROJECTION_VERSION} AND queue_time IS NULL')
        cursor = self.connection.execute('SELECT COUNT(*) FROM (' + candidates + ' LIMIT ?)',
                                         (self.cutoff, PAGE_SIZE + 1))
        try:
            count = cursor.fetchone()[0]
        finally:
            cursor.close()
        if count > PAGE_SIZE:
            return None  # Cost fallback, never a limit on records or members.
        sql = query._keys_sql(boundary='e.ident IN (' + candidates + ')', anchors=True, paged=True)
        # Integer-primary-key seeks remain available with NOT INDEXED. Keep
        # the separate full story-index predecessor scope unchanged.
        sql = sql.replace(ordered, 'FROM items i NOT INDEXED CROSS JOIN configured') + ' LIMIT ?'
        return self._page_keys(query, sql, query.page_arguments + (self.cutoff, PAGE_SIZE))

    def page(self, rows, start):
        self.sync()
        stamp = rows.token, start
        if stamp in self._pages:
            if self._page_edges.get(stamp, ()) is not None:
                self._pages.move_to_end(stamp)
                return self._pages[stamp][0]
            # Direct page requests and indexes beyond a shortened prefix still
            # load a complete page. Drop its old charge/invalid cursor first.
            partial, removed = self._pages.pop(stamp)
            self._page_edges.pop(stamp, None)
            self._bytes -= removed
            for row in partial:
                self.remember_media(row)
        if stamp in self._page_loans:
            return self._page_loans[stamp]
        if self.require_cached:
            raise MetadataPending()
        result, edges = self.read_page(rows, start)
        return self.cache_page(rows, start, result, edges)

    def read_page(self, rows, start):
        """Complete page read, shared by synchronous and owned worker stores."""
        query = rows.query_plan
        ordered_keys = (self._sparse_today_keys(query) if start == 0 and rows.view == 'today'
                        and not rows.source_id and not rows.raw and len(rows) <= PAGE_SIZE else None)
        if ordered_keys is None:
            previous = self._page_edges.get((rows.token, start - PAGE_SIZE))
            following = self._page_edges.get((rows.token, start + PAGE_SIZE))
            reverse = previous is None and following is not None
            sql, arguments = query.key_page(PAGE_SIZE, after=previous[-1]) if previous is not None else (
                query.key_page(PAGE_SIZE, before=following[0]) if reverse else query.key_page(PAGE_SIZE, offset=start))
            ordered_keys = self._page_keys(query, sql, arguments, reverse=reverse)
            if reverse:
                ordered_keys.reverse()
        keys = [key[:2] for key in ordered_keys]
        edges = (ordered_keys[0], ordered_keys[-1]) if ordered_keys else ()
        self._page_queries += 1
        result = self.load_keys(query, keys)
        return result, edges

    def cache_page(self, rows, start, result, edges):
        stamp = rows.token, start
        if stamp in self._pages:
            previous,removed=self._pages.pop(stamp)
            self._page_edges.pop(stamp,None)
            self._bytes-=removed
            for row in previous:self.remember_media(row)
        cost = self.page_cost((stamp, edges), result)
        if self.max_pages and cost <= self.max_bytes:
            while self._pages and (len(self._pages) >= self.max_pages or self._bytes + cost > self.max_bytes):
                evicted_stamp, (evicted, removed) = self._pages.popitem(last=False)
                self._page_edges.pop(evicted_stamp, None)
                for row in evicted:
                    self.remember_media(row)
                self._bytes -= removed
            self._pages[stamp] = result, cost
            if edges:
                self._page_edges[stamp] = edges
            self._bytes += cost
        return result

    def page_cost(self, stamp, result):
        cost = retained_size((stamp, result), self.max_bytes)
        # BodyReference fields are not plain containers. Charge those immutable
        # identities too, but never recurse into the shared store/connection.
        for row in result:
            for member in row.get('_group_items', [row]):
                reference = member['_body_ref']
                cost += retained_size((reference.source_id, reference.item_id, reference.digest, reference.story_url))
        return cost

    def cache_stats(self):
        return {'entries': len(self._pages), 'max_entries': self.max_pages, 'estimated_bytes': self._bytes,
                'max_bytes': self.max_bytes, 'decoded_rows': self._decoded_rows, 'page_queries': self._page_queries,
                'anchors': sum(edge is not None for edge in self._page_edges.values())}

    def close(self):
        if self.closed:
            return
        self.closed = True
        self._pages.clear()
        self._page_loans.clear()
        self._page_edges.clear()
        self._bytes = 0
        self._counts = None
        self._filter_counts.clear()
        self._today_counts_dirty = False
        self._media_choices.clear()
        self._media_bytes = 0

    def live_errors(self, image_urls, post_ids):
        """Check only bounded error identities, not every decoded queue item."""
        active = tuple(policy.identity for policy in self.settings)
        if not active:
            return set(), set()
        images, posts = set(), set()
        base = ' FROM items WHERE hidden = 0 AND source_id IN (' + ','.join('?' for _ in active) + ')'
        if image_urls:
            requested = tuple(image_urls)
            # Media URLs are already present in the body-free summary. A
            # candidate check narrows the decoded rows to affected errors.
            predicate = ' OR '.join('instr(summary, ?) > 0' for _ in requested)
            cursor = self.connection.execute('SELECT summary' + base + ' AND (' + predicate + ')', active + requested)
            try:
                for payload, in cursor:
                    row = json.loads(payload)
                    try:
                        values = json.loads(row.get('images', '[]'))
                    except (TypeError, ValueError):
                        values = []
                    if not isinstance(values, list):
                        values = []
                    images.update(url for url in [row.get('image', ''), *values] if url in image_urls)
            finally:
                cursor.close()
        if post_ids:
            requested = tuple(post_ids)
            cursor = self.connection.execute("SELECT DISTINCT json_extract(summary, '$._reddit_id')" + base +
                                             " AND json_extract(summary, '$._reddit_id') IN (" + ','.join('?' for _ in requested) + ')', active + requested)
            try:
                posts = {row[0] for row in cursor}
            finally:
                cursor.close()
        return images, posts


class QueueRows(Sequence):
    def __init__(self, store, source_id, view, raw):
        self.store, self.source_id, self.view, self.raw = store, source_id, view, raw

    @property
    def token(self):
        self.store.sync()
        return (self.store.generation, self.source_id, self.view, self.raw,
                self.store.clock_generation if self.view == 'today' else 0)

    @property
    def search_token(self):
        self.store.sync()
        return (self.store.content_generation, self.source_id, self.view, self.raw,
                self.store.clock_generation if self.view == 'today' else 0)

    @property
    def query_plan(self):
        return self.store.query_plan(self.source_id, self.view, self.raw)

    def __len__(self):
        physical, combined = self.store.counts()
        return physical.get(self.source_id, (0, 0, 0, 0))[0 if self.raw else 1] if self.source_id else combined[self.view][0]

    @property
    def unread_count(self):
        physical, combined = self.store.counts()
        return physical.get(self.source_id, (0, 0, 0, 0))[2] if self.source_id else combined[self.view][1]

    def next_unread(self, index):
        """The position of the first row after index with an unread member, or None."""
        query = self.query_plan
        cursor = self.store.connection.execute(
            query.winners + f'SELECT number FROM (SELECT group_key, ROW_NUMBER() OVER (ORDER BY {query.order}) - 1 AS number '
            'FROM winners) WHERE number > ? AND group_key IN (SELECT group_key FROM eligible WHERE read = 0) '
            'ORDER BY number LIMIT 1', (*query.arguments, index))
        try:
            found = cursor.fetchone()
        finally:
            cursor.close()
        return found[0] if found else None

    def unread_identities(self, identities):
        """The given row IDs whose merged row still has an unread member."""
        query = self.query_plan
        cursor = self.store.connection.execute(
            query.base + ' SELECT ident FROM eligible WHERE ident IN (SELECT value FROM json_each(?)) '
            'AND group_key IN (SELECT group_key FROM eligible WHERE read = 0)',
            (*query.arguments, json.dumps(list(identities))))
        try:
            return {identity for identity, in cursor}
        finally:
            cursor.close()

    def unread_targets(self, identities=None, *, last=None):
        """Every unread row behind this view, duplicates included, as
        (source, item, story) receipts. Compact columns only, no bodies.
        last stops at that position in the list."""
        query = self.query_plan
        if last is not None:
            cursor = self.store.connection.execute(*query.key_page(last + 1))
            try:
                identities = [row[0] for row in cursor]
            finally:
                cursor.close()
        sql, arguments = query.base + ' SELECT source_id, item_id, queue_story FROM eligible WHERE read = 0', query.arguments
        if identities is not None:
            sql += (' AND group_key IN (SELECT group_key FROM eligible WHERE ident IN '
                    '(SELECT value FROM json_each(?)))')
            arguments += (json.dumps(list(identities)),)
        cursor = self.store.connection.execute(sql, arguments)
        try:
            return tuple(cursor)
        finally:
            cursor.close()

    @property
    def order_token(self):
        self.store.sync()
        return (self.store._order_identity, self.source_id, self.view, self.raw,
                self.store.order_generation, self.store.clock_generation if self.view == 'today' else 0)

    def _selection_key(self, previous):
        reference = previous.get('_body_ref')
        canonical = story_keys.group_key(previous, reference.story_url if isinstance(reference, BodyReference) else previous.get('_story_url', ''))
        if canonical and not self.raw:
            return ('url', canonical)
        identity = previous.get('_source_id'), previous.get('_item_id')
        return ('id', *identity) if all(identity) else None

    def selection_ticket(self, index):
        """Capture one current selected key/version, never a row or body store."""
        item = self[index]
        return SelectionTicket(self.order_token, index, self._selection_key(item))

    def cached_item(self, index):
        """Peek at fresh decoded metadata without querying or warming a page."""
        if type(index) is not int or index < 0:
            return None
        stamp = self.token, index // PAGE_SIZE * PAGE_SIZE
        cached = self.store._pages.get(stamp)
        if cached is None and stamp in self.store._page_loans:
            data = self.store._page_loans[stamp]
            return data[index % PAGE_SIZE] if index % PAGE_SIZE < len(data) else None
        if cached is None or index % PAGE_SIZE >= len(cached[0]):
            return None
        return cached[0][index % PAGE_SIZE]

    def __getitem__(self, index):
        count = len(self)
        if isinstance(index, slice):
            return [self[position] for position in range(*index.indices(count))]
        if index < 0:
            index += count
        if not 0 <= index < count:
            raise IndexError('queue index out of range')
        if (cached := self.cached_item(index)) is not None:
            stamp = self.token, index // PAGE_SIZE * PAGE_SIZE
            if stamp in self.store._pages:self.store._pages.move_to_end(stamp)
            return cached
        return self.store.page(self, index // PAGE_SIZE * PAGE_SIZE)[index % PAGE_SIZE]

    def find_index(self, previous, *, hint=None, ticket=None):
        query = self.query_plan
        reference = previous.get('_body_ref')
        canonical = story_keys.group_key(previous, reference.story_url if isinstance(reference, BodyReference) else previous.get('_story_url', ''))
        identity = (previous.get('_source_id'), previous.get('_item_id'))
        if not all(identity) and (self.raw or not canonical):
            return None
        # A captured key/position is reusable only across a proven stable order.
        # Content pages still reload after body updates; the ticket holds none.
        if type(hint) is int and 0 <= hint < len(self):
            key = self._selection_key(previous)
            if (isinstance(ticket, SelectionTicket) and ticket.version == self.order_token
                    and ticket.index == hint and ticket.key == key):
                return hint
            # An uncached wrong hint used to load an unnecessary whole page.
            # Probe only fresh cached metadata; cold misses keep the old SQL.
            if (candidate := self.cached_item(hint)) is not None:
                # An old-version peer is not a valid hint for the same source
                # record after that record has moved to a different revision.
                same_member = (not story_keys.review_digest(previous) or
                               any((member.get('_source_id'), member.get('_item_id')) == identity
                                   for member in candidate.get('_group_items', [candidate])))
                if self._selection_key(candidate) == key and same_member:
                    return hint
        if self.store.require_cached:
            raise MetadataPending()
        predicate, parameters = 'source_id = ? AND item_id = ?', identity
        if canonical and not self.raw:
            predicate, parameters = 'queue_story = ?', (canonical,)
            if story_keys.review_digest(previous) and all(identity):
                # Resolve the current version of this exact publisher record,
                # then its representative. Never jump to an unchanged old peer.
                predicate = 'queue_story = COALESCE((SELECT queue_story FROM items WHERE source_id=? AND item_id=?), ?)'
                parameters = (*identity, canonical)
        cursor = self.store.connection.execute(query.ordinal_sql(predicate), query.arguments + parameters)
        try:
            found = cursor.fetchone()
        finally:
            cursor.close()
        return found[0] if found else None
