"""Project public developments from cached evidence independently of read flags."""
from dataclasses import dataclass, replace
import re
from urllib.parse import urlsplit

import financial_signals
import model_signals
import story_urls


VIEW = 'brief'
WINDOW = 86_400
CONTEXT = 3 * WINDOW
EARNINGS_MATCH_WINDOW = 36 * 3600
CANDIDATE_LIMIT = 768
WATCH_LIMIT = 8
TRY_LIMIT = 2

ISSUERS = re.compile(
    r'\b(openai|anthropic|google|alphabet|deepmind|nvidia|amd|intel|microsoft|meta|'
    r'amazon|aws|mistral|xai|deepseek|cohere|minimax|alibaba|moonshot|z\.ai)\b', re.I)
ISSUER_ALIASES = {'google': 'alphabet', 'deepmind': 'alphabet', 'aws': 'amazon'}
OFFICIAL_DOMAINS = {
    'openai': ('openai.com', 'chatgpt.com'), 'anthropic': ('anthropic.com', 'claude.com'),
    'alphabet': ('google.com', 'deepmind.google', 'blog.google', 'abc.xyz'),
    'nvidia': ('nvidia.com',), 'amd': ('amd.com',), 'intel': ('intel.com', 'intc.com'),
    'microsoft': ('microsoft.com', 'microsoft.ai'), 'meta': ('meta.com', 'atmeta.com', 'fb.com'),
    'amazon': ('amazon.com', 'aboutamazon.com'), 'mistral': ('mistral.ai',), 'xai': ('x.ai',),
    'deepseek': ('deepseek.com',), 'cohere': ('cohere.com',), 'minimax': ('minimax.io',),
    'alibaba': ('alibabacloud.com', 'alibabagroup.com', 'qwen.ai'),
    'moonshot': ('kimi.com', 'moonshot.cn'), 'z.ai': ('z.ai',),
}

_VERSION = r'[0-9]+(?:[.][0-9]+){0,2}'
_VARIANT = (r'(?:sol|astra|terra|luna|ultrafast|pro|flash(?:[- ]lite)?|instant|thinking|mini|nano|turbo|'
            r'hydrogen|helium|neon|argon|carbon|preview)')
DASHES = str.maketrans(dict.fromkeys('‐‑‒–—−', '-'))
MODELS = re.compile(
    rf'\b(?:gpt(?:[- ](?:image|realtime|audio|oss))?[- ]{_VERSION}(?:[- ]{_VARIANT})?'
    rf'|claude(?:[- ](?:opus|sonnet|haiku|fable|mythos))?[- ]{_VERSION}'
    rf'|(?:gemini|genie)[- ]{_VERSION}(?:[- ]{_VARIANT})?'
    rf'|(?:grok|deepseek|qwen|kimi|mimo|glm|llama|minimax|nemotron)[- ]?[a-z]?[- ]?{_VERSION}(?:[- ]{_VARIANT})?'
    rf'|(?:ministral|devstral|magistral|mistral[- ](?:large|medium|small)|command[- ](?:r|a))[- ]{_VERSION})\b', re.I)
RELEASE = re.compile(r'\b(introduc\w+|launch\w*|releas\w+|unveil\w*|debut\w*|available|'
                     r'availability|roll(?:s|ing)? out|announc\w+|adds?|ships?)\b', re.I)
LIMITED = re.compile(r'\b(preview|early access|trusted access|invite.only|limited availability)\b', re.I)
FUTURE = re.compile(r'\b(will (?:launch|ship|report|announce|release)|plans? to|set to|scheduled|'
                    r'conference call|to announce|to report|in talks|is considering|may (?:launch|buy))\b', re.I)
REPORTED = re.compile(r'\b(reportedly|sources?|report says|report suggests|rumor)\b', re.I)
SIDE_TOPIC = re.compile(r'\b(benchmarks?|beats?|vulnerabilit\w+|retir\w+|deprecat\w+|pricing|'
                        r'how (?:to|i|we)|system card|model card|guide|review|used .+? to)\b', re.I)
WORKFLOW = re.compile(r'\b(how (?:i|we|to)|workflow|technique|recipe|tip\b|walkthrough|'
                      r'building with|using .* (?:for|to)|hands.on|introducing .* (?:skill|plugin)|'
                      r'(?:skills?|plugins?|voice mode|worktrees?|agentic engineering|mcp|release channel|'
                      r'projects? \(beta\)|add .* to your meetings))', re.I)
