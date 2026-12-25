"""Inline source-scoped author controls using the terminal's default theme."""
import curses
from dataclasses import dataclass
import json
import textwrap
import author_mutes
import queue_store
from source_groups import viewport_start


@dataclass(frozen=True)
class Choice:
    action: str
    author: str
    count: int


class AuthorPanel:
    def __init__(self, source, current, bookmark, original_item=None):
        self.source_id, self.source_key = author_mutes.scope(source)
        self.current, self.bookmark = current, bookmark
        self.original_item = original_item or {}
        self.selected = 0
        self._top = None
        self._visible = 1
        self.choices = []
        self.targets = {}
        self.error = ''
        self._revision = None
        self._example_revision = None
        self.examples = ()
        self.title = source['title']

    def refresh(self, connection, source, *, revision=None):
        if author_mutes.scope(source) != (self.source_id, self.source_key):
            raise ValueError('The source changed; reopen author controls.')
        signature = (connection.total_changes if revision is None else revision,
                     source.get('_configured_exclude_authors', source.get('exclude_authors', '[]')))
        if signature == self._revision:
            self._refresh_examples(connection)
            return
        previous = self.choices[self.selected] if self.choices else None
        personal = author_mutes.read(connection, source)
        configured = {author_mutes.normalize(value) for value in json.loads(signature[1] or '[]')}
        # Only the current author and at most 100 personal mutes can appear.
        # Probe those index keys instead of materializing every cached author.
        targets = tuple(dict.fromkeys((self.current, *personal))) if self.current or self.current in configured else personal
        counts = {}
        if targets:
            placeholders = ','.join('?' for _ in targets)
            cursor = connection.execute('SELECT queue_author,COUNT(*) FROM items WHERE source_id=? '
                                        f'AND saved=0 AND hidden=0 AND queue_version={queue_store.PROJECTION_VERSION} '
                                        f'AND queue_author IN ({placeholders}) GROUP BY queue_author', (source['id'], *targets))
            try:
                counts = dict(cursor.fetchall())
            finally:
                cursor.close()
        choices = []
        if self.current and self.current not in personal and self.current not in configured:
            choices.append(Choice('mute', self.current, counts.get(self.current, 0)))
        choices.extend(Choice('unmute', author, counts.get(author, 0)) for author in personal)
        if self.current in configured:
            choices.append(Choice('configured', self.current, counts.get(self.current, 0)))
        self.choices = choices
        self.selected = next((index for index, choice in enumerate(choices) if previous and choice.author == previous.author),
                             min(self.selected, max(0, len(choices)-1)))
        self._revision, self.error = signature, ''
        self._refresh_examples(connection)

    def _refresh_examples(self, connection):
        author = self.choices[self.selected].author if self.choices else ''
        signature = self._revision, author
        if signature == self._example_revision:
            return
        examples = []
        if author and self.choices[self.selected].count:
            # Read at most three compact metadata titles, never article JSON or
            # bodies. Keep original case; damaged summaries fall back to the
            # existing normalized title rather than breaking author controls.
            cursor = connection.execute('''SELECT substr(CASE WHEN json_valid(summary) THEN
                CASE WHEN json_type(summary, '$.title') = 'text' THEN json_extract(summary, '$.title')
                     ELSE queue_title END ELSE queue_title END, 1, 240)
                FROM items WHERE source_id=? AND queue_author=? AND saved=0 AND hidden=0
                AND queue_version=? ORDER BY position,item_id LIMIT 3''',
                (self.source_id, author, queue_store.PROJECTION_VERSION))
            try:
                for (title,) in cursor:
                    plain = ''.join(char for char in str(title or '')
                                    if char.isspace() or ord(char) >= 32 and not 127 <= ord(char) <= 159)
                    examples.append(' '.join(plain.split()) or 'Untitled')
            finally:
                cursor.close()
        self.examples = tuple(examples)
        self._example_revision = signature

    def _example_lines(self, width, height):
        lines = [('', curses.A_NORMAL)]
        lines += [(line, curses.A_BOLD) for line in textwrap.wrap('Cached examples', width)]
        if not self.examples:
            lines += [(line, curses.A_DIM) for line in textwrap.wrap('No matching cached posts.', width)]
            return lines if len(lines) <= height else []
        count, shown = self.choices[self.selected].count, 0
        for title in self.examples:
            wrapped = textwrap.wrap('- '+title, width, subsequent_indent='  ', max_lines=2, placeholder='…')
            reserve = len(textwrap.wrap(f'{shown+1} of {count} shown.', width)) if shown+1 < count else 0
            if len(lines)+len(wrapped)+reserve > height:
                break
            lines += [(line, curses.A_NORMAL) for line in wrapped]
            shown += 1
        if not shown:
            return []
        if shown < count:
            lines += [(line, curses.A_DIM) for line in textwrap.wrap(f'{shown} of {count} shown.', width)]
        return lines

    def move(self, delta):
        self.selected = min(max(0, self.selected + delta), max(0, len(self.choices)-1))
        self._top = None

    def scroll(self, delta):
        start = viewport_start(self.selected, len(self.choices), self._visible, self._top)
        self._top = viewport_start(self.selected, len(self.choices), self._visible, start + delta)

    def click(self, row):
        if row in self.targets:
            self.selected = self.targets[row]
            return True
        return False

    def render(self, width, height):
        lines = [(line, curses.A_BOLD) for line in textwrap.wrap(self.title[:80], width)[:2]]
        lines += [(line, curses.A_DIM) for line in textwrap.wrap('Only this source. Saved posts stay visible.', width)]
        if self.choices:
            lines += [(line, curses.A_NORMAL) for line in textwrap.wrap('Selected: u/' + self.choices[self.selected].author, width)]
        lines.append(('', curses.A_NORMAL))
        self.targets = {}
        if self.error:
            lines += [(line, curses.A_BOLD) for line in textwrap.wrap(self.error, width)]
        elif not self.choices:
            lines += [(line, curses.A_NORMAL) for line in textwrap.wrap('No personal author mutes. Select a Reddit post, then press a to choose its author.', width)]
        else:
            foot = [('', curses.A_NORMAL)]
            foot += [(line, curses.A_DIM) for line in textwrap.wrap('Counts: cached, unsaved, unhidden posts.', width)]
            if self.choices[self.selected].action == 'configured':
                foot += [(line,curses.A_DIM) for line in textwrap.wrap('Configured author rules are edited in TOML.',width)]
            # Keep action selection visible; examples yield first in a short
            # pane. Existing arrows/mouse select authors, not example titles.
            example_height = min(10, max(0, height-len(lines)-len(foot)-min(3,len(self.choices))))
            examples = self._example_lines(width, example_height)
            available = max(1, height-len(lines)-len(foot)-len(examples))
            self._visible = available
            start = viewport_start(self.selected, len(self.choices), available, self._top)
            for index, choice in enumerate(self.choices[start:start+available], start):
                action = {'mute':'Mute', 'unmute':'Unmute', 'configured':'In config'}[choice.action]
                suffix = f' · {choice.count}'
                label = f'{action} u/{choice.author}'
                label = label[:max(1,width-len(suffix))] + suffix
                self.targets[len(lines)+2] = index
                style = curses.A_REVERSE if index == self.selected else curses.A_NORMAL
                if choice.action == 'configured':
                    style |= curses.A_DIM
                lines.append((label, style))
            lines += foot + examples
        return lines[:height]
