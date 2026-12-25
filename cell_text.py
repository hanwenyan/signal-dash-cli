"""Fit text to terminal cells. CJK and emoji take two cells, len() counts one.

ASCII text takes the plain str/textwrap path, so its layout is unchanged. The
stdlib has no display-width function; this covers what feeds contain, not every
script or terminal. Emoji sequences are reduced to their first symbol because
curses and terminals disagree about the width of a joined sequence.
"""
import re
import textwrap
import unicodedata

# A quick superset test. Characters inside it are measured individually.
_RANGES = ('\u1100-\u115f\u231a-\u232a\u23e9-\u23f3\u25fd\u25fe\u2614-\u2b55\u2e80-\ua4cf\ua960-\ua97f'
           '\uac00-\ud7a3\uf900-\ufaff\ufe10-\ufe6f\uff00-\uffe6\U00016fe0-\U0001b2ff\U0001f000-\U0003fffd')
_WIDE = re.compile(f'[{_RANGES}]')
_CONTROL = re.compile('[\x00-\x1f\x7f-\x9f]')
_SEQUENCE = re.compile('\ufe0f?\u200d[\u2190-\u2bff\U0001f000-\U0001faff]|[\ufe0e\ufe0f\U0001f3fb-\U0001f3ff]')
# Break opportunities: whitespace, a run of narrow text, or one wide character.
# Punctuation stays beside the character it opens or closes.
_OPEN, _CLOSE = '「『（《〈【〔〖“‘', '、。，．：；！？）］｝〉》」』】〕〗’”…ー'
_UNITS = re.compile(rf'\s+|[^\s{_RANGES}]+[{_CLOSE}]*|[{_OPEN}]*[{_RANGES}][{_CLOSE}]*')


def cells(text):
    if text.isascii():
        return len(text)
    return sum(0 if unicodedata.combining(char) or unicodedata.category(char) in {'Mn', 'Me', 'Cf'}
               else 2 if unicodedata.east_asian_width(char) in {'W', 'F'} else 1 for char in text)


def clean(text):
    """One printable line: a NUL makes curses raise, a newline breaks the row."""
    if text.isascii() and text.isprintable():
        return text
    return _SEQUENCE.sub('', _CONTROL.sub(' ', text))


def clip(text, width):
    """The longest prefix that fits in width cells, without control characters."""
    text = clean(text)
    if text.isascii() or not _WIDE.search(text) and len(text) <= width:
        return text[:max(0, width)]
    used = 0
    for index, char in enumerate(text):
        used += cells(char)
        if used > width:
            return text[:index]
    return text


def pad(text, width):
    """Exactly width cells, clipped or filled with spaces."""
    text = clip(text, width)
    return text + ' ' * (width - cells(text))


def wrap(text, width, *, check=None):
    """textwrap.wrap, but measured in cells when the text needs it."""
    text = clean(text)
    if not _WIDE.search(text):
        return textwrap.wrap(text, width)
    lines, line, used = [], '', 0
    for index, match in enumerate(_UNITS.finditer(text)):
        if check is not None and index % 256 == 0:
            check()
        unit = match[0]
        size = cells(unit)
        if unit.isspace():
            if line and used + size <= width:
                line, used = line + unit, used + size
            elif line:
                lines.append(line.rstrip())
                line, used = '', 0
            continue
        if size > width:  # Like textwrap, a long word first fills this line.
            start = 0
            while start < len(unit):
                if check is not None:
                    check()
                # At most one character per free cell keeps this linear.
                part = clip(unit[start:start + width - used], width - used)
                if not part and not line:
                    part = unit[start]  # Two cells cannot fit a one-cell pane.
                line, used, start = line + part, used + cells(part), start + len(part)
                if start < len(unit):
                    lines.append(line.rstrip())
                    line, used = '', 0
            continue
        if used + size > width:
            lines.append(line.rstrip())
            line, used = '', 0
        line, used = line + unit, used + size
    if line.strip():
        lines.append(line.rstrip())
    return lines


def is_wide(text):
    return _WIDE.search(text) is not None