TOOL = re.compile(r'\b(claude|codex|agent\w*|llm\w*|chatgpt|cursor|copilot|mcp)\b', re.I)
EARNINGS_REPORT = re.compile(r'\breports?\b.*\b(?:q[1-4]|quarter)\b.*\b(?:revenue|profit|eps)\b', re.I)
INVESTOR_RESULTS = re.compile(r'\b(?:reports?|announces?)\b.{1,65}\bresults\b', re.I)
EARNINGS_REMARKS = re.compile(r'^\s*(?:on|during|after|in)\b.*\bearnings call\b', re.I)
IPO = re.compile(r'\b(?:ipo|initial public offering)\b', re.I)
IPO_CLOSE = re.compile(r'\b(?:closing of|closes? (?:its |the |an )?(?:ipo|initial public offering)|closed (?:its |the )?ipo)\b', re.I)
IPO_PRICE = re.compile(r'\bprices?\s+(?:its\s+(?:upsized\s+)?|the\s+)?(?:ipo|initial public offering)\b', re.I)
IPO_DEBUT = re.compile(r'\b(?:nasdaq|nyse|market) debut\b', re.I)
RELEASE_SUBJECT = re.compile(r',?\s+(?:saying|calling it|claiming|compared (?:to|with)|as measured|'
                             r'(?:and|it) (?:says|claims|argues)|which (?:rivals|outperforms))\b|[.;]\s+', re.I)
CLAUDE_VARIANT = re.compile(r'(?<!claude )\b(fable|mythos|sonnet|opus|haiku)[- ](?=\d)', re.I)
JOINT_VARIANT = re.compile(rf'\s+and\s+({_VARIANT})\b', re.I)
API_AVAILABILITY = re.compile(r'\b(?:now available|released)\b[^.;]{0,90}'
                              r'\b(?:in|on|via|through)\b[^,.;]{0,35}\bapi\b', re.I)
WEIGHTS_RELEASE = re.compile(r'\b(?:releas\w+|publishes?|open.sources?)\s+(?:the\s+|its\s+)?weights\b', re.I)
EARNINGS_QUARTER = re.compile(r'\b(q[1-4]|(?:first|second|third|fourth)[-\s]+(?:quarter|qtr))\b', re.I)
EARNINGS_YEAR = re.compile(r'\s*[,·-]?\s*(?:(fiscal(?: year)?|fy)\s*)?(20\d{2}|\d{2})\b', re.I)
NAMED_AFTER_MODEL = re.compile(r'(?i:\bmodel(?:,\s+|\s+(?:named|called)\s+))([A-Z][A-Za-z0-9-]{2,30})\b')
NAMED_AFTER_VERB = re.compile(r'(?i:\b(?:releases?|introduces?|unveils?|launches?)\s+)([A-Z][A-Za-z0-9-]{2,30})\b(?=,|:)')
OPENAI_ARTICLE = re.compile(r'https://openai\.com/index/[A-Za-z0-9-]+/?\Z')
ACQUIRE = re.compile(r'\b(?:(?:closes?|completes?)(?: its| the)? acquisition of|to acquire|acquires?)\s+', re.I)
ACQUIRED_NAME = re.compile(r'[“"]?([A-Z][A-Za-z0-9.-]*(?:\s+[A-Z][A-Za-z0-9.-]*){0,4})\b')
ACQUIRED_DESCRIPTION = re.compile(r'[^,.;]{1,65}\b(?:startup|company|maker|provider)\s+')
PRACTICAL_MODEL_BUILD = re.compile(r'\bbuilding\b.{1,80}\bwith\b.{0,55}\b'
                                   r'(?:ai|language|foundation|autonomous|class)\b.{0,35}\b(?:models?|agents?)\b', re.I)
_QUARTERS = {'first': '1', 'second': '2', 'third': '3', 'fourth': '4'}


def accepts(group, overview, mail, local):
    return overview and not mail and not local and group != 'reddit'


@dataclass(frozen=True)
class Headline:
    identity: object
    title: str
    url: str
    kind: str
    group: str
    source: str
    start: float
    until: float
    story_key: str = ''
    finance_hint: str = ''
    observed: float = 0


@dataclass(frozen=True)
class Signal:
    lane: str
    reason: str
    priority: int
    official: bool
    key: tuple = ()


@dataclass(frozen=True)
class Card:
    lead: Headline
    signal: Signal
    related: tuple[Headline, ...]
    developed_at: float

    @property
    def reason(self):
        primary = ' · publisher link' if self.signal.official else ''
        return f'{self.signal.lane} · {self.signal.reason}{primary}'


def publisher(url):
    try:
        host = urlsplit(url).hostname or ''
    except ValueError:
        return ''
    return next((issuer for issuer, domains in OFFICIAL_DOMAINS.items()
                 if any(host == domain or host.endswith('.' + domain) for domain in domains)), '')


