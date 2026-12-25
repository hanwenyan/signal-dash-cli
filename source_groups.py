"""Topic membership and sidebar rows, separate from source fetching/item state.

Only display grouping is inherited from a current or known previous identity.
Topics combine entire sources; they do not classify individual articles.
"""
from dataclasses import dataclass
import unicodedata

import brief
from source_audit import IDENTITY_FIELDS

TOPIC_PREFIX = 'topic:'
DEFAULT_TOPICS = ('Daily brief', 'AI labs & APIs', 'Workflows & ideas', 'Business & finance', 'Reddit', 'Other feeds', 'Paused feeds')
UPDATE_VIEWS = {
    'ai-updates': ('AI updates', 'ai labs & apis'),
    'finance-updates': ('Finance updates', 'business & finance'),
}

# Exact catalog migrations preserve grouping only. Private endpoints still
# fetch unchanged and source audits still report their identity overrides.
_GROUP_MIGRATIONS = {
    'simon-workflows': (
        {'type':'rss','url':'https://simonwillison.net/tags/ai-assisted-programming.atom'},
        {'type':'rss','url':'https://simonwillison.net/tags/agentic-engineering.atom'},
    ),
}


def _matches_group_identity(source, reference):
    if all(source.get(field, '') == reference.get(field, '') for field in IDENTITY_FIELDS):
        return True
    if not (migration := _GROUP_MIGRATIONS.get(source['id'])):
        return False
    before, after = migration
    return (all(source.get(field, '') == value for field, value in before.items())
            and all(reference.get(field, '') == value for field, value in after.items())
            and all(source.get(field, '') == reference.get(field, '')
                    for field in IDENTITY_FIELDS if field not in before))


def validate_group(value):
    if not isinstance(value, str) or len(value) > 64 or any(unicodedata.category(char) in {'Cc', 'Cf', 'Cs'} for char in value):
        raise ValueError('source group must be a string of up to 64 characters without control characters')
    return ' '.join(value.split())


def group_key(source):
    if paused(source):
        return 'paused feeds'
    return source.get('group', '').casefold()


def paused(source):
    return source.get('paused', False) in (True, 'True')


def overview_enabled(source):
    """Only Today/Unread opt out; source, Saved and topic membership stay intact."""
    return not paused(source) and source.get('include_in_overview', 'True') not in ('False', False)


def topic_key(view):
    if view in UPDATE_VIEWS:
        return UPDATE_VIEWS[view][1]
    return view[len(TOPIC_PREFIX):] if view.startswith(TOPIC_PREFIX) else ''


def is_unread_view(view):
    return view == 'unread' or view in UPDATE_VIEWS


def view_groups(view):
    if view in {'ai-updates','finance-updates'}:
        return ('business & finance', 'ai labs & apis')
    return (key,) if (key := topic_key(view)) else ()


def update_views(sources):
    groups = {group_key(source) for source in sources if source.get('type') != 'combined'}
    return tuple((view, label) for view, (label, _) in UPDATE_VIEWS.items() if groups.intersection(view_groups(view)))


def scope_label(source):
    view = source.get('view', '')
    if view in UPDATE_VIEWS:
        return 'ALL UNREAD'
    if topic_key(view):
        return 'CACHED ONLY' if topic_key(view) == 'paused feeds' else 'ALL DATES'
    return {'today': '24H', brief.VIEW: '24H PILOT', 'unread': 'INCLUDED SOURCES', 'saved': 'ALL SAVED',
            'mail': 'ALL MAIL', 'media': 'ALL MEDIA'}.get(view, '')


def assign_groups(sources, catalog=()):
    """Resolve metadata in memory, never merge source blocks or write configs.

    An explicit empty group is standalone. Only exact known catalog migrations
    keep a legacy identity's topic; other overrides remain under Other feeds.
    """
    reference = {row['id']: row for row in catalog}
    for source in sources:
        if source.get('type') == 'combined':
            continue
        if 'group' not in source:
            default = reference.get(source['id'])
            if default and _matches_group_identity(source, default):
                source['group'] = default.get('group', '')
            else:
                source['group'] = ('Business & finance' if source['type'] == 'sec' else ''
                                   if source['type'] in {'gmail', 'local'} else 'Other feeds')
        source['group'] = validate_group(source['group'])


