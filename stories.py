"""Group posts about the same story and rank them. Local rules only: no
network, no AI service, and nothing stored."""
from collections import Counter
from dataclasses import dataclass
import math
import re

WINDOW = 36 * 3600  # Posts further apart than this are separate developments.
SIMILAR = 0.30      # Measured on 12 days of posts; see test_stories.py.
MIN_SHARED = 3
TEXT_CHARS = 320    # The opening sentence helps; whole articles only add noise.
POINTS = re.compile(r'\bPoints: ([0-9]{1,6})\b')

_WORD = re.compile(r"[a-z][a-z0-9'’.\-]*[a-z0-9]|[$]?[0-9][0-9.,]*[a-z%]*")
_URL = re.compile(r'https?://\S+')
_CREDIT = re.compile(r'\s*\([^()]{2,80}\)\s*$')  # "… (Reuters)" names the outlet, not the story.
_FOOTER = re.compile(r'(?:Article URL|Article|Comments URL|Discussion|Points|# Comments):.*')
_STOP = frozenset('''
a about after again against all also amid an and any are as at back be been before being between both but by can
could did do does during each for from get gets had has have he her here his how i if in into is it its just last
like made make makes may might more most much my new no not now of off on one only or our out over own per re said
same say says see she should so some source sources still such than that the their them then there these they
this those through to today too two under up us use used uses using very via was way we week were what when where
which while who why will with within without would year years yet you your first including among around company
companies people report reports reported according told filing exclusive show shows billion million article post
'''.split())


@dataclass(frozen=True)
class Post:
    key: object
    outlets: tuple[str, ...]  # Every source that carried it, the shown one first.
    title: str
    time: float
    text: str = ''
    signal: str = ''    # A recognised development, such as "model release".
    weight: float = 0.0  # How strong that signal is.


@dataclass(frozen=True)
class Story:
    lead: Post
    others: tuple[Post, ...]
    score: float
    reason: str


def points(text):
    match = POINTS.search(text)
    return int(match[1]) if match else 0


def _stem(word):
    word = word.strip("'’.-,").replace('’', "'").removesuffix("'s").rstrip("'")
    for ending in ('ies', 'ing', 'ed', 'es', 's'):
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[:-len(ending)] + ('y' if ending == 'ies' else '')
    return word


def words(value):
    found = {_stem(word) for word in _WORD.findall(value.casefold()) if word not in _STOP}
    return frozenset(word for word in found if len(word) > 1 and word not in _STOP)


def _openings(posts):
    """Each post's first sentences, without lines that a feed repeats under
    different headlines ("Official API changelog; …")."""
    lines = [[line.strip() for line in _FOOTER.sub('', _URL.sub(' ', post.text)).splitlines() if line.strip()]
             for post in posts]
    headlines = {}
    for post, found in zip(posts, lines):
        for line in found:
            headlines.setdefault(line, set()).add(post.title)
    return [' '.join(line for line in found if len(headlines[line]) == 1)[:TEXT_CHARS] for found in lines]


def group(posts):
    """Lists of posts about one story. A post joins the story it matches best,
    compared with that story's first post, so stories cannot chain together."""
    ordered = sorted(posts, key=lambda post: post.time)
    titles = [words(_CREDIT.sub('', post.title)) for post in ordered]
    terms = [title | words(text) for title, text in zip(titles, _openings(ordered))]
    seen = Counter(word for found in terms for word in found)
    total = max(len(ordered), 20)
    weight = {word: math.log(total / count) for word, count in seen.items()}
    norm = [math.sqrt(sum(weight[word] ** 2 for word in found)) for found in terms]
    groups = []
    for index, post in enumerate(ordered):
        best, place = SIMILAR, None
        for members in groups:
            first = members[0]
            if post.time - ordered[first].time > WINDOW or not norm[index] or not norm[first]:
                continue
            shared = terms[index] & terms[first]
            if len(shared) < min(MIN_SHARED, len(terms[index]), len(terms[first])) or not titles[index] & titles[first]:
                continue
            score = sum(weight[word] ** 2 for word in shared) / (norm[index] * norm[first])
            if score > best:
                best, place = score, members
        if place is None:
            groups.append([index])
        else:
            place.append(index)
    return [[ordered[index] for index in members] for members in groups]


def _own(post, rarity):
    count = points(post.text)
    votes = min(2.5, math.log2(count / 150)) if count > 150 else 0.0
    return post.weight + votes + rarity[post.outlets[0]]


def rank(posts, now):
    """Every story, strongest first: covered by several sources, a recognised
    development, well upvoted, or from a source that seldom posts."""
    volume = Counter(post.outlets[0] for post in posts)
    rarity = {source: min(1.0, 3 / count) for source, count in volume.items()}
    ranked = []
    for members in group(posts):
        lead = max(members, key=lambda post: (_own(post, rarity), post.time))
        others = tuple(post for post in sorted(members, key=lambda post: -post.time) if post is not lead)
        outlets = {source for post in members for source in post.outlets}
        votes = max(points(post.text) for post in members)
        age = max(0.0, now - max(post.time for post in members)) / 3600
        score = _own(lead, rarity) + 2.5 * min(3, len(outlets) - 1) - age / 12
        reasons = [f'{len(outlets)} sources'] if len(outlets) > 1 else []
        signal = max(members, key=lambda post: post.weight)
        if signal.signal:
            reasons.append(signal.signal)
        if votes:
            reasons.append(f'{votes:,} points')
        ranked.append(Story(lead, others, score, ' · '.join(reasons)))
    ranked.sort(key=lambda story: (-story.score, -story.lead.time))
    return ranked


def top(ranked, count):
    """The strongest stories, without letting one source fill the list."""
    left, chosen, used = list(ranked), [], Counter()
    while left and len(chosen) < count:
        best = max(left, key=lambda story: story.score - used[story.lead.outlets[0]])
        left.remove(best)
        chosen.append(best)
        used[best.lead.outlets[0]] += 1
    return chosen