def earnings_key(title, issuer):
    period = EARNINGS_QUARTER.search(title)
    if not period:
        return ()
    quarter = period[1].casefold().replace('-', ' ').split()[0]
    year = EARNINGS_YEAR.match(title, period.end())
    label = ''
    if year and (year[1] or len(year[2]) == 4):
        label = ('fy' if year[1] else 'year') + year[2][-2:]
    return ('earnings', issuer, _QUARTERS.get(quarter, quarter[-1]), label)


def model_key(title, issuer):
    subject = RELEASE_SUBJECT.split(title, maxsplit=1)[0]
    if issuer == 'anthropic':
        subject = CLAUDE_VARIANT.sub(r'Claude \1 ', subject)
    names = set()
    for match in MODELS.finditer(subject):
        version = re.sub(r'[- ]+', ' ', match[0].casefold()).removesuffix(' preview')
        names.add(version)
        extra = JOINT_VARIANT.match(subject, match.end())
        base, _, variant = version.rpartition(' ')
        if extra and re.fullmatch(_VARIANT, variant):
            names.add(base + ' ' + extra[1].casefold())
    if not names:
        return ()
    stage = 'preview' if LIMITED.search(subject) else 'release'
    scope = 'api' if API_AVAILABILITY.search(subject) else 'weights' if WEIGHTS_RELEASE.search(subject) else ''
    return ('model', stage, scope, *sorted(names))


def named_model_key(title, issuer, company, release):
    """A publisher releasing a named model can omit a version number."""
    subject = RELEASE_SUBJECT.split(title, maxsplit=1)[0]
    if not (issuer and company and release and company.start() < release.start()
            and re.search(r'\bmodel\b', subject, re.I)):
        return ()
    name = NAMED_AFTER_MODEL.search(subject) or NAMED_AFTER_VERB.search(subject)
    if not name:
        return ()
    stage = 'preview' if LIMITED.search(subject) else 'release'
    scope = 'api' if API_AVAILABILITY.search(subject) else ''
    return ('model', stage, scope, issuer + ' ' + name[1].casefold())


def acquisition_key(title, issuer, company):
    verb = ACQUIRE.search(title)
    if not (company and verb and company.start() < verb.start()):
        return ()
    target = title[verb.end():]
    description = ACQUIRED_DESCRIPTION.match(target)
    name = ACQUIRED_NAME.match(target[description.end():] if description else target)
    if not name or name[1].casefold() == issuer:
        return ()
    phase = ('completed' if re.match(r'close|complete', verb[0], re.I)
             else 'reported' if REPORTED.search(title) else 'announced')
    return ('acquisition', issuer, phase, name[1].casefold())


def classify(row):
    title = row.title.translate(DASHES)
    if not title or not row.url or FUTURE.search(title):
        return None
    official = publisher(row.url)
    match = ISSUERS.search(title)
    issuer = match[0].casefold() if match else official
    issuer = ISSUER_ALIASES.get(issuer, issuer)
    if issuer and (IPO.search(title) or IPO_DEBUT.search(title)) and not REPORTED.search(title):
        phase = next((label for rule, label in ((IPO_CLOSE, 'closing'), (IPO_PRICE, 'pricing'), (IPO_DEBUT, 'debut'))
                      if rule.search(title)), '')
        if phase:
            return Signal('Watch', 'IPO ' + phase, 4, bool(official), ('ipo', issuer, phase))

    if issuer and (deal := acquisition_key(title.partition(';')[0], issuer, match)):
        return Signal('Watch', 'acquisition ' + deal[2], 3, bool(official), deal)
    finance = financial_signals.headline_match(title) or row.finance_hint
    if issuer and (EARNINGS_REPORT.search(title) or
                   official == issuer and row.group == 'business & finance' and
                   INVESTOR_RESULTS.search(title) and EARNINGS_QUARTER.search(title)):
        finance = 'earnings'
    if finance == 'earnings' and EARNINGS_REMARKS.search(title):
        finance = ''
    if issuer and finance in financial_signals.LABELS:
        key = earnings_key(title, issuer) if finance == 'earnings' and not REPORTED.search(title) else ()
        reason = finance + ' report' if REPORTED.search(title) else finance
        return Signal('Watch', reason, 4 if finance == 'earnings' else 3, bool(official), key)

    release = RELEASE.search(title)
    if not SIDE_TOPIC.search(title) and (release or row.kind == 'release-note'):
        key = model_key(title, issuer) or named_model_key(title, issuer, match, release)
        if key:
            return Signal('Watch', 'model ' + key[1], 4, bool(official), key)
        if official and row.kind == 'release-note' and re.search(r'\bapplication apis\b', title, re.I):
            return Signal('Watch', 'developer API release', 3, True)
        if issuer and model_signals.headline_match(title):
            return Signal('Watch', 'model announcement', 2, bool(official))

    tool_context = TOOL.search(title) or (official in {'anthropic', 'openai'} and row.kind == 'release-note')
    product_update = official == 'anthropic' and row.url.startswith('https://claude.com/resources/articles/')
    if ((row.group == 'workflows & ideas' or product_update) and
            (WORKFLOW.search(title) and tool_context or PRACTICAL_MODEL_BUILD.search(title))):
        return Signal('Try', 'practical workflow', 1, bool(official))
    return None