def topics(sources):
    """(opaque view key, display label, member IDs) in predictable topic order."""
    grouped = {}
    for source in sources:
        if source.get('type') != 'combined' and (key := group_key(source)):
            label, members = grouped.setdefault(key, ('Paused feeds' if paused(source) else source['group'], []))
            members.append(source['id'])
    preferred = {label.casefold(): index for index, label in enumerate(DEFAULT_TOPICS)}
    ordered = sorted(grouped, key=lambda key: preferred.get(key, len(preferred)))
    return [(TOPIC_PREFIX + key, grouped[key][0], tuple(grouped[key][1])) for key in ordered]


def refresh_members(source, sources):
    physical = [row for row in sources if row.get('type') != 'combined']
    if source.get('type') != 'combined':
        return [source]
    if groups := view_groups(source.get('view', '')):
        return [row for row in physical if group_key(row) in groups]
    if source.get('view') == 'mail':
        return [row for row in physical if row['type'] == 'gmail']
    if source.get('view') == brief.VIEW:
        return [row for row in physical if brief.accepts(group_key(row), overview_enabled(row),
                                                       row['type'] == 'gmail', row['type'] == 'local')]
    return physical


@dataclass(frozen=True)
class SidebarRow:
    label: str
    index: int | None = None
    depth: int = 0


def viewport_start(selected, count, height, top=None):
    start = selected - height + 1 if top is None else top
    return max(0, min(start, max(0, count - height)))


class Sidebar:
    """Visible rows point to canonical sources; headers never take focus.

    Expansion is per-session cosmetic state. Hidden children still refresh.
    """
    def __init__(self, sources):
        self.sources = sources
        self.expanded = set()
        self.indices = {source['id']: index for index, source in enumerate(sources)}
        self.views = {source['view']: index for index, source in enumerate(sources) if source.get('type') == 'combined'}
        self.children = {}
        for view, _, members in topics(sources):
            self.children[self.views[view]] = tuple(self.indices[identity] for identity in members)
        if 'mail' in self.views:
            members = tuple(index for index, source in enumerate(sources)
                            if source.get('type') == 'gmail' and not group_key(source))
            if members:
                self.children[self.views['mail']] = members
        self.parents = {child: parent for parent, children in self.children.items() for child in children}

    def reveal(self, selected):
        if selected in self.parents:
            self.expanded.add(self.parents[selected])

    def toggle(self, index, selected):
        if index not in self.children:
            return selected
        if index in self.expanded:
            self.expanded.remove(index)
            return index if self.parents.get(selected) == index else selected
        self.expanded.add(index)
        return selected

    def rows(self):
        rows = []

        def section(label, indices):
            if not indices:
                return
            if rows:
                rows.append(SidebarRow(''))
            rows.append(SidebarRow(label))
            for index in indices:
                rows.append(SidebarRow(self.sources[index]['title'], index))
                if index in self.expanded:
                    rows.extend(SidebarRow(self.sources[child]['title'], child, 1)
                                for child in self.children.get(index, ()))

        section('READING', [self.views[key] for key in ('today', brief.VIEW, 'unread', 'saved', *UPDATE_VIEWS) if key in self.views])
        collections = [self.views[view] for view, _, _ in topics(self.sources)]
        collections += [index for index, source in enumerate(self.sources)
                        if source.get('type') != 'combined' and source['type'] not in {'gmail', 'local'}
                        and index not in self.parents]
        section('COLLECTIONS', collections)
        mail = [self.views['mail']] if 'mail' in self.views and any(source.get('type') == 'gmail' for source in self.sources) else []
        personal = mail + [index for index, source in enumerate(self.sources)
                           if source.get('type') in {'gmail', 'local'} and index not in self.parents]
        section('PERSONAL', personal)
        section('TOOLS', [self.views[key] for key in ('media', 'health') if key in self.views])
        return rows

    def viewport(self, selected, height, top=None):
        rows = self.rows()
        position = next(index for index, row in enumerate(rows) if row.index == selected) if top is None else 0
        return rows, viewport_start(position, len(rows), height, top)

    def window(self, selected, height, top=None):
        rows, start = self.viewport(selected, height, top)
        return rows[start:start + height]

    def move(self, selected, delta):
        indices = [row.index for row in self.rows() if row.index is not None]
        position = indices.index(selected)
        return indices[max(0, min(len(indices) - 1, position + delta))]

    def edge(self, last=False):
        indices = [row.index for row in self.rows() if row.index is not None]
        return indices[-1 if last else 0]