def _exact(row):
    # Release-note URLs can point to one changelog for hundreds of updates.
    # Keep their versioned story keys, even when a section has a stable URL.
    if row.kind == 'release-note':
        return row.story_key or row.identity
    canonical = story_urls.canonical(row.url)
    # OpenAI publishes this article route in its feeds without the slash and
    # in its newsroom with it. Preserve query/fragment distinctions elsewhere.
    if OPENAI_ARTICLE.fullmatch(canonical):
        return canonical.rstrip('/')
    return canonical or row.story_key or row.identity


def build(headlines, now):
    """Group safe keys, with the strongest current evidence first in each lane.

    Return all matching cards, before the display budget. The replay uses that
    distinction to attribute a miss to selection or to the display limit.
    """
    exact = {}
    for row in headlines:
        if row.start > now:
            continue
        signal = classify(row)
        learned = (signal is not None and row.finance_hint == signal.reason and 0 < row.observed <= now and
                   (not row.start or row.until <= row.observed - WINDOW) and
                   not financial_signals.headline_match(row.title))
        if learned:
            clock, until = row.observed, row.observed
            signal = replace(signal, reason='newly classified ' + row.finance_hint)
        else:
            clock, until = row.start, row.until
        if clock and (until > now - CONTEXT or clock == until == now - CONTEXT):
            exact.setdefault(_exact(row), []).append((row, signal, clock, until))

    def lead_rank(entry):
        row, signal = entry[:2]
        return signal.official, signal.priority, row.group != 'daily brief', row.kind != 'release-note', row.start

    leads = []
    for key, rows in exact.items():
        classified = [entry for entry in rows if entry[1] is not None]
        if not classified:
            continue
        lead, signal, _, _ = max(classified, key=lead_rank)
        # A corroborating headline that fails classification can still be kept
        # as evidence, but cannot restart the brief's publication window.
        leads.append((key, lead, signal, rows))

    periods = {}
    for _, lead, signal, _ in leads:
        if signal.key and signal.key[0] == 'earnings' and signal.key[-1]:
            periods.setdefault(signal.key[:3], []).append((signal.key[-1], lead.start))
    groups = {}
    for exact_key, lead, signal, rows in leads:
        key = signal.key or ('exact', exact_key)
        if key[0] == 'earnings' and not key[-1]:
            years = {year for year, stamp in periods.get(key[:3], ()) if abs(lead.start - stamp) <= EARNINGS_MATCH_WINDOW}
            if len(years) == 1:
                key = (*key[:3], years.pop())
            elif years:
                key = ('exact', exact_key)  # Ambiguous period; keep the report separate.
        groups.setdefault(key, []).append((lead, signal, rows))

    result = []
    for candidates in groups.values():
        evidence = [(clock, until) for _, _, rows in candidates for _, signal, clock, until in rows if signal is not None]
        developed_at = min(clock for clock, _ in evidence)
        until = max(until for clock, until in evidence if clock == developed_at)
        if not (until > now - WINDOW or developed_at == until == now - WINDOW):
            continue
        lead, signal, _ = max(candidates, key=lambda entry: lead_rank(entry[:2]))
        papers = {}
        for _, _, rows in candidates:
            for row, _, _, _ in rows:
                if _exact(row) != _exact(lead):
                    papers.setdefault(_exact(row), row)
        result.append(Card(lead, signal, tuple(papers.values()), developed_at))
    return tuple(sorted(result, key=lambda card: (card.signal.lane != 'Watch', -card.signal.priority,
                      not card.signal.official, -card.developed_at, card.lead.title.casefold())))


def shortlist(cards):
    watch = tuple(card for card in cards if card.signal.lane == 'Watch')
    try_next = tuple(card for card in cards if card.signal.lane == 'Try')
    return watch[:WATCH_LIMIT] + try_next[:TRY_LIMIT]


def annotate(item, card):
    related = len(card.related)
    item['_brief_reason'] = (card.reason + (f' · {related} related article' + ('s' if related != 1 else '')
                                           if related else ''))
    if card.signal.reason.startswith('newly classified '):
        item['_brief_age'] = 'new'
    return item
