# Signal Dash reference

Detailed behaviour, per-source notes and measurements. Start with the
[README](../README.md) for setup and controls.

A local-first, three-pane feed reader for Ghostty. It combines RSS/Atom feeds,
optional read-only Gmail, Reddit comments, images, and local media while using
your terminal's existing theme.

## Quick start

Requirements: Ghostty and Python 3.11 or newer, with Expat 2.6.0 or newer for
RSS/Atom parsing. There are no required Python
packages.

```bash
git clone https://github.com/hanwenyan/signal-dash-cli.git
cd signal-dash-cli
./dashboard.py
```

The shared configuration includes Techmeme, filtered Hacker News, Reddit,
OpenAI News, Google DeepMind, Microsoft AI, NVIDIA News, Mistral News, Anthropic news and
claude.dev's developer blog, Meta AI's research index, Claude, OpenAI, Gemini, Grok, Mistral and DeepSeek API release notes,
Z.ai's model release notes, FT's AI feed,
Kimi research, Cohere announcements, MiniMax news,
AMD, Intel, Meta, Alphabet, Amazon and Oracle investor announcements, Microsoft's press releases, DeepSeek and Qwen model-repository
metadata, Simon Willison's agent-workflow posts, Ethan Mollick's newsletter,
Claude Code releases, and free X feeds for Boris Cherny, Thariq Shihipar,
Pete Steinberger and Mollick. The first launch
needs no accounts or credentials. Content and read/save/hide state are cached
locally in `dashboard.sqlite3`.

Reddit ended its RSS feeds on November 13, 2026, so the shared Reddit source is
paused. See [Reddit access](#reddit-access) below.

## Add your own sources

Create a private local configuration before editing sources:

```bash
cp dashboard.toml dashboard.local.toml
```

`dashboard.local.toml` is ignored by Git and automatically takes precedence.
Add as many source blocks as you want, then restart the dashboard.
Code and configuration are loaded at launch, not by `r`. While the UI is open,
a lightweight file-metadata check runs about every 30 seconds. If loaded project
Python files, the active source config or the shared grouping catalogue change
or become unavailable, a persistent **Restart required · q then relaunch** notice
appears in the existing status row. It never reloads sources, starts another
process or discards your current selection. Exit with `q`, then run your launch
command again to apply the changes. Older already-running builds cannot display
this new notice until their first restart. Editing unused credential/media/data
files does not trigger it; this is a conservative file-change check, not a
semantic diff, and touching a watched file can also prompt a restart.
Source blocks in an existing local configuration are not merged with the shared
configuration: copy any new public-source blocks you want into your local file.

The only inheritance is display grouping for a source whose ID and request
identity match the public catalog, unless you specify `group` yourself.

### Topic collections

The source pane separates **Reading** (Today, Brief, Unread, Saved, and applicable update queues), **Collections**,
**Personal** (only when configured), and **Tools** (Media, Source health).
The default collections are:

- **Daily brief:** Techmeme and filtered Hacker News.
- **AI labs & APIs:** official announcements, research, repositories and API updates.
- **Workflows & ideas:** Simon, Mollick's newsletter, claude.dev, Claude Code
  updates, and product/workflow notes.
- **Business & finance:** AI business reporting and company/investor announcements.
- **Reddit:** subreddit browsing, separate from the main reading queues. Shown only
  when a Reddit source is not paused.
- **Paused feeds:** cached history from paused sources, including the four raw X feeds.

Reddit stays browse-only: open its collection or source to browse, or use Saved.
Its posts are excluded from Today and Unread, including those views' badges.
These collections combine entire sources; they are not
AI classifications of each article. Business & finance can contain nonfinancial
company news; AI labs & APIs does not guarantee every model launch is covered.

Select a collection to see its combined feed, newest supplied date first.
The heading shows **ALL DATES** for collections and **24H** for Today.
Today includes articles published in the past 24 hours, including overlapping
calendar days when a publisher supplies only a date. Undated articles remain in
their sources and in Unread or Saved. Explicit `--json` imports can preview
undated test entries. Daily brief is a source collection.
Links duplicated within that collection count once, including the unread badge;
undated posts follow dated posts. Individual source feeds keep publisher order.
When one RSS/Atom snapshot gives distinct publisher IDs to updates that reuse
the same history-page URL, those updates stay separate instead of counting as
one article. Normal article duplicates still group. This does not change stored
item IDs or reset existing read/save/hide state.
Read/save/hide actions affect the eligible duplicate members in the selected
view, not matching posts outside its collection. No second database is created.

Open **Brief** just below Today to try the 24-hour shortlist. **Watch** surfaces
named model releases and financial developments, and **Try** surfaces practical
workflow headlines. Exact links and a few high-confidence event keys can share
one row. Recaps within the grouping window keep the original development's
date. Distinct milestones such as a preview, API availability or acquisition
closing can surface separately. An official article that first receives a
financial classification can appear in Brief for a day with its read status
intact. The reader explains why the card appeared and `o` opens its lead.
`/` filters titles. Today opens at launch. On a quiet day, Brief shows the
age of the oldest successful feed check. `i` shows individual source health.

Refreshes publish their results together. A fresh restart waits until each
source's configured interval expires. `r` requests an immediate check. Larger
public results stage in anonymous temporary files. After two minutes, the
dashboard publishes what arrived and identifies sources with a missed deadline
in Source health. Their previously cached posts remain readable.

Run `python3 benchmarks/baseline.py --samples 3` to repeat the local Python
baseline. It reports the Python and SQLite versions, checksums, refresh and
playback regression results, and timings for reading and wheel navigation.
It uses generated posts and an owned terminal session with zero feed requests.

The shared Hacker News feed lists front-page posts with at least 300 points. Change
`points` in its `url` to raise or lower that; posts already saved stay.

Hacker News keeps HNRSS primary. If a canonical `https://hnrss.org/frontpage`
feed times out or returns HTTP 500/502/503/504, the same background refresh may
make one recovery request to HNRSS's public Algolia backend. It preserves the
front-page tag, inclusive points/comments thresholds, seven-day cutoff and
requested item count (ten by default here), following [HNRSS's query rules](https://github.com/hnrss/hnrss/blob/master/params.go).
Only `points`, `comments`, `count` and `link` options qualify; custom query
options, authentication, rate-limit, TLS and parse failures are not retried.
No account, key, payment, article or media requests are needed. Healthy RSS or
matching HTTP 304 still takes one request. The whole refresh allows at most two
requests, each bounded to 20 seconds; navigation remains available while it
runs. If both fail, cached posts remain. HTTP validators never cross origins;
source IDs and read/save/hide state are unchanged. This improves resilience,
not guaranteed availability or complete HN coverage.

**AI updates** includes unread **AI labs & APIs** items plus model-announcement
headline matches from **Business & finance**. Cross-feed entries show
**Headline match: model update** in the reader. A match requires the whole word
`model` or `models` and an announcement verb such as `releases`, `introduces`,
`launches` or `expands`. Common business, pricing, financial and hardware-model
phrases are excluded. These fixed English rules are review hints, not verified
releases: hypothetical or negated announcements can match, and headlines without
those words can be missed. No publisher or model names are hard-coded.

**Finance updates**
includes unread **Business & finance** items plus funding, earnings, acquisition
and investment headline matches from **AI labs & APIs**. Cross-feed matches show
**Headline match: funding/earnings/acquisition/investment** beside the original source in
the reader. These are fixed English-headline rules, not AI analysis or verified
financial events: false positives and missed headlines are possible. Technical
phrases such as “data acquisition” are excluded. Most sources remain headline-only;
the bounded official-article exception below can supply an additional hint.
Funding amounts can use leading or trailing dollar/euro/pound/yen symbols,
including `raises €3B` and `raises 1.7B€`. Amount-only matches must directly follow
`raises`, `raised` or `secures`; a technical number elsewhere beside a price is not enough.
Credit-facility headlines also count as funding; generic API credits do not.
Investment matches require `invests`/`invested` directly followed by a cash amount
(with the same leading/trailing currency symbols), or explicit `ownership stake`
or `equity stake` wording. Generic investment/financial-services wording or token
counts is not enough to establish an investment match. Earlier funding, earnings and
acquisition rules keep priority. The headline rules hard-code no publisher names or URLs.
This is still a headline hint, not currency conversion or verified fundraising.
Sources outside those two groups, including standalone Gmail and Reddit, are
not searched for matches.

For **Mistral News** (`https://mistral.ai/rss.xml`) and the official **Cohere Blog**
index, sources in **AI labs & APIs** also check announcement text when the title
has no financial match. This is enabled by default for these two source identities;
add `financial_articles = false` to either source to disable it. It is not an
arbitrary-link crawler: only exact HTTPS `/news/<slug>` or `/blog/<slug>` routes
on the corresponding publisher are allowed. Redirects, query strings, login,
scripts, images, video, PDFs and other publishers are not followed.

Each source refresh allows **two new article requests**, **512 KiB decoded HTML
per page**, **two seconds per request**, and **four seconds total** for this
optional work. Checks use the existing cancellable source worker, never the UI
thread. Only the first article's first 4,000 text characters are inspected;
navigation, scripts, footers and recognized related-story regions are excluded.
The existing financial rules plus explicit business-combination/merger phrases
produce review hints, not verified events. In Finance updates these entries say
**Article match: acquisition** (or another category), not **Headline match**.
Original feed titles, bodies, source membership and read/save/hide state stay intact.

The existing dashboard database stores compact URL/title-bound results, including
no-match results, and a small scheduling cursor. Successful checks become eligible for rechecking after
**seven days**. Failed checks retry no sooner
than **six hours**. One request slot prefers the first uncached page in publisher
order; the remaining budget rotates through the complete supplied snapshot.
The cursor uses stable article-address digests, independently of publisher card
order. It survives result eviction, removed cards and restart, so forgotten earlier
results cannot permanently block later posts. Completed rotating-scan attempts, successful
or failed, advance that cursor; skipped requests and cancellation do not claim progress.
This changes check scheduling, not visible feed order, story ranking or read/save/hide state.
The cache is bounded to **64 entries and 64 KiB per supported
source**; HTML and extracted article text are discarded. Manual `r` and restarting
the dashboard reuse this cache; neither bypasses the article cap. Eligible sources
read their current metadata unconditionally so later refreshes can advance to the
next unchecked entries, but an unchanged complete digest still skips item writes.
Checks progress through the supplied snapshot, not the publisher's full archive;
older unchecked posts may take several refreshes, and expiring results may be rechecked.
Failed, oversized or unreadable pages leave the feed usable without a new article hint.
A previously known positive hint for the exact same title and URL remains when
a recheck fails or the request/time budget is exhausted; expiry is a retry schedule,
not evidence that the event disappeared. A successful no-match recheck clears it.
These retained historical hints do not claim a fresh article read or verified event.
Changed titles/URLs, invalid cache entries and obsolete parser versions do not
inherit them. Known hints also persist with each cached item, independently of
the 64-entry request-scheduling cache. Eviction or loss of that scheduling cache
does not erase an existing hint during an unavailable check. The writer probes
only incoming source/item IDs and bounded prior metadata; original article JSON
is never loaded into Python. The existing item table holds the observation, with
no new table or separate database. Successful negative checks carry an explicit
URL/title-bound marker so they still clear the prior hint. Opting out clears
this retention behavior on the next complete refresh. Read/save/hide state and
article bodies remain unchanged; this does not establish coverage of unchecked
articles or events missing from the configured feeds.
Check eviction, negative results, binding isolation and the asynchronous writer
with `python3 -W error::ResourceWarning -m unittest -q test_durable_finance`.
Source health (`i`) shows feed fetch status separately from optional financial
article checks. Unavailable and due counts describe only stored check results,
not every post or the durable hints retained on items. Missing/corrupt results
remain unknown; future check times flag an unknown retry schedule. Disabled
checks are labeled off, and manual refresh retains the same read/retry limits.
The rotation cursor is one opaque digest in the same source-state cache, not a
full seen-URL history or a publication timestamp. Legacy caches without it remain
readable. Verify scheduling fairness and restart persistence with
`python3 -W error::ResourceWarning -m unittest -q test_article_fairness`.
Other official sources remain headline-only. There are no paid API/LLM calls,
new services or polling schedules; existing six-hour settings stay unchanged.
Both shortcuts appear when either group has sources. They keep older and undated unread items, apply
the existing filters and duplicate rules, and remove an item when it is marked
read (including auto-read). Use the matching all-date collection to revisit read
items. `r` refreshes only those two groups for either shortcut. Matching does not
move sources or change their topic collections. It uses cached headline metadata,
not article bodies at queue-read time. The two supported official sources can
add the bounded requests/cache described above; other sources add no article
requests. There is no paid API or separate classification database.

These queues separate updates from the general feed; they do not score
importance or identify “major” releases. They create no new fetch schedule or
background collector. Today, Unread, source order, and your private configuration
are unchanged. An empty queue means no unread cached items, not complete coverage
of every release or financial announcement.

Model-headline SQL checks reuse one temporary normalized value per inspected row
instead of repeatedly padding/checking singular and plural strings. The original
Python/native word rules, labels, queue membership and stored state are unchanged.
Three mixed-order pairs of owned 15,000-record fixtures measured first AI pages
at 28.0 ms instead of 65.3 ms and cold counts at 90.5 ms instead of 117.2 ms.
Warm badges still issue no SQL. These are finite query measurements, not native
Ghostty input-to-paint, media FPS, process memory or consistently faster actions.

Use **Space** on a collection to expand/collapse its sources, **Enter** to enter
its combined feed, or click its `>`/`v` marker to expand it. Up/down changes the
selection and skips section labels. The mouse wheel scrolls the pane under the
pointer and keeps its current selection. Left/right still
change panes; Tab/Shift-Tab still move forward/backward. `r` on a collection
refreshes only its member sources. Collapsed sources keep polling normally.
Expansion lasts for the current session. `i` opens Source health and returns to
the same collection or individual source.

Add `group` to any source block and restart:

```toml
[[sources]]
id = "example"
title = "Example feed"
type = "rss"
url = "https://example.com/feed.xml"
group = "Workflows & ideas"
```

You can use your own topic names (up to 64 characters). Case and repeated spaces
do not create separate groups. `group = ""` keeps a feed standalone; missing
group metadata on unmatched/custom feeds defaults to **Other feeds**, not a
guess based on the publisher's domain. SEC defaults to Business & finance;
unassigned Gmail/local sources appear in Personal. A newsletter Gmail source can
explicitly join a topic; Mail still shows all configured Gmail sources. Public
catalog grouping never adds sources, changes endpoints, moves cached items, or
writes your local configuration.

Check for shared sources missing from your chosen config:

```bash
./dashboard.py --check-sources
# Or check a separate config:
./dashboard.py --check-sources --config /path/to/config.toml
```

This read-only JSON report lists optional missing shared sources and flags
request-identity differences for shared IDs, such as a different endpoint or
provider. It never auto-adds sources or overwrites local settings. Intentional
omissions are valid, so a successful comparison exits with status 0 even if
some defaults are missing. Publication age and fetching health require separate
checks; source presence alone does not prove topic coverage.

The report shows only shared source labels and changed field names, never local
endpoint values, custom source names, Gmail queries, paths, or the SEC contact.
It reads source configuration but does not access the network, dashboard cache,
credentials, or accounts. Cosmetic titles and polling/filter preferences are
not treated as request-identity changes.

### RSS or Atom

```toml
[[sources]]
id = "example"
title = "Example feed"
type = "rss"
url = "https://example.com/feed.xml"
refresh_minutes = 15
```

The parser retains optional publisher claims separately from active queue fields:
`_publisher_updated` holds Atom `updated` or the unqualified RSS `modDate`
extension, and `_publisher_categories` holds additional `categories/category`
labels as a JSON list. These are metadata for later consolidation, not verified
event types or importance scores. Existing publication-date fallbacks, sorting,
category filters, item identities and read/save/hide state are unchanged.
Changes to these added fields alone do not reopen a read post; the existing
Atom `updated` publication-date fallback is unchanged.
Standard RSS/Atom categories still use the existing `categories` field.

Optional dates are limited to 128 characters; additional labels to 32 unique
values, 256 characters each and 4 KiB of UTF-8 JSON. Lists exceeding 64 category
nodes are omitted, and scanning cooperates with worker cancellation. Missing, structured or
oversized optional values stay unknown rather than returning a shortened claim
or rejecting the article. Parsing makes no additional requests. Parser version
11 revalidates existing feeds on their next normal refresh; no sources, polling
schedule, article fetching or database schema are added. Check this contract with
`python3 -W error::ResourceWarning -m unittest -q test_publisher_metadata`.

The existing HTTPS HNRSS frontpage also retains `_hn_discussion`, a small JSON
record with its HN item ID, discussion URL, optional submitter and optional
integer points/comment counts. The submitter is an HN account, not an original
article byline. Counts describe that feed snapshot, not quality, importance or
engagement velocity. They do not change sorting, filtering, grouping or flags.
RSS counts are accepted only from the generator's recognized final footer with
matching entry-local `comments`/`guid` links. Only the last 512 body characters
are examined; the original body is unchanged. Missing, ambiguous, changed-layout
or oversized claims remain unknown rather than zero. The existing typed HN
recovery uses the same metadata shape without new requests. Reddit scores and
flair are not inferred from headlines or text. Verify this contract with
`python3 -W error::ResourceWarning -m unittest -q test_hn_metadata`.
`python3 -W error::ResourceWarning -m unittest -q test_hn_refresh` also covers
counter changes versus real headline/excerpt edits through the serial writer,
restart persistence, source-window churn, frozen input and failed commits. These
are owned cache regressions, not a new change-label UI or a relevance score.

Remote sources refresh in the background at startup, including sources with
cached content, and periodically while the dashboard stays open. The default
interval is 15 minutes; `refresh_minutes` accepts 1–1440. OpenAI and DeepMind
use five minutes in the shared configuration, while less frequent expert feeds
use 30–60 minutes. `r` requests an immediate refresh of the selected source or
view. Failures retry after one minute, doubling to a maximum of one hour.
Manual refresh takes priority, then the oldest overdue source. When deadlines
tie (especially at startup), sources with shorter configured polling intervals
get worker slots first; equal intervals retain configuration order. This uses
your existing cadence, not source-name or content classification, and adds no
requests, workers or background collection. Full worker pools skip admission
sorting without dropping due sources or queued manual intent.

For less frequent checks, set `refresh_minutes = 360` in each remote
`[[sources]]` block in your private config: RSS, indexes, model repositories,
SEC and Gmail then use six-hour periodic intervals. Local media stays manual.
Newly added sources need that setting too; it is not a global override.
Restart after changing the config. Startup checks and failure-retry backoff
remain separate from the periodic interval. `r` bypasses the interval for the
selected source or collection without waiting six hours. It runs in the
background, keeping cached posts available; completion depends on the selected
sources, available worker slots, provider response and local cache writes.

The interactive dashboard queues a refresh's results and applies them together,
after all its sources finish or report an error. Startup and periodic refreshes
use the same batching. Fetching remains concurrent and bounded; navigation,
scrolling, filtering and read/save/hide controls stay available against the
cached content. Individual source completions do not repaint the reader or
replace the status message. The final cache commit publishes one queue snapshot
and one completion summary, preserving the selected post where possible.

Failed sources keep their last-good posts; `i` shows per-source errors. A slow
source delays the batch until its existing request timeout completes. Prepared
results have a conservative 64 MiB retained-payload budget (not a process-RAM
limit). A source that would exceed it keeps its cache and gets an explicit
retry message; workers and user-write queues retain their separate bounds.
Quitting before the batch is submitted discards those uncommitted results.
The headless `--refresh-once` command is unchanged.

While the reader is open, at most two source jobs for the same configured HTTP
hostname share its three source slots. A batch of feeds on one stalled server
therefore cannot occupy every slot. Requests blocked by that host budget remain
due or queued; other eligible hosts can proceed. Manual refresh still takes
priority among eligible jobs, and its force flag/current cache state are copied
only when a slot becomes available. Completed but unconsumed results still count
against both budgets until the UI polls them.

This is hostname-based admission, not source-name ranking or a new worker pool.
Same-server batches may finish a little later. Different aliases or redirected
hosts are not identified as one service, and several unrelated slow servers can
still occupy all slots. Gmail and local work retain their existing paths. The
separate `--refresh-once` command retains its existing global budget; no service,
polling interval, private configuration or extra request is added.

```sh
python3 -W error::ResourceWarning -m unittest -q test_refresh_budget test_refresh_hosts
python3 -W error::ResourceWarning -m unittest -q test_refresh_batches
python3 benchmarks/refresh_admission.py
python3 benchmarks/refresh_hosts.py
```

### Bounded background HTTP

Public HTTP requests made through the reader's background workers now use
short-lived supervised helpers. Each fetch has a 20-second elapsed deadline,
including DNS, redirects, headers and body reads. A slowly trickling response
cannot retain a source slot indefinitely. Closing the reader or ending a
collection cycle signals active helpers; failure leaves the last good cache
and read/save/hide state intact. RSS-to-Atom recovery can use two separate
fetches, so the per-fetch deadline is not a 20-second budget for the whole source.

The helper also has a kernel-owned self-deadline, tested without the parent
supervisor. Requests use bounded stdin, not command arguments; binary responses
stay in captured pipes, never the terminal. The existing public-address, verified
TLS, redirect and compressed/decompressed size policy remains shared. Request
input is limited to 16 KiB, bodies to the source's existing limit (at most 8 MiB),
and status JSON to 4 KiB. Invalid or partial results do not certify a cache.
There are no extra reader/timer threads or required packages. Gmail's separate
connector, media tools, local work and synchronous library callers keep their
existing execution paths; this is not a deadline on every dashboard operation.

This fixes a total-time gap in the previous socket-only timeout: Python's
[HTTP timeout bounds blocking operations](https://docs.python.org/3.14/library/urllib.request.html#urllib.request.urlopen),
not a whole continuously progressing transfer. The tradeoff is one Python
helper per active public request. In 20 warm generated-local samples on each
runtime, supervised medians were 84.72 ms on Python 3.14 and 60.92 ms on 3.12,
versus direct medians of 6.41/5.93 ms. Max child peaks were about 29/28 MB;
multiple concurrent helpers can increase transient memory. Descriptor/thread
counts stayed at four/one after fixture initialization and after the runs.
These finite measurements are not native Ghostty latency, live-network speed,
total app memory or a lifetime leak proof.

```bash
python3 -W error::ResourceWarning -m unittest -q test_source_transport
python3 -W error::ResourceWarning benchmarks/source_http.py
```

### Collect feeds with the dashboard closed

Close or restart any older dashboard process first. Then run a single collection
cycle without opening the terminal UI:

```bash
./dashboard.py --refresh-once
# Or collect only selected source IDs:
./dashboard.py --refresh-once --source openai-news --source zai-api --source meta-investor
```

The command uses the same configuration and SQLite cache as the reader. It
collects due RSS, publication indexes, model-repository metadata, and configured
SEC filings. It skips Gmail and local inputs, does not load archived bodies,
and does not download articles, images, videos, or comments. A SEC source still
requires your private contact setting. No scheduler or notifications are enabled.

Repeated runs respect each source's refresh interval and persisted failure
backoff, from one minute to one hour. Changed request identity, missing cache,
or clock rollback triggers a new check. A source without HTTP validators still
has its request identity recorded as a hash, not a URL or contact. Successfully
parsed snapshots and HTTP 304 responses use the existing cache and preserve
read/save/hide flags and bounded history. The next UI launch reads collected
stories normally.

Identical complete RSS, index, Hugging Face and SEC metadata selections skip
item preparation and database row rewrites while updating source-check health.
Without a usable HTTP 304, the metadata response still has to be fetched and
parsed. Changed content, request/retention settings, missing cache or an explicit
forced refresh takes the normal complete-import path.

There are at most three pending requests, including completed results awaiting
commit. The 120-second collection budget is checked between commits; unfinished
results are discarded, and sources not yet attempted remain due. An in-progress
SQLite transaction or schema migration is not forcibly interrupted. Successful
sources remain committed if another source fails. The JSON report includes
source IDs, outcomes, and counts, not request URLs, titles, bodies, or credentials.

The reader and collector take a nonblocking cache lock before opening SQLite.
If the reader or another collector owns that cache, the new process exits
without accessing it or making requests. Restart older dashboard processes
before using this command; they do not participate in the lock. The small
`.lock` file stays on disk and is ignored by Git for the default cache. Do not
delete it while a process is running. Process exit releases ownership, including
after a crash; the file's presence does not mean a process is still running.

| Exit | Meaning |
| --- | --- |
| 0 | Cycle succeeded, including an all-not-due run |
| 1 | Partial failure, timeout, or deferred work; successful sources retained |
| 2 | Invalid configuration/arguments or unavailable cache |
| 3 | Cache busy; expected skip when the reader is open |
| 130 | Interrupted |

Collection only happens when this command or the reader runs. An optional
schedule would close some between-visit gaps, but cannot fetch while the
computer sleeps or is offline, recover items already omitted upstream, or
guarantee every release or financial event. Successfully collected unread feed
history is protected by default. Read, unsaved/unhidden history is limited to
30 days and 500 rows per source. Saved and hidden rows remain protected.

### Cache concurrency and diagnostics

Disk caches use WAL only with SQLite's WAL-reset fix: 3.51.3+ or the patched
3.50.7/3.44.6 branches. Older runtimes use rollback journaling, so reads can still
delay writes; Source health explains the fallback. The guard checks SQLite, not
the Python version. See [SQLite's WAL documentation](https://sqlite.org/wal.html).

The normal disk-backed reader sends runtime source, flag and author-preference
transactions to one leased background writer. FULL durability and the default
1,000-page automatic checkpoint remain enabled on that connection; no second
passive-checkpoint owner is started. The UI uses short query-only frames and
releases them before terminal output, input or media waits. Startup migrations,
headless collection, private memory and explicit query-only compatibility paths
retain their existing behavior. See [Queued cache writes](#queued-cache-writes).

Keep this cache on local disk, not a network filesystem. Held readers can grow
the WAL until they release their snapshots; this is not a disk-size cap. Do not
delete or separate live `-wal`/`-shm` files. Checkpoint work can finish during
shutdown. Background execution does not remove large-import/recount CPU or I/O
cost, and shared CPU/native terminal work can still delay input.

Inspect an existing cache without reading sources, accounts, or item contents:

```bash
python3 dashboard.py --check-cache
python3 dashboard.py --check-cache --cache /path/to/cache.sqlite3
```

This read-only diagnostic reports SQLite version, journal mode, safety notice
and its connection settings. Its automatic-checkpoint value describes the
diagnostic connection, not the reader's background worker. It does not create or
migrate a missing cache. `i` shows the active reader's cache notice with source
health. Native Ghostty latency and long-session resources remain unverified.

```bash
python3 -W error::ResourceWarning -m unittest -q test_cache_backend
python3 -W error::ResourceWarning benchmarks/cache_readers.py
python3 -W error::ResourceWarning benchmarks/cache_checkpoint.py
python3 -W error::ResourceWarning benchmarks/cache_import.py --reader-checkpoints
```

### Current developer feeds

The shared configuration uses [claude.dev's advertised RSS](https://claude.dev/rss.xml)
for current Anthropic developer writing. It supplies titles, authors, dates, and
short descriptions without downloading articles, videos, or images. The source
keeps the `anthropic-engineering` ID from the old index so saved/read history
survives the switch. For an existing private config, replace that source block with:

```toml
[[sources]]
id = "anthropic-engineering"
title = "claude.dev"
type = "rss"
url = "https://claude.dev/rss.xml"
refresh_minutes = 30
```

Pete Steinberger's **blog** feed is no longer polled by default. On October 11, 2026,
its newest RSS item was dated February 15; the old Anthropic engineering index's
newest article was [May 25](https://www.anthropic.com/engineering/how-we-contain-claude).
These sources are quiet, not broken. Removing Pete's block leaves its cached rows
on disk; re-add the same `steipete` ID to see them and their saved/read state again.
The legacy `anthropic-engineering` index provider remains available for optional use.

The shared `simon-workflows` source now uses Simon Willison's
[agentic-engineering Atom feed](https://simonwillison.net/tags/agentic-engineering.atom):
his publisher-curated topic for professional coding-agent work. It remains one
feed in **Workflows & ideas**, checked every 30 minutes while open, without
accounts, paid ranking, linked-article requests or a broader personal feed.
A finite October 15 comparison found newer workflow posts in this tag than in
the previous `ai-assisted-programming` feed; neither tag is exhaustive.

Private configurations are not retargeted automatically. To opt in, change only
the URL in the existing `simon-workflows` block to
`https://simonwillison.net/tags/agentic-engineering.atom`, then restart. Keep the
same ID: overlapping posts retain their read/save/hide state, and normal history
retention still applies. The URL change revalidates this feed, not other sources.
Keeping the previous official URL also keeps its inferred topic; explicit groups
and custom URL/identity overrides are respected. `--check-sources` still reports
the old URL as an override—it does not silently rewrite or activate a feed.

The shared **ChatGPT & Codex Updates** source reads the RSS advertised by the
[official product changelog](https://learn.chatgpt.com/docs/changelog). It covers
publisher-curated product announcements, including app/mobile changes and model
availability in these products—not every CLI build or every model release.
It checks hourly only while the dashboard is open; no account, paid API, linked
documentation, images, videos or release binaries are fetched.

For an existing private config, add this optional block and restart:

```toml
[[sources]]
id = "codex-updates"
title = "ChatGPT & Codex Updates"
group = "Workflows & ideas"
type = "index"
provider = "codex-updates"
refresh_minutes = 60
```

Use this provider rather than adding its URL as an ordinary RSS article feed:
separate changelog sections share one page, so ordinary article deduplication
would group them together. The provider preserves independent section IDs,
complete supplied note text and dates, and uses `[PRODUCT UPDATE]` in the reader.
An edited note becomes unread again; saved/hidden state and unchanged notes
stay intact. Markdown examples remain plain text rather than executing markup.
CLI releases arrive as HTML and are kept as their readable text.
Malformed, headline-only or unsafe-link snapshots retain the last good cache.
Only the first 8 MiB is read: the feed lists newest first, so past that size the
oldest updates are left out. More than 500 updates in that part are refused.

On December 30, 2026 the feed had 211 updates in 4.6 MB (390 KB compressed),
nearly all of it CLI releases since September, growing by about 1 MB a month. At
that rate it passes 8 MiB around April 2027 and keeps loading. Unchanged-content detection avoids item rewrites, not transfer.
Private sources are not activated or rewritten automatically; `--check-sources`
lists this as an optional missing default when applicable.

The optional **Claude · Product Updates** source reads the
[public Claude changelog](https://claude.com/changelog), which replaced the help
article with product release notes in December 2026. It covers the apps, Claude
Code and the API, so a change can also appear in the platform release notes.
Each post is one entry with its title, day and summary. The reader uses
`[PRODUCT UPDATE]`. A post becomes unread again when its headline changes, not
when only its summary does; saved/hidden state is never changed.

```toml
[[sources]]
id = "claude-product"
title = "Claude · Product Updates"
group = "Workflows & ideas"
type = "index"
provider = "claude-product"
refresh_minutes = 60
```

It makes one changelog request hourly while open, not a browser session or a
request for each post. The page shows the 20 newest posts, a few days' worth, so
posts can be missed if nothing collects feeds for longer than that.

The page has no stable contract. If it is missing or its posts cannot all be
read, one more request reads the
[official feed](https://claude.com/changelog/rss.xml), which lists about 50 posts
without summaries. Headlines then keep arriving until the page can be read again.
If both fail, the last good cache stays.

No account or paid API is needed; linked pages, images and video are not
downloaded, and script markup is never executed. Text links are retained only for
HTTP(S) URLs; unsafe targets are displayed as text. Limits are 2 MiB and 500
posts. Private configs are not automatically changed or activated; add the block
and restart to opt in.

Run an optional bounded public check, without personal feeds or cache:

```sh
python3 benchmarks/claude_product_notes.py --live --revalidate
```

This compares the links, days and readable characters of every post with the
parsed entries, checks a disposable cache round trip, and verifies that an
unchanged response writes no item rows. `--revalidate` permits a second
request; it does not prove continued upstream availability or native performance.

### Free expert X feeds

The shared configuration retains four paused [FxEmbed RSS feeds](https://docs.fxembed.com/guide/advanced/rss-atom-feeds/)
under **Paused feeds**. Set `paused = false` inside an existing source block and
restart to resume it under Workflows & ideas. No X developer approval, API key, cookie, paid API
or subscription is required.

| Source ID | Person | X handle |
| --- | --- | --- |
| `boris-x` | Boris Cherny | `bcherny` |
| `thariq-x` | Thariq Shihipar | `trq212` |
| `pete-x` | Pete Steinberger | `steipete` |
| `mollick-x` | Ethan Mollick | `emollick` |

When resumed, each feed requests 20 recent posts/reposts at its configured
interval while the dashboard is open, without replies by default. The shared
interval is 30 minutes; an existing private interval is preserved. Paused feeds
make no automatic or manual feed requests. Text, dates, original-post links and
embedded photos use the existing RSS reader; parsing does not fetch linked
articles or media. Selecting a post can load its photo through the usual bounded
image worker. MP4 enclosures are not automatically downloaded or played; use
**Open original** for those videos. Profile/channel artwork is not shown as a
post image. Mollick's newsletter and claude.dev remain separate sources.

If a post has no usable image in its HTML body, the reader now uses one declared
image enclosure or Media RSS poster as a fallback. This also supports Atom image
enclosures. Existing HTML galleries take precedence: attachment metadata does
not add a second logo, duplicate size or alternate video frame to them. Channel
artwork, non-image enclosures and declared tiny tracking images are ignored.
Only HTTP(S) image references enter the existing bounded image worker; parsing
itself does not fetch them. There is no new video extraction or autoplay path.
This is [standard feed metadata](https://www.rssboard.org/media-rss), not an
expert-name or provider-specific workaround. Restart to load the parser update;
its version change forces one fresh feed snapshot instead of reusing an older
HTTP 304 result that lacks these previews. Item identities and flags are kept.

These are unofficial, best-effort feeds, not complete X timelines or a guaranteed
alert service. The provider can fail or omit posts. An error preserves cached
posts and read/save/hide state, appears in **Source health**, and follows the
existing background retry/backoff; it does not require a login or paid upgrade.
For documented FxEmbed RSS paths on `fxtwitter.com` or `fixupx.com`, a 404 gets
one attempt at the same-origin Atom equivalent. Each refresh makes at most two
feed fetches, including conditional-cache recovery and excluding HTTP redirects.
Other failures do not trigger a format retry. RSS validators are not sent to
Atom, and Atom validators are not saved against the RSS URL. This is an alternate
format on the same service, not an independent backup provider.
Duplicate original-post URLs use the existing deduplication rules, not a
semantic guess that a blog and an X post say the same thing.

If you already have `dashboard.local.toml`, copy the four `*-x` blocks from
[dashboard.toml](../dashboard.toml) into it and restart. Local configs are not
automatically merged or changed. To try the public catalog without touching
your existing cache or using Gmail:

```bash
./dashboard.py --config dashboard.toml --cache ':memory:'
```

An opt-in live refresh/parser/cache check uses the same fallback policy, with
at most two feed fetches per source and an in-memory cache. Each feed fetch uses
the reader's owned 20-second HTTP deadline, and its helper is closed on success,
failure or interruption. It does not read your local config or credentials:

```bash
python3 benchmarks/expert_feeds.py --live
```

The October 14, 2026 diagnostic returned 20 readable posts from each feed and
preserved all 80 in its disposable cache. Newest supplied publication dates were
October 13 for Boris and October 14 for Thariq, Pete and Mollick. Earlier checks
encountered intermittent 404s, including an RSS request recovered through Atom.
Working free access is verified, not timeline completeness or continued provider
availability. Do not use these feeds alone for critical release or financial alerts.

The probe also reports oldest/newest supplied publication dates, dated item
counts, feed-fetch attempts and successful decoded response bytes. An optional
`--count 100` temporarily tests the provider's documented wider window without
editing shared/private settings or the original cache:

```bash
python3 benchmarks/expert_feeds.py --live --source pete-x --source thariq-x --count 100
python3 -W error::ResourceWarning -m unittest -q test_expert_windows
```

On October 15, 2026, all four public feeds returned and round-tripped both 20
and 100 entries through a disposable cache. Their observed publication-date
spans were:

| Feed | 20 entries | 100 entries |
| --- | --- | --- |
| Boris | 8.1 days | 61.9 days |
| Thariq | 7.0 days | 33.2 days |
| Pete | 4.8 days | 15.5 days |
| Mollick | 1.9 days | 13.4 days |

A date range is not proof of a continuous timeline or every intervening post.
One Pete entry in the 100-item snapshot had no extracted body text; the reader
cannot restore content omitted upstream. All eight requests succeeded with one
feed-fetch attempt each. Larger requests took about 3.1–4.7 seconds versus
0.7–1.4 seconds in the smaller sample; these are finite network observations,
not UI latency or a performance guarantee.

Combined successful decoded bodies were 73,374 bytes for 20 entries/feed and
357,475 bytes for 100. At the same full-response sizes, 16 half-hour polls over
eight hours open would be about 1.1 versus 5.5 MiB, before startup/manual polls,
headers, redirects, failed responses, media and wire compression. Actual costs
and windows vary. Existing defaults remain 20; increasing the window adds an
initial Unread backlog and requires an explicit configuration choice. A wider
window helps catch-up after closure, but does not collect while closed.

Until November 13, 2026, Reddit communities worked without OAuth through their
public feeds, configured like this:

```toml
[[sources]]
id = "local-first"
title = "r/LocalLLaMA"
type = "rss"
url = "https://www.reddit.com/r/LocalLLaMA/.rss"
```

### Official publication indexes

Some labs do not supply RSS. These adapters read their public publication indexes
or page-widget metadata without launching a browser or fetching individual articles:

```toml
[[sources]]
id = "anthropic-news"
title = "Anthropic News"
type = "index"
provider = "anthropic-news"
refresh_minutes = 5
```

Publication-index providers: `anthropic-news`, `anthropic-engineering`, `meta-ai`,
`kimi-research`, `cohere-blog`, `minimax-news`, and `minimax-research`.
The provider chooses the official URL; this is not a general website scraper.
Anthropic's adapter includes featured root-level model pages and the publication
collection embedded as JSON in its index. It does not execute the page's scripts.
Meta's existing `meta-ai` provider reads the featured/latest cards in the
[current official research index](https://research.meta.ai/), replacing the
older `ai.meta.com/blog/` index. Its source ID and 15-minute interval stay the
same; restart to use the new endpoint, without editing your private config.
Cached legacy stories and their read/save/hide state remain subject to the
existing retention rules. Footer model links are not treated as news, and the
publisher's genuine legacy-blog links keep their original URLs. One bounded
metadata GET is made per refresh; no linked articles, scripts or media are fetched.
Calendar dates retain day precision. This covers the visible index, not every
archive page or a guarantee of every Meta announcement.
For these Anthropic/Meta publication indexes, each recognized article link must
have a readable title in the visible cards or supported publisher metadata.
A valid older card cannot conceal a newly unrecognized one: the refresh fails
and Source health reports an error while last-good cached posts and flags stay
intact. This check runs before the 100-item output limit and ignores Meta's
navigation regions. It does not detect every possible new publisher URL/schema.
The parser-version change causes one fresh snapshot on restart; unrelated feed
and API changelog validators are unchanged.
Anthropic visible-card and CMS dates retain the precision the publisher supplies:
calendar days stay days, while actual timestamp offsets and midnight times remain
instants. The next successful refresh reparses affected Anthropic index caches
once; item identities and read/save/hide state do not change. Other source
validators are unchanged.

Missing publication dates stay missing; lab adapters preserve day-only dates
without inventing publication times. Queue sorting uses UTC midnight as a
day-only ordering anchor; ages preserve day precision. Timezone-free datetimes
use UTC as a consistent convention, not a claim about the publisher's location.
Explicit offsets retain their actual instants. Summaries are labeled as index
excerpts, not full articles. Page formats may change; unrecognized responses fail
visibly and keep cached content rather than silently emptying the feed.

### Kimi Cohere and MiniMax announcements

The shared configuration includes [Kimi's research index](https://www.kimi.com/en/blog/),
[Cohere's blog](https://cohere.com/blog), and the public metadata used by
[MiniMax's news page](https://www.minimax.io/news). For an existing private
configuration, copy the blocks you want into `dashboard.local.toml`:

```toml
[[sources]]
id = "kimi-research"
title = "Kimi · Research"
type = "index"
provider = "kimi-research"
refresh_minutes = 15

[[sources]]
id = "cohere-blog"
title = "Cohere · Announcements"
type = "index"
provider = "cohere-blog"
refresh_minutes = 15

[[sources]]
id = "minimax-news"
title = "MiniMax · News"
type = "index"
provider = "minimax-news"
refresh_minutes = 15
```

Kimi's index includes official GitHub, GitHub Pages, and Hugging Face links as
well as blog articles. Cohere's featured and product-carousel cards are included
alongside its first Browse all page; some newer announcements appear only in
those cards. Its official [Product Launch index](https://cohere.com/blog/tag/product-launch)
is merged as a companion, including dated legacy notices missing from the main
page's metadata. Metadata collection uses two fixed index requests; the separate
bounded Finance-article checks described above may follow two official Cohere
announcement links when this source belongs to AI labs & APIs.
MiniMax uses one GET to `/api/news?page=1&locale=en`, the route advertised by its
public page widget. The adapter does not follow pagination or fetch linked
articles, reports, images, model cards, or weights. No JavaScript executes.

Each response is limited to 2 MiB; Cohere is limited to 4 MiB across both indexes
and 100 merged notices. A validator for one page cannot certify both, so Cohere
fetches both indexes unconditionally. An unchanged complete merged digest still
avoids rewriting cache rows. A failure in either index retains the last complete
snapshot; no additional response cache, source entry, account or service is used.
Other adapters retain their existing single-index HTTP validation behavior. Only
publisher headlines, dates, categories, and supplied index excerpts are stored.
Markup in excerpts remains literal text, not embedded images. Publisher IDs
preserve read/save/hide state when a headline or link changes. Day-only dates
stay day-only; image paths, update timestamps, and fetch time are not publication
dates. A malformed recognized collection fails the whole refresh and retains
the previous cache rather than accepting a partial snapshot.

An October 15 snapshot inventory checked 19 Kimi and nine MiniMax news notices.
Two live Cohere polls returned 31 notices versus the old main-page-only 22,
preserving all existing flags. The companion added about 0.65 MiB of decoded HTML
per poll in that sample (about 21 MiB over eight hours open at 15-minute polling).
Wire usage depends on compression/protocol overhead and future page sizes. This
improves the two supplied windows, not the complete publisher archive or future
uninterrupted coverage.
MiniMax's news index includes financial announcements but omits some product
launches published elsewhere on its site. These are finite publication windows,
not complete model-release archives or guarantees of detecting every launch.

The defaults add twelve scheduled checks per hour while open. Two live polls
each transferred about 235 KB of compressed response bodies across all three
sources; none supplied reusable ETag/Last-Modified validators. Using that sample,
15-minute polling estimates about 23 MB over 24 hours open or 7.5 MB over eight
hours, excluding HTTP headers, TLS, DNS, and other protocol overhead. Actual
payloads and compression can change. Background workers parse the responses;
network delay does not run in the input loop. These page formats and the MiniMax
widget route are not stable public API contracts.

### MiniMax research and product launches

`minimax-research` reads the dated publication cards in
[MiniMax's research index](https://www.minimax.io/blog), separately from the
corporate/news widget above. The shared configuration includes both. Existing
private/local overrides are not edited; add this optional block if wanted:

```toml
[[sources]]
id = "minimax-research"
title = "MiniMax · Research"
type = "index"
provider = "minimax-research"
refresh_minutes = 15
```

The parser uses each card's heading, date/category spans and supplied excerpt.
Navigation, scripts, styles, image URLs, global page-update timestamps and linked
articles are not content. No CSS utility names or model names are matched.
All recognized cards are validated before returning the latest 100; malformed
tails, bad links/dates, conflicting cards, incomplete HTML, oversized fields or
more than 200 recognized records fail the whole refresh and retain last-good data.
The response limit remains 2 MiB and parsing/preparation stays on source workers.

The index has no immutable publication IDs. Canonical-permalink hashes keep
read/save/hide state through heading/excerpt corrections; a publisher URL move
becomes a new identity. The adapter preserves day precision and does not claim
that a publication date is the exact model-availability time. Index excerpts
remain explicitly labeled; Open Original supplies the full article.

Two October 12 UTC live production-path polls in disposable SQLite each returned
12 publications, including M3, H3 and Music 3.0, with newest supplied date
August 13. Each made one GET and transferred 18,017 gzip response-body bytes;
stored metadata and read/save/hide flags survived the second poll unchanged.
No reusable validators were provided in that sample. At the 15-minute interval,
extrapolated body transfer is about 1.73 MB per 24 hours open, or 0.58 MB over
eight hours; HTTP/TLS overhead and future payload changes are excluded.

Twenty warm offline parser samples on Python 3.14.8/3.13.5 had medians 4.76/4.94 ms
for the captured 134,698-byte decoded index. Separately traced single-parse peaks
were about 0.37/0.40 MB; after 100 finite parses only about 2.2 KB remained above
the tracing baseline. These are finite Python allocation observations, not
process RSS, native Ghostty latency or zero all-day leak proof. Raw publisher
HTML/excerpts are not included in the public review bundle.

This improves direct launch coverage, not every MiniMax product/API change or
every lab. Publisher layout/windows can change, and collection still requires
an open reader or an explicitly run headless collection cycle. No closed-app
schedule, durable alerts, private config/account access or X timeline was added.
Use `--check-sources` to see whether this optional default is absent locally.

```bash
python3 -W error::ResourceWarning -m unittest -q test_minimax_research
python3 dashboard.py --check-sources
```

### Official API and model release notes

`minimax-models` reads [MiniMax's official model-release catalogue](https://platform.minimax.io/docs/release-notes/models),
separately from its news and research pages. It includes notices for speech,
video, image and music models as well as language models. It is a shared default;
existing private configurations are not auto-merged. Add this optional block
and restart if wanted:

```toml
[[sources]]
id = "minimax-models"
title = "MiniMax · Model Updates"
group = "AI labs & APIs"
type = "index"
provider = "minimax-models"
refresh_minutes = 15
```

One public text export is fetched per normal check. No account, inference call,
JavaScript, linked article, image, audio or video is accessed. Open Original
opens the supplied announcement/documentation link. The reader labels these
notices **Model update**, leaving API-update and model-repository labels alone.
The initial import includes all supplied historical notices, not just Today.

Publisher days remain calendar days. A month-only notice stays undated with
its supplied month clearly stated in the excerpt; no first-of-month day or
fetch timestamp is invented. AI updates and Unread retain these notices until
reviewed. Source health distinguishes
the newest supplied day from month-only notices. The publisher's catalogue
order is kept without ordering an imprecise month as an exact instant.

There are no immutable entry IDs in the export. Complete date/period, title,
destination and excerpt hashes identify revisions before display shortening;
edits appear as new notices. Different releases pointing to the same guide
stay separate in combined queues. Complete malformed/oversized catalogues
fail visibly and retain last-good cache/flags rather than returning a partial
success. Bounds are 2 MiB decoded response, 1 MiB text and 500 notices; excerpts
above 8,000 characters are explicitly shortened. Identical parsed selections
skip preparation and item writes even without HTTP validators.

An October 15, 2026 UTC live check matched all 22 supplied cards and their
links to cache round trips: 19 supplied days and three month-only entries.
Two full responses were 6,027 decoded bytes each; no HTTP 304 was provided and
the unchanged refresh wrote no story rows. At that size, four normal polls are
about 24 KiB/hour before compression, excluding headers, startup and manual
refreshes. This is decoded metadata, not measured wire transfer.

The newest supplied day in that finite check was July 31, 2026. This catalogue
adds coverage absent from current news/research windows, but quietness does
not prove completeness or continued availability. It is not an inference API,
background collector, closed-app alert or guarantee of every MiniMax launch.
The separate API changelog last showed October 2025 and is not added as a
current API-update source.

```sh
python3 -W error::ResourceWarning -m unittest -q test_minimax_models
python3 benchmarks/model_notes.py --live --revalidate --providers minimax-models
```

The `cohere-api` provider reads [Cohere's official release-note RSS](https://docs.cohere.com/v2/changelog.rss),
covering model releases, API changes and retirements separately from its blog.
It uses the publisher's native feed, not the paginated HTML or the undated
Markdown export. No account, API key, inference, browser or linked-page/media
request is needed. Polling runs only while the dashboard is open.

```toml
[[sources]]
id = "cohere-api"
title = "Cohere · API Updates"
group = "AI labs & APIs"
type = "index"
provider = "cohere-api"
refresh_minutes = 15
```

Copy the block into your private config to enable it; shared defaults do not
alter private settings. Initial collection includes the supplied historical
archive. Each note keeps its official permalink and publisher day, not an
invented release time. Full readable content is fingerprinted before shortening
long excerpts: edits reopen the same note as unread, preserving saved/hidden
state. Repeated links with identical readable content use the newest supplied
day; conflicting copies reject the refresh rather than silently overwrite it.
Malformed or oversized feeds keep the last good cache and report an error.
The limits are 2 MiB per response, 500 records and 1,048,576 body characters per record.

An October 14 live check read 65 supplied records (64 distinct notices), from
February 22, 2022 through September 30, 2026. The first response was 335,394
decoded bytes; the conditional follow-up returned HTTP 304 and made zero item
writes. This verifies the current feed/parser/cache path, not complete future
announcements or collection while closed. To repeat using a disposable cache:

```sh
python3 benchmarks/model_notes.py --live --revalidate --providers cohere-api
```

The `claude-api` provider reads the [official Claude Platform release-note RSS](https://platform.claude.com/docs/en/release-notes/feed.xml).
It covers the Claude API, SDKs and Console, complementing Anthropic News and
Claude Code releases. It polls every 15 minutes while the dashboard is open;
there is no background collector, account, API key or paid request.

```toml
[[sources]]
id = "claude-api"
title = "Claude · Platform Updates"
group = "AI labs & APIs"
type = "index"
provider = "claude-api"
refresh_minutes = 15
```

Despite the `index` configuration type, this adapter uses the publisher's native
RSS, not an HTML scraper. Copy the block into your private config to enable it;
shared defaults do not alter private configuration. Each publisher day retains
its complete set of bullets, its official permalink and day-only date. An edited
entry becomes unread again without changing its identity, saved or hidden state.
Date-heading collision suffixes (such as `#october-15-2026-5`) retain the exact
RSS link and matching GUID; foreign pages and mismatched dates still fail.
Restart to use the fix. Only this source's parser identity changes, prompting
a fresh snapshot without invalidating other feeds' HTTP validators.
The content fingerprint covers the full note before any 8,000-character excerpt
shortening. Images, scripts and linked documentation are not fetched. A malformed,
ambiguous or oversized feed keeps cached content and reports a source error.
The limits are 2 MiB per response, 1 MiB of text per note and 500 daily entries.
Unchanged validated snapshots reuse item rows. This is the archive supplied by
the publisher, not a guarantee of every announcement or collection while closed.

A finite October 15 check ingested all 154 supplied sections, spanning
May 10, 2024 through October 15, 2026, from one 217,497-decoded-byte RSS response.
All reader bodies, IDs, dates and AI-update badges round-tripped correctly.
A simulated immediate follow-up was not due and made no request or cache write.
This verifies that snapshot's HTTP/parser/cache path, not future publisher
availability or native terminal behavior.

```sh
python3 -W error::ResourceWarning -m unittest -q test_claude_notes test_claude_permalinks
python3 benchmarks/model_notes.py --live --revalidate --providers claude-api
```

The `openai-api` provider reads the [official OpenAI API changelog](https://developers.openai.com/api/docs/changelog)
through its advertised Markdown export. It complements OpenAI News with API
model launches, capability changes, pricing/access updates and deprecations.
It is in **AI labs & APIs** and polls every five minutes while the app is open.
It needs no account, API key, browser process or inference call.

```toml
[[sources]]
id = "openai-api"
title = "OpenAI · API Updates"
group = "AI labs & APIs"
type = "index"
provider = "openai-api"
refresh_minutes = 5
```

Copy this block into your private config if you use one; shared defaults do not
overwrite or automatically add to private configuration. One bounded request
reads the complete supplied export, not a guessed model-name subset or the first
100 notes. The limits are 2 MiB of response bytes, 1 MiB of text and 500 updates;
exceeding them or an unrecognized format retains the cache and reports a source
error. Examples remain inert text, and no linked pages or media are fetched.

Each dated update has its own body and publisher day. The export has no stable
entry IDs: identical notes keep their IDs when other notes are added or reordered,
but edited notes become new unread revisions. Saved/read/hidden older versions
are not rewritten. Identity uses the complete note, even when its displayed
excerpt exceeds 8,000 characters and is shortened. Open Original opens the
changelog page; no per-entry anchor is invented. Same-day updates stay separate.
Identical complete parsed snapshots reuse cached notes without preparing or
rewriting item rows, even when the server provides no HTTP validators. Source
health still records the successful check. Changed notes, missing caches and
manual full refreshes do not take that shortcut.

A finite October 13 live check ingested all 179 dated notes, from October 6,
2023 through October 8, 2026. Initial collection includes that supplied archive;
Today still applies the rolling 24-hour/day-overlap policy. Two identical reads
were 74,650 decoded bytes each and supplied no usable validators. At that size,
five-minute full responses for 24 continuously open hours would total about
21.5 MB decoded, not wire traffic or a sustained bandwidth measurement. The
advertised developer RSS feed was a documentation catalog, not these notes.
This does not establish complete announcements, future format stability or
collection while closed.

```sh
python3 -W error::ResourceWarning -m unittest -q test_openai_notes
python3 benchmarks/openai_notes.py --live --revalidate
```

The `mistral-api` and `deepseek-api` providers add direct
[Mistral model/API changes](https://docs.mistral.ai/resources/release-notes) and
[DeepSeek's API changelog](https://api-docs.deepseek.com/updates). They complement
Mistral News and DeepSeek repository metadata, which are not complete API-release
signals. Both sources use publisher dates, not the fetch clock, and require no
account, API key, browser process, model weights or paid inference.

```toml
[[sources]]
id = "mistral-api"
title = "Mistral · API Updates"
group = "AI labs & APIs"
type = "index"
provider = "mistral-api"
refresh_minutes = 15

[[sources]]
id = "deepseek-api"
title = "DeepSeek · API Updates"
group = "AI labs & APIs"
type = "index"
provider = "deepseek-api"
refresh_minutes = 15
```

New shared defaults do not overwrite your private config; add either block if
desired. Mistral uses the small Markdown export advertised in its
[documentation catalog](https://docs.mistral.ai/llms.txt): each explicitly dated
section becomes one item containing every model/API/security/product bullet for
that day. No date-only anchor is invented. DeepSeek reads only its complete
article region, with each update heading's containing date and supplied section
link. Navigation, scripts, images and linked articles are not fetched or run.

Both adapters validate the complete supported collection rather than silently
keeping only the first 100 entries. Limits are 2 MiB per response, 1 MiB of parsed
text and 500 items; malformed/incomplete/over-limit documents fail visibly and
keep last-good content. Individual 8,000-character excerpts are labelled.
Complete content is hashed before shortening: unchanged notes keep their IDs,
while edits appear as new unread revisions. Older saved/read records keep their
flags. Same-day DeepSeek cards remain distinct; Mistral groups the day's bullets.

Identical complete snapshots skip preparation and item-row writes even without
HTTP validators. Available ETag/Last-Modified validators can avoid downloading
the body on HTTP 304. The October 13 finite production check imported all 58
Mistral date sections and all 22 DeepSeek cards across 21 dates. Responses were
14,692 and 48,079 decoded bytes. Mistral's second request returned 304; DeepSeek
returned identical HTML, with zero item writes after either unchanged check.
These are finite reads, not upstream completeness or future-availability proof.

```bash
python3 -W error::ResourceWarning -m unittest -q test_model_notes test_release_sources test_openai_notes
# Opt-in: makes one public documentation GET per source, plus one revalidation.
python3 -W error::ResourceWarning benchmarks/model_notes.py --live --revalidate
```

The `gemini-api` and `grok-api` index providers read Google's dated Markdown
[Gemini API changelog](https://aistudio.google.com/docs/changelog) and the
[Grok API release notes](https://docs.x.ai/developers/release-notes). These capture
API-only model launches, capability changes, and deprecations independently of
Reddit and news aggregators. No API keys or browser process are needed.

```toml
[[sources]]
id = "grok-api"
title = "Grok · API Updates"
type = "index"
provider = "grok-api"
refresh_minutes = 15
```

Each Gemini dated section becomes an item; each Grok update heading becomes an
item with its own containing card's date. Only the known article region is read,
not navigation, scripts, or page images. Each refresh fetches one page and keeps
every supported update on it, rather than silently keeping only the first 100.
Pages over 2 MiB or 500 updates fail visibly and retain cached content. An
update's displayed text is limited to 8,000 characters with a visible shortening
note. Open Original links to the specific section. Distinct sections
remain distinct during deduplication. The publisher's anchor keeps the note's
identity stable; Save and Hide remain your choices when its content changes.

Gemini and Grok headings supply calendar days, not publication times. These
notes keep day precision: age labels use calendar days and Today includes any
supplied day that overlaps the last 24 hours. Their next successful refresh
reparses old midnight-valued snapshots without resetting read/save/hide state.

Grok's recent month/day labels omit the year. The adapter resolves it from the
publisher's page-update metadata and descending month archive, and labels that
inference in the item. It never substitutes the current/fetch year. Explicit
archive years take precedence. Ambiguous dates, missing section links, partial
card structures, unclosed article regions, and unrecognizable pages fail visibly
and retain cached updates.
These formats are not stable APIs; linked docs and full changelog history are
not downloaded separately.

The `zai-api` provider reads Z.ai's advertised
[model release-notes Markdown export](https://docs.z.ai/release-notes/new-released.md).
Each dated model update keeps its own title and text. Open Original points to
that date's section on the [reading page](https://docs.z.ai/release-notes/new-released).
Dates keep the publisher's day precision; they are not inferred launch times.
Incomplete exports, conflicting anchors, and changed section formats retain
cached updates and report a source error. Fenced examples stay literal text;
images, linked articles, model weights, and JavaScript are not fetched or run.
All supported updates in the supplied export are retained; exports over 2 MiB
or 200 updates fail instead of returning a successful partial collection.

```toml
[[sources]]
id = "zai-api"
title = "Z.ai · Model Updates"
type = "index"
provider = "zai-api"
refresh_minutes = 15
```

Gemini, Grok and Z.ai hash complete parsed titles and text before display
shortening. Identical validated pages skip item preparation and item-row writes;
changed notes, missing cache/date metadata and a forced full refresh require an
import. Their first refresh after this archive upgrade does not reuse validators
from the previous sliced cache. Existing note IDs remain unchanged. A changed
complete title/text fingerprint makes an already-read note **Unread** again,
including changes beyond the displayed excerpt. An unchanged note or a change
only to fetch/source/date-explanation metadata does not reopen it. The existing
preview-and-leave behavior marks the current version read; Enter is not required.

Save remains a bookmark on the current note, not an immutable saved revision.
Hidden notes stay hidden. A stale read action against a previous fingerprint
cannot mark the replacement content read; grouped read receipts are atomic.
Older notes reenter Unread with their original publisher date, not a fabricated
new publication time, so they do not automatically move into Today.

Legacy caches without full fingerprints compare their stored title and excerpt
on the first refresh, then adopt a full fingerprint. Unchanged legacy notes do
not all become unread. Earlier changes outside an old stored excerpt cannot be
reconstructed; future changes are compared against the new complete fingerprint.
Current imports compare compact cached metadata; older/invalid metadata falls
back to the original row. No revision rows, database columns, extra requests or
new dependencies are added. Other feeds retain their existing read semantics;
OpenAI/Mistral/DeepSeek keep their separate content-version entry behavior.

```bash
python3 -W error::ResourceWarning -m unittest -q test_release_review
# Generated content and a disposable cache only; no publisher or account access.
python3 -W error::ResourceWarning benchmarks/release_review.py --counts 112 500
```

Two public-document reads on October 13, 2026 retained 142 Gemini, 55 Grok and
eight Z.ai updates, matching independent heading inventories. Gemini's previous
100-item slice omitted 42 older entries; its newest release was already inside
that slice. Each source's selected first and last body round-tripped correctly,
and identical second snapshots made zero item-row writes. All responses were
full bodies, totaling 749,067 decoded bytes for the first three-source poll:
this check demonstrates database-work reuse, not reduced network transfer.
These are bounded current-page archives, not a guarantee of every release or
future publisher format/availability.

On October 11, 2026, this export supplied eight updates, newest August 26.
Normal polling fetched one 5,365-byte decoded Markdown response, about 2.2 KB
compressed. It did not provide usable HTTP validators. At the current size,
four scheduled checks per hour transfer about 8.8 KB of response bodies while
the dashboard is open, excluding protocol overhead, startup, and manual checks.
The HTML reading page is not part of normal polling. A quiet release-note page
is not a fetch failure, nor proof that every product launch appears there.

### Public model-repository metadata

```toml
[[sources]]
id = "deepseek-models"
title = "DeepSeek · Models"
type = "huggingface"
author = "deepseek-ai"
limit = 20
refresh_minutes = 15
```

`author` is an exact Hugging Face organization/user name; `limit` accepts 1–50.
The default configuration uses DeepSeek and Qwen's official organizations.
Only public metadata is fetched: no tokens, weights, inference, or model-card
downloads. The reader says **MODEL REPOSITORY** and labels age as **repo created**.
Repository creation is not the release date or the date a repository becomes
public. Sorting by creation can miss an older repository made public later;
API-only releases are not covered. These are supplementary signals, not substitutes
for official announcements.

### Model Studio availability updates

`modelstudio-models` reads Alibaba's official
[model releases and updates page](https://www.alibabacloud.com/help/en/model-studio/newly-released-models).
This complements Qwen repository metadata with API-only and regional availability
updates. The page also includes partner models; this is not a Qwen-only feed or
a guarantee of every worldwide launch. Qwen's
[legacy advertised RSS](https://qwenlm.github.io/blog/index.xml) currently stops
in September 2025, so it is not used as a current announcement feed.

```toml
[[sources]]
id = "modelstudio-models"
title = "Alibaba · Model Availability"
group = "AI labs & APIs"
type = "index"
provider = "modelstudio-models"
refresh_minutes = 15
```

The adapter reads the supplied public HTML entries without running scripts,
opening linked articles/media, signing in or making inference/model API calls.
It groups regional entries into one update per supplied availability day, preserving
their model IDs/aliases, regions and explicit service scopes. A missing scope is
labeled as missing, never inferred. These dates are **regional availability**, not
necessarily the model's first worldwide release; no publication time is invented.
Open original leads to the shared publisher page, not a fabricated per-day URL.
Independent days remain separate in combined feeds despite sharing that URL.

The initial sync includes the supplied historical days. Unread-history protection
and read/save/hide behavior are unchanged. Previews longer than 8,000 characters
are explicitly shortened; the complete normalized day's metadata is fingerprinted
before shortening so a later edit can reopen its read state. Identical duplicate
entries coalesce; malformed/partial pages and supported-size violations
fail visibly and retain the good cache. Bounds are 2 MiB of HTML, 2,000 entries and
500 supplied days; this is not an archive crawler or a complete upstream guarantee.

Shared defaults do not merge into your existing private config. Copy this block
there if desired and restart; no background service is installed. A December 30,
2026 live check matched all 543 supplied entries to 229 daily updates and their
cache round trips. It received about 651 KiB decoded per fetch. At that size,
15-minute polling while open for 24 hours is about 61 MiB of decoded responses,
excluding startup/manual refreshes. This is not a measured wire-transfer count.

```sh
python3 -W error::ResourceWarning -m unittest -q test_modelstudio_sources
python3 benchmarks/modelstudio.py --live --revalidate
```

### AI business news

The default `nvidia-results` source reads NVIDIA's public
[quarterly-results catalogue](https://investor.nvidia.com/financial-info/quarterly-results/default.aspx)
independently of its general newsroom feed. It requests the four most recent
quarterly entries, polls every 15 minutes while open, and links to each official
financial-results notice. No figures, PDFs, charts, transcripts or webcast are
downloaded. The widget's `ReportDate` field is a fiscal/catalogue date, **not** a
publication date; the feed explicitly leaves notices undated and labels their
fiscal period (for example, FY2027 Q2). Fiscal years need not match calendar years.

```toml
[[sources]]
id = "nvidia-results"
title = "NVIDIA · Financial Results"
group = "Business & finance"
type = "index"
provider = "nvidia-results"
refresh_minutes = 15
```

Existing local configurations are not auto-merged: copy this optional block if
you want it. `--check-sources` reports when it is absent. The public widget route
is not a stable API contract; invalid/empty schemas retain cached notices and
surface a source error. This is quarterly-results coverage, not comprehensive
funding, transactions, SEC filings, or an alert when the dashboard is closed.

An October 12, 2026 live check fetched 17,858 decoded bytes for four quarters
and the actual collector cached four notices into an isolated test database.
At that payload size, four polls transfer about 70 KiB/hour of decoded response
bodies, excluding protocol overhead, startup and manual refreshes. Compression
can reduce network bytes; this figure is not a measured wire-transfer count.

FT's public AI RSS feed supplies headlines and summaries, including financial
and corporate reporting. Full articles may require a subscription; the dashboard
does not bypass it. This feed also carries non-financial AI stories and is not
a complete earnings, SEC-filing, funding, or transaction calendar.

AMD's and [Intel's official investor-news feeds](https://www.intc.com/news-events/press-releases)
are included by default, alongside [Meta's advertised investor RSS](https://investor.atmeta.com/resources/email-alerts-and-rss/default.aspx)
and [Microsoft's press-release feed](https://news.microsoft.com/source/tag/press-releases/).
They carry earnings, transactions, partnerships, and other company announcements,
not only AI-specific or financial news. An announced earnings-call date is not
the same as published financial results. These sources do not depend on Reddit.

AMD, Intel, and Meta supply headlines, not full article bodies. Empty text-only feeds
say "Headline-only feed" in the reader; Open original reads the article at its
publisher. Microsoft supplies full bodies when included in its feed. The reader
separates HTML table cells with `|`, keeps blank cells, and labels merged cells
with their supplied row/column spans. This is a linear text preview, not a
reconstruction of the publisher's table grid or financial-figure extraction.
Open original remains available for the full presentation.

Intel, Microsoft, and Meta poll every 15 minutes while the dashboard is open. Together
they add twelve scheduled feed fetches per hour, excluding startup/manual
refreshes and media. A live October 11 check received 12 Intel items and 10
Microsoft items; Microsoft's unchanged refresh returned HTTP 304 without a body.
That reduces repeated transfer/parsing, not the number of scheduled checks.
Feed windows are finite: these sources do not establish complete financial
coverage. The reader does not capture while closed; `--refresh-once` can collect
these sources separately, but no background schedule is installed.

Meta's October 11 check returned ten headline-only entries, including a quarterly
results announcement. The newest entry was dated September 10; a successful
fetch does not prove that this rolling feed includes every recent announcement.
The dashboard does not infer figures from headlines, fetch linked results
automatically, or hide non-AI investor announcements with keyword rules.

### Alphabet and Amazon investor announcements

The shared configuration includes the announcement metadata used by
[Alphabet's investor news page](https://abc.xyz/investor/news/default.aspx) and
[Amazon's investor site](https://ir.aboutamazon.com/overview/default.aspx), and
[Oracle's investor news](https://investor.oracle.com/investor-news/).
These sources include quarterly results, earnings-call notices, and other
company announcements. They are not filters for AI relevance: no announcement
is excluded by a title keyword. A call notice is not a results announcement.

If you already use `dashboard.local.toml`, add the blocks you want there:

```toml
[[sources]]
id = "alphabet-investor"
title = "Alphabet · Investor News"
type = "index"
provider = "alphabet-investor"
refresh_minutes = 15

[[sources]]
id = "amazon-investor"
title = "Amazon · Investor News"
type = "index"
provider = "amazon-investor"
refresh_minutes = 15

[[sources]]
id = "oracle-investor"
title = "Oracle · Investor News"
group = "Business & finance"
type = "index"
provider = "oracle-investor"
refresh_minutes = 15
```

Normal refreshes make one bounded GET to the public metadata route advertised by
the publisher's page widget. It keeps at most 50 entries and rejects responses
larger than 2 MiB. No accounts, API keys, browser process, article bodies, reports,
or images are required or downloaded. The reader says "Headline-only feed";
Open original opens the supplied announcement, letter PDF, or proxy page.
Publisher IDs preserve read/save/hide state when a headline or link is corrected.

The publishers currently supply local clock times without a timezone. These
adapters preserve only their stated date rather than inventing a UTC publication
time. Standard relative-age labels still use that date. Fetch health and the
newest publication date remain separate in Source health.

Together these three defaults add twelve scheduled checks per hour while the
dashboard is open, plus startup/manual refreshes. The October 11 check of the
original Alphabet/Amazon pair returned 50
entries from each source, with about 129 KiB of decoded metadata combined.
Both follow-up checks returned HTTP 304 without a response body. Decoded size
is not on-wire network usage; validators reduce repeated transfer, not the
number of checks. Alphabet's newest returned date was October 6 and Amazon's
was July 30. A healthy response does not certify that every announcement is
present in these rolling windows.

Oracle's October 13 finite production check returned 50 distinct investor
headlines, covering September 12, 2026 through June 13, 2022, in 54,584 decoded
bytes. Its second request returned HTTP 304, and the unchanged health commit
wrote zero item rows. The route and investor-news category were verified against
the publisher's page and linked widget; no page API key was used. This is a
recent-50 window, not the complete company archive or guaranteed AI-event coverage.

Broadcom's [advertised Financial News RSS](https://investors.broadcom.com/rss-feeds)
returned HTTP 403 to the production reader on October 13. It is not added as a
working default; no challenge, cookie, login or browser workaround is used. The
optional SEC preset below includes Broadcom and Oracle as an additional primary
filing path, not a replacement for every press announcement.

These are public page-widget routes, not stable RSS feeds or documented API
contracts. Empty, invalid, or changed responses report a source error and retain
cached notices. The reader does not capture while closed; the separate collection
command supports these sources but has no enabled schedule. These sources do not
establish complete AI-financial coverage.

### Optional SEC filing metadata

For primary public-company reports, add a `sec` source to your private config:

```toml
# At the top level of dashboard.local.toml, not inside a source block.
[sec]
contact = "reader@example.com" # Replace with a real address you monitor.

[[sources]]
id = "nvidia-filings"
title = "NVIDIA · Filings"
type = "sec"
cik = "0001045810"
limit = 30
refresh_minutes = 15
# Optional: the default includes all six financial-report families below.
forms = ["10-K", "10-Q", "8-K", "20-F", "40-F", "6-K"]
```

Set `[sec].contact` in the ignored `dashboard.local.toml` to a real contact email
you consent to send to the SEC in the request's User-Agent header. This works
across launches without a shell export. `SIGNAL_DASH_SEC_CONTACT` is an optional
environment override; an explicitly empty or invalid override stops SEC requests
instead of falling back. No SEC account, API key, or Gmail access is needed.
Use a dedicated contact address or forwarding alias you monitor if you prefer;
it does not need to be your personal inbox. It identifies the automated client
to SEC, rather than subscribing you to email alerts.
Do not put the contact email in the shared TOML or commit it to this repository.
Keep the private config owner-readable (`chmod 600 dashboard.local.toml`). The
contact is passed only to SEC refresh workers, not other feeds, cached items,
source-health text, or HTTP-validator state. Only its request-identity hash is cached.
Without it, this optional source reports the setup action and keeps cached filings
readable; it makes no SEC request. Other sources continue working normally.
See the SEC's [automated-access guidance](https://www.sec.gov/about/webmaster-frequently-asked-questions).

For the selected filing forms, identical duplicate accession records count once.
If copies disagree on their filing metadata, the whole refresh reports an error
and retains the last-good items, flags and HTTP validators; source order cannot
silently choose one event over another. Conflicts are checked before the output
limit is applied. A corrected later snapshot can refresh normally under the
same stable filing identity. This does not inspect filing bodies or establish
complete AI-financial coverage.

The optional [`sec-watchlist.toml`](../sec-watchlist.toml) contains NVIDIA, AMD,
Intel, Microsoft, Alphabet, Amazon, Meta, Oracle and Broadcom company identifiers. Copy desired
`[[sources]]` blocks into your private config; do not replace your other sources
or copy an existing source ID twice. The preset selects 10-K, 10-Q, and 8-K
families, including amendments, and polls metadata hourly. SEC sources remain
optional: the 38 shared defaults need no SEC contact or account setup.

Two finite October 11 checks returned 30 matching reports per company and
about 1.14 MB of decoded metadata across all seven issuers per full polling
cycle. The six issuers other than NVIDIA accounted for about 0.98 MB. Hourly
full responses for those six would total roughly 23 MB over 24 continuously
running hours at those payload sizes. This is a decoded-payload estimate, not
wire traffic or a sustained bandwidth measurement; HTTP revalidation may
avoid bodies, but those two live cycles did not test conditional responses.
No full filings, exhibits, or media were fetched.

Oracle (`0001341439`, ORCL) and Broadcom (`0001730168`, AVGO) were independently
verified from SEC/company sources on October 13 and added to the contact-free
preset. The live two-read checks returned 30 selected reports each in 158,606
and 159,933 decoded bytes. SEC did not provide reusable validators in those
samples, so the second reads downloaded the metadata again. Adding these two
at hourly cadence would add roughly 7.65 MB of decoded metadata over 24 open
hours at those sizes; this is an estimate, not wire-bandwidth or sustained-use
proof. They are not automatically enabled in an existing private config. No
filing bodies, exhibits or financial figures are downloaded or inferred.

```bash
python3 -W error::ResourceWarning -m unittest -q test_investor_sources test_filing_watchlist
# Optional live check. --filings additionally requires SIGNAL_DASH_SEC_CONTACT.
python3 -W error::ResourceWarning benchmarks/issuer_updates.py --live --revalidate
```

`cik` is a 1–10 digit SEC company identifier, not a ticker or URL. The adapter
chooses the canonical HTTPS submissions endpoint. `limit` accepts 1–100 matching
reports. `forms` selects report families; their `/A` amendments are always included.
Routine ownership forms such as 4/144 and proxy filings are excluded. All selected
8-K/6-K reports are kept, including reports with no detailed item classification,
rather than pretending a title keyword can find every relevant event.

Only one bounded submission-metadata request is made per refresh, with at most
two request permits per second across SEC workers. It does not fetch full reports,
exhibits, XBRL company-facts dumps, or older archive chunks. SEC requests reject
redirects so the contact header cannot be forwarded to another host. HTTP
revalidation, background polling, source health, and bounded history work as for
other feeds. Filing accession numbers preserve read/save state when metadata changes.

The reader says **SEC FILING**. Age says **accepted** when a timezone-aware
acceptance timestamp is supplied; otherwise it says **filed**, uses the filing
day, and explains the day-only precision. The reporting period/event date is
separate. Filing-only dates retain calendar-day ages and Today's overlapping-day
membership; they are never presented as exact midnight instants. The next
successful SEC refresh reparses returned old entries without changing their
accession IDs or read/save/hide state. Readable 8-K categories explain agreements, debt, acquisitions,
leadership, cyber incidents, and other supplied item codes. Item 2.02 remains
labeled Results of operations and appears first in a multi-category title.
Titles show up to three categories plus a remaining count; the complete reader
keeps every supplied code and explanation. Missing and unmapped categories
remain visible rather than dropping a potentially important report. The labels
follow [SEC Form 8-K](https://www.sec.gov/files/form8-k.pdf); they are metadata
hints, not extracted earnings figures, outcomes, or evidence of AI relevance.
Only SEC parser updates invalidate these HTTP snapshots; other feeds do not
need a full reload when filing labels change. Accession IDs and read/save/hide
state survive that reload. This optional source does not cover
private-company funding, all AI deals, or announcements outside SEC reporting.
The API shape is documented by the [SEC](https://www.sec.gov/search-filings/edgar-application-programming-interfaces).

### Microsoft AI model and research news

The shared catalog includes the official Microsoft AI lab's news RSS, separate
from Microsoft's company press-release feed:

```toml
[[sources]]
id = "microsoft-ai"
group = "AI labs & APIs"
title = "Microsoft AI"
type = "rss"
url = "https://microsoft.ai/feed/?post_type=new"
refresh_minutes = 15
```

Copy this block into an existing private config if wanted; it is not enabled
there automatically. The general `https://microsoft.ai/feed/` returned no posts
in the October 16 check. The news-type feed returned ten articles spanning
July 29–October 15, including the official
[MAI-Base-2 pre-training announcement](https://microsoft.ai/news/frontier-pre-training-at-microsoft-ai/).
That article describes ongoing post-training, not released weights or API
availability. The reader preserves publisher text and publication timestamps;
the feed includes both research notes and model/product news.

It uses the existing bounded RSS collector, while-open polling, retained unread
history and HTTP validators—no browser, custom scraper, paid API or extra
dependency. One live check transferred about 1.97 MB of supplied article HTML;
the immediate conditional check returned HTTP 304 with no feed body or item
rewrite. This does not promise every future check will be a 304. Without usable
validators, four full checks would be about 7.9 MB/hour at the configured
15-minute interval. Collection makes no separate article/image/video requests;
normal reader previews still load on selection. Feed windows and availability
can change, so this improves direct coverage without guaranteeing future events.

### Grok company news (free public metadata)

The optional `xai-news` source reads [the official company-news index](https://x.ai/news),
separately from Grok's API changelog. It includes model/product announcements and
company notices such as funding rounds. This is a public website read, not the
paid X API; no X account, API token or subscription is needed.

```toml
[[sources]]
id = "xai-news"
group = "AI labs & APIs"
title = "Grok · Company News"
type = "index"
provider = "xai-news"
refresh_minutes = 15
```

Add that block to an existing private configuration only if you want it enabled;
the shared catalog is not merged into private settings automatically. Collection
runs only while the dashboard is open. The first sync imports the supplied
history as unread: one October 16 check contained 87 announcements dated November
2023 through October 14, 2026. Existing sources and flags are not changed.

Each entry keeps its own headline, actual publisher day and supplied excerpt.
It is **not** a full-article reader. Collection downloads no linked article,
script, image or video. The recognized collection is bounded to 2 MiB, 500 cards,
128 levels of nesting and small title/excerpt limits; parsing can be cancelled.
A malformed or unrecognized card rejects the snapshot and preserves the last
good cache instead of silently accepting only surviving older cards. Publisher
HTML is not a stable API, so unknown site changes can still require maintenance.

All its unread entries appear in AI updates. Finance uses the existing labeled
headline hints: explicit funding titles match, but an acquisition phrased only
as “joins” may not. These hints do not verify events or guarantee full financial
coverage. Save/hide/read controls and ordinary duplicate grouping are unchanged.

One finite live pair transferred 279,869 decoded bytes on each request; the
server did not return HTTP 304. The second identical inventory caused no item
writes, but still used network bytes and parsing. At that size, four full reads
are about 1.12 MB/hour while open. Future page sizes and cache behavior can vary.

To recheck the actual HTTP/parser/cache path and compare every title, URL, date
and complete excerpt with an independent HTML inventory:

```sh
python3 benchmarks/company_news.py --live --revalidate
```

This opt-in diagnostic makes at most two metadata GETs and writes only an owned
in-memory cache. `--output` accepts a new temporary file, never a repository file
or existing report. It reads no private configuration, cache or credentials and
does not establish future continuity or native terminal performance.

### Reversible noise filters

#### Pausing without losing history

Set `paused = true` in a source block and restart. Paused sources stay available
in **Paused feeds** and **Saved**, but do not fetch at startup, on their timer,
through `r`, or through `--refresh-once`. Opening media in a cached post still
uses the normal media loader. Paused sources are excluded from Today/Unread and
their original topic, not deleted or marked read. Source health shows **PAUSED**.
Set `paused = false` and restart to return the source to its configured topic and
resume its existing refresh interval. The filter toggle does not resume fetching.

#### Balanced metadata hints

The shared company/news feeds opt into conservative curation with `curate = true`.
It can also be added to a feed's existing private configuration block; it is not
inherited from the shared catalog. Gmail and local/custom JSON inputs are not
curated. The rules use only supplied publisher categories and headlines:

- Match clear event invitations, office announcements, customer-promotion
  wording, and explicit promotional categories such as webinars or awards.
- Keep matches with technical/research, model/API release, security, or financial
  evidence. Publisher research/product-launch categories also protect an item.
- Keep unknown or ambiguous items. Short articles, missing excerpts, age,
  popularity and automatic Read state are not quality or relevance judgments.

`f` switches between **Balanced** and **All posts** using the existing reversible
filter mechanism. In All posts, a matched item's reader shows the exact category
or headline pattern under **Filter match**. Saved items bypass these hints;
explicitly hidden items remain hidden. User-set literal rules and author mutes
still take precedence. Set `curate = false` and restart to disable just these
metadata hints without disabling your other filters.

These are noise hints, not a learned relevance score or a fact check. They do
not inspect full articles, call an AI service, add network requests, rewrite
cached bodies, or change read/save/hide state. Higher recall needs reviewed
useful/unwanted examples; seeing an item or marking it Read is not feedback that
it was useful. Check false positives in All posts before adding broader rules.

#### Browse-only sources

The shared r/accelerate source uses this per-source setting:

```toml
include_in_overview = false
```

It excludes that source from **Today** and **Unread** only. The original source,
Saved, Media, Mail, topic collections and source search keep their normal scope.
The source's own unread badge still counts its unread posts. An included feed's
copy of the same story stays eligible, with its own body and flags. `f` reveals
noise-rule matches; it does not opt a browse-only source back into these queues.
No posts are deleted or marked read. Existing retention and read/save/hide state
are unchanged, so unread history can still grow until reviewed in the source.

The default is `true` for other sources. To opt back in, set it to `true` in that
source's active configuration and restart the dashboard. Existing private
configuration is not automatically merged with the shared catalog; add the
setting inside its existing r/accelerate block if desired. Source health explains
an excluded source's Today/Unread scope. Collection still runs only while open.

#### Personal author mutes and literal filters

For Reddit RSS, select a post and press `a` to open **Author filters** in the
reader pane. Use arrows or the mouse to select **Mute** or **Unmute**, then
`Enter` to apply; `Esc` or `a` returns to the reader. Selection alone changes
nothing. You can also select the Reddit source and press `a` to remove existing
mutes, even after its posts disappear from the list.

The panel previews up to three cached titles by the selected author before you
apply a rule. These are unsaved, unhidden examples, not a quality score or a
promise that unmuting bypasses other filters. Selection alone does not mark
posts read or change preferences. Titles come from compact metadata; no post
bodies, images or network requests are loaded for the preview. In short panes,
examples yield space to the selected control. Arrow/mouse navigation still
selects authors, and `Enter` still applies the chosen mute/unmute action.

Count lookups use the existing author index for only the selected author and
personal mutes (at most 101 distinct targets), not every author in retained
history. With no selectable authors, no post-count query is needed. Counts
remain exact; this bounds returned author groups, not matching post scans.

Personal mutes persist in the local dashboard cache and take effect immediately
across views and search. They apply only to that source ID and feed endpoint,
never to another subreddit or Gmail. Saved posts remain visible; read/save/hide
flags and the TOML configuration are unchanged. `f` temporarily reveals matching
posts. The panel's counts mean cached, unsaved, unhidden posts, not the number
newly removed from your current view. There is a limit of 100 personal mutes
per source. Rules configured in TOML are labeled read-only in this panel and
must be edited in TOML.

Add optional rules to a source block in `dashboard.local.toml`:

```toml
exclude_title_terms = ["[meme]", "[shitpost]"]
exclude_authors = ["example-author"]
exclude_categories = ["meme"]
```

These are case-insensitive literal rules, not AI quality scores. Title terms
match substrings; authors and categories match whole values. Reddit authors
accept `name`, `u/name`, or `/u/name`. Each field accepts up to 100 nonempty
strings of up to 128 characters. An empty array disables that rule type.

Matching posts stay in the cache without becoming read or hidden. `f` reveals
them, and the reader explains the match. Saved posts remain visible even when
filters are active; explicitly hidden posts remain hidden. Search respects the
current filter toggle. Changing configuration requires a restart.

Only conservative explicit meme/shitpost labels are excluded by default, and
only for r/accelerate. A live check on October 10 found authors on all 25 posts,
but only the subreddit category—not post flair—and zero default rule matches.
These rules cannot identify unlabeled memes. Use author/title rules for known
noise, rather than assuming category filtering covers Reddit's flair.

For one-off noise, `x` hides the selected story from the dashboard. Press `z`
to undo the last successful hide during the same session. A grouped story's
copies hidden by that action are restored together, without changing their
read/save state, content, source filters or author mutes. While reading, the
footer keeps `z Undo hide` visible while recovery is available. A later hide
replaces that one-step receipt; quitting clears it, but hidden flags themselves
persist in the local cache.
Undo does not recover older hides or recreate items removed from the cache.

### Gmail

Gmail is an intentionally read-only attention feed. Install and authenticate
the `gog` command with read-only Gmail access, then add:

```toml
[[sources]]
id = "gmail-attention"
title = "Gmail"
type = "gmail"
query = "in:inbox is:unread newer_than:14d -category:promotions -category:social -category:forums"
max_items = 20
```

The dashboard never sends, deletes, archives, or marks Gmail messages read.
Keep OAuth client files and credentials outside this repository.

### Local media

```toml
[[sources]]
id = "local-media"
title = "Local media"
type = "local"
item_title = "Video test"
video = "/absolute/path/to/video.mp4"
```

`mpv` is optional and enables video playback. `yt-dlp` is optional and enables
poster thumbnails for compatible web video links. A current `ffmpeg` enables
local-video posters (`brew install ffmpeg`); local paths and `file://localhost/`
URIs do not go through yt-dlp or download a video. The first frame is used, so
a clip starting on black can have a black poster. Missing/failed previews do
not prevent on-demand mpv playback.

Try the media controls without opening your sources or usual cache:

```sh
python3 benchmarks/embedded_media.py
```

This creates a temporary landscape/portrait/square gallery, a silent six-second
video and an intentionally missing image. It needs `ffmpeg` to generate fixtures;
video playback needs `mpv`. No network, accounts or persistent media cache are used.
Select a gallery and focus the reader: `[`/`]` changes images; `e` enlarges/fits.
The same buttons accept clicks. Circles should remain round after resizing;
failed images leave their context and navigation available. `q` closes the demo.

### Let an agent configure it

Give a coding agent this repository and the feeds you want with this prompt:

> Create or update `dashboard.local.toml`. Start from `dashboard.toml` if the
> local file does not exist; otherwise preserve its private settings and
> intentional source choices. Run `./dashboard.py --check-sources` to identify
> missing shared sources, but add only the feeds I request using short, stable
> IDs. Never write credentials, tokens, or OAuth client secrets into tracked
> files. Run the source check again and `./dashboard.py --self-test` when finished.

Use `./dashboard.py --config /path/to/config.toml` when you want a separate
configuration instead of the automatic local override.

## Controls

- Click or use `Tab`/`Shift-Tab` to move between Sources, Items, Post, and Comments
- `←`/`→` or `h`/`l`: move between panes and reader actions
- `[`/`]`: previous/next gallery image in post content; return to its preview at the top
- `e` in the post reader: expand/fit the image preview using the same cached file
- `↑`/`↓` or `j`/`k`: select or scroll within the focused pane
- `Enter`: focus an item, activate a reader action, or play video
- Mouse wheel: navigate or scroll the pane under the pointer
- `/`: filter the selected source or view; submit an empty search to clear it, or press `Esc` to cancel
- `f`: show/hide posts matched by source noise filters; saved posts stay visible
- `a`: open Reddit author filters; select with arrows, apply with `Enter`, return with `Esc`
- `i`: inspect the selected source's health; press again to return to your story
- `n`: open the next unread post below the selected one, in the list or in the reader
- `s`: toggle saved; `m`: toggle read; `x`: hide
- `c`: mark the selected post and every post above it in this list read, duplicates included. If posts arrived above since you were last at the top, it asks first and a second `c` confirms
- `M`: mark everything in this view read, after a second `M` confirms; `z`: undo the last hide, `c` or `M` this session
- `o`: open the original link; `y`: copy its complete URL
- `v` plays with the selected renderer. `V` opens the current video in a GPU window for this playback. `1`/`2`/`3` select Kitty, TCT or GPU. `t` cycles modes.
- Windows from 30 to 95 columns, including a phone terminal, show one pane at a time. Use Left/Right, `h`/`l` or Tab to navigate between sources, the list and the full-width reader. A tap or click opens a source or post, the `‹` heading goes back, and the footer labels work as buttons. The wheel scrolls the visible pane and preserves the current selection.
- `r`: full refresh (bypasses HTTP validators); `?`: full help; `q`: quit

Help is scrollable: use Up/Down or `j`/`k`, `u`/`d` to page, the wheel over
the panel, or `g`/`G` for first/last page. `?` or Escape closes it. Commands wrap
instead of being clipped in short/narrow windows; the close hint stays visible.
While Help is open, its mouse packets and keys do not execute dashboard actions.

Moving to another item marks the previous item read. Item rows use fixed status
columns: `●` unread / `·` read, `★` saved, and `▣` image / `▶` video.

Flag actions confirm only after the cache write succeeds. If a target disappears
or a release-note receipt is stale, the whole grouped action is rejected rather
than partially saved. The reader reloads affected state and shows **Item changed
or disappeared. Reselect it and retry.** A rejected automatic read does not
remove an unread search match. Existing Undo remains available after a failed hide.

Mouse and arrow packets can arrive in separate reads. The UI now keeps partial
packets across input turns, including wheel coalescing, rather than discarding
them after a 5 ms gap. Coalescing never waits for another byte. Packet state and
per-call work are each bounded to 64 bytes; an idle, incomplete packet expires
after 100 ms. Already-buffered bytes are drained first, so a busy UI turn cannot
turn an arrow prefix into an Escape quit. Late or malformed mouse release bytes
do not run the `m` shortcut; `q` or a fresh Escape sequence recovers from a broken
mouse report. Bare Escape uses one 40 ms ambiguity wait, not two.
Wheel redraws remain capped at 18 lines. Extra scroll packets stay queued for
later turns instead of losing movement when a fast burst exceeds that cap.
The decoder follows the [SGR mouse format](https://invisible-island.net/xterm/ctlseqs/ctlseqs.html)
and uses [curses nonblocking reads](https://docs.python.org/3.14/library/curses.html#curses.window.timeout).

Run the generated input probe without your feeds or usual cache:

```sh
python3 benchmarks/input_packets.py
```

It checks fragmented packets and complete-packet work, and measures Escape-to-exit
in an owned curses PTY. It does not measure native Ghostty scrolling/painting or
video FPS. `python3 -m unittest -q test_terminal_input` exercises the split-input,
bounded-state, recovery and real PTY navigation/read-state regressions.

During video playback, `Space` pauses, arrows seek, and `q` stops playback and
returns to the dashboard. Kitty video stays in the preview pane; mpv's TCT
driver takes over the terminal. `3` selects a separate GPU-rendered mpv window;
Enter or `v` starts it. This bypasses terminal frame transfer and keeps the
current post visible behind the window. Use the window's controls, or Space,
arrows and `q` in either the video window or terminal. Closing the video window
also returns to the dashboard. The dashboard waits for playback to finish;
this is not background or picture-in-picture playback. `1` returns to inline
Kitty and `2` to TCT. Kitty remains the session's initial mode.

For laggy local clips, try the GPU window before increasing terminal resolution
or adding prefetch. It uses mpv's `gpu-next` output and requests
[`hwdec=auto-safe`](https://mpv.io/manual/stable/#options-hwdec) hardware decoding
when available; unsupported codecs can still use software decoding. It does
not pass through the Kitty adapter, add a frame queue or transcode/cache the
clip. This removes the terminal-transfer bottleneck, not every possible cause
of playback lag. If the GPU player cannot start, a visible error offers `1` or
`2` to retry; no mode is changed or replayed automatically. No browser is used.

Kitty encodes video into at most **640×360 pixels**, independent of a large or
Retina-sized terminal. The terminal scales that smaller raster into the reader
pane with an aspect-preserving placement; the displayed video does not shrink
to 640×360 screen pixels. This trades fine detail for less terminal traffic.
Still-image quality is unchanged. The last two rows remain reserved for the
playback status and controls, including for tall clips.

At dispatch, large direct RGB frames use
[Kitty's lossless ZLIB transport](https://sw.kovidgoyal.net/kitty/graphics-protocol/#compression)
only when it reduces the encoded data by at least 10%. This changes neither
pixels, placement nor frame rate, and is separate from the 640×360 resolution
cap. A small sample spread across the frame avoids full compression for most
noisy clips. If a misleading sample leads to an ineffective full trial, that
playback skips further trials for one second without sleeping or delaying input.
Tiny frames and already-compressed/indirect uploads stay unchanged. Only frames
actually selected for output are compressed; discarded queued frames do no
compression work. No media is downloaded, transcoded or cached for this step.

Known input rates remain capped at 30 fps without duplicating slower clips;
unknown rates fall back to 30 fps. TCT retains its source-driven cadence and
full-terminal handoff. Kitty keeps shared-memory transport disabled. A bounded
playback PTY preserves mpv's normal keyboard controls while an adapter adds the
display placement. The player is drained independently of terminal writes:
pause/seek/quit must not wait behind a growing pixel backlog. A frame already
being sent finishes intact; only the newest complete, not-yet-started frame is
kept, replacing stale queued frames. Image chunks are never interleaved or
dropped mid-upload, following [Kitty's chunking rules](https://sw.kovidgoyal.net/kitty/graphics-protocol/#remote-client).
Startup/reconfiguration controls survive frame replacement.

After mpv closes its output (including after `q`), the relay allows 100 ms to
drain final pixels. If a slow terminal is still accepting an obsolete upload,
it finishes the current Kitty packet, then cancels that upload with the existing
image-ID-scoped cleanup, following [Kitty's cancellation rules](https://sw.kovidgoyal.net/kitty/graphics-protocol/#deleting-images).
It does not flush the rest of that frame or a queued replacement before returning
to the dashboard. A final packet that cannot finish within a further second
uses the existing visible stalled-output recovery; this is not a guarantee
about bytes already buffered by the terminal or native repaint latency.
Normal playback keeps bulk writes, frame size, cadence and controls unchanged.
No socket, thread, worker, download or persistent media cache is added.

An owned 100-KiB/s pipe regression with generated noisy video previously kept
flushing pixels for over three seconds after `q`, despite mpv exiting within
100 ms. The bounded final drain returns without completing that obsolete image.
These are protocol/controller checks, not native Ghostty smoothness, audio-sync
or memory measurements. `python3 -m unittest -q test_video_stop` also checks split
packet terminators, fast complete frames, scoped cleanup and the final deadline.

Video uses two reusable image slots rather than an anonymous image per frame.
The old frame remains available while its replacement uploads; after the new
upload is complete, an ID-scoped `d=I` deletion frees the old image's placements
and data. Slot choice happens when a frame is sent, so dropping queued frames
cannot disrupt reuse. Each playback chooses a fresh pair of nonzero IDs and
suppresses terminal replies; collisions with other clients are unlikely, not
impossible. Stop/error cleanup requests deletion of both slots within the
existing 100 ms cleanup-write deadline. No global per-frame deletion is added.

This follows [Kitty's placement/deletion rules](https://sw.kovidgoyal.net/kitty/graphics-protocol/#deleting-images)
and addresses the automatic-ID/storage behavior in
[Ghostty 1.3.1](https://github.com/ghostty-org/ghostty/blob/v1.3.1/src/terminal/kitty/graphics_exec.zig#L306-L331).
The tagged storage implementation keeps anonymous images until deletion or
quota eviction; its code default is 320 MB, not a claim about personal settings
or current process RAM. A reference accounting fixture checks the emitted
commands, not Ghostty's running heap or GPU. Native smoothness, partial-upload
recovery and terminal-specific cleanup still need native verification.

A generated one-second mpv clip produced 30 complete RGB uploads in both
versions. The output-accounting reference's peak fell from 30 images/placements
to two, with no owned slots left after the new relay returned. This measures
emitted protocol behavior, not process RAM or a native FPS gain. Before lossless
transport compression, five warm,
serial 60-frame fixtures measured median parser/handoff/hash CPU of 4.53 ms
before and 4.60 ms after per 640×360 frame. Slot rewriting copies only the
small header; the large payload remains a memoryview.

For lossless transport, five serial paired 640×360 parser/handoff/hash fixtures
cut generated grid/pattern upload bytes by about 99%/95%; incompressible RGB
stays unchanged. Moving-pattern calling-thread CPU rises from 4.58 to 8.12 ms
per frame, an explicit tradeoff rather than a claim of lower total CPU. A
two-second generated real-mpv clip delivers 60 complete uploads instead of nine
through a 3-MiB/s owned pipe in each of three paired runs, with identical pixels
and the same two-image reference storage bound. This is completed protocol
traffic, **not measured Ghostty FPS or audio sync**. The 120-frame allocation
sample retains about 47 KiB with a 3.55-MB tracked Python peak; inputs/imports,
mpv and terminal/GPU memory are outside that measurement. Native smoothness and
all-day memory behavior remain unverified.

The relay retains at most three frames: one being sent, one newest complete,
and one being assembled, each capped at 1 MiB plus bounded control/read buffers.
Short-lived assembly and compression buffers can increase peak allocation; this is not a
three-MiB process-memory cap.
This adds a few MiB of bounded buffering compared with the old streaming relay;
it retains no frame history and does not transcode or cache video on disk.
If pending terminal output makes no progress for one second, inline playback stops and
offers explicit GPU-window/TCT retry controls, without changing modes or replaying
automatically. Player shutdown drains its owned PTY for up to half a second so
a blocked writer can exit; original descriptor and terminal modes are restored.
These bounds do not make a terminal that is not consuming output responsive,
nor prove native frame rate, audio sync or terminal/GPU memory behavior.

Real mpv checks acknowledge pause/resume and fragmented seek while an owned
terminal is left unread; the saved old relay fails both cases. They also verify
stop/return, restored mouse/key modes and complete RGB uploads without base64
spilling into text. They are controlled PTY checks, not native Ghostty FPS/audio
evidence. A warm direct-parser/handoff/hash fixture measured about 1.30 to
4.75 ms CPU per full-size frame, an explicit overhead for the new control and
queue behavior. Its incremental Python allocation peak was about 3.8 MB, with
no growing frame history over 300 supplied frames. Decoder, terminal/GPU and
whole-process memory are outside that allocation measurement.

An owned-stream check of an 874×720 local clip measured about 0.63 MB per frame,
down from 2.52 MB in a smaller pane and 10.09 MB in a Retina-sized pane: about
75% and 94% fewer bytes, respectively. At 30 fps that extrapolates to about
19 MB/s instead of 76–303 MB/s. These are measured protocol byte counts, not
native Ghostty FPS, audio/video sync or a guarantee against lag. The test clip
was read-only and muted; no private feeds or cache were opened.

```sh
python3 -W error::ResourceWarning -m unittest -q test_terminal_video test_video_playback test_native_video test_video_flow test_video_images
```

Local playback checks that the configured file still exists before starting.
Missing files and nonzero player exits now show an error instead of a successful
return message. If you move a clip, update the local source's `video` path and
restart the dashboard. Local config records synchronize before the UI opens,
even with a populated cache; startup does not open or download media. Unchanged
item flags and saved/hidden history survive; a failed import keeps the last good
cache with a visible warning. Mouse reporting and the
dashboard's cursor/input modes are restored after playback, including failures.
Inline playback clears the reader's old text once before drawing video, while
preserving the source/item panes and playback controls.

Failed image/poster previews collapse their empty reserved space and show a
recovery hint, keeping the post description and existing reader actions visible.
A terminal-render failure repaints immediately without waiting for another key;
it is not repeatedly retried. Normal loading/image geometry stays unchanged.
`v` still plays a video and `r` refreshes. This does not guarantee native rendering.

Changing the selected post cancels obsolete image jobs without waiting for an
image helper to launch. Workers stop cancelled helpers before sending request
data and reap their owned processes. Quit still accounts for a launch already
in progress: [process creation itself may not obey a timeout](https://docs.python.org/3.14/library/subprocess.html#timeout-behavior).
This is not a hard shutdown-time guarantee under an OS process-creation stall.

To test local playback without your sources, credentials or usual cache:

```sh
python3 benchmarks/local_video.py
# Or use your own clip (read-only):
python3 benchmarks/local_video.py --video "/absolute/path/to/clip.mp4"
```

The first command needs optional `ffmpeg` to generate a silent 10-second test
pattern; both commands need `mpv`. Select the clip with `Tab`, then `Enter` or
`v`; `Space` pauses/resumes and `q` returns. Use `2`, then `v` to compare TCT,
or `3`, then `v` for the GPU window.
The demo uses a temporary JSON fixture and in-memory cache and removes its own
generated files on exit. Player regressions run real mpv in a controlling PTY
when mpv/ffmpeg are installed; that is not native Ghostty or audio/FPS proof.
The GPU-window control regression deliberately substitutes null video/audio:
it verifies real player controls and dashboard return, not native GPU rendering,
window focus, hardware-decoder use or smoothness on your display.

## How content works

- Dates are interpreted consistently across machine timezones. Precisely timed
  posts keep `1h`/`1d` labels; a publisher-supplied day shows calendar-day ages
  (`now`, `1d`, and so on), never an invented hourly age. Calendar days use UTC.
  Today keeps a day-only post when its dated UTC day overlaps the rolling
  24-hour window, excluding it when that whole day ends at or before the cutoff.
  Such posts can remain longer than exactly timed posts because their time is
  unknown. Exact timestamps remain inclusive at the cutoff; unknown/future dates
  retain their existing inclusion behavior. Local media remains outside Today.
  Original supplied date strings are preserved.
- Existing derived queue metadata/indexes upgrade atomically without rewriting
  original bodies, order, read/save/hide flags or last-good HTTP state. Valid
  compact summaries avoid body reads; missing or corrupt summaries are rebuilt
  from their original record. Hidden rows upgrade too, so restoration cannot
  expose obsolete projections. A legacy last-fetch date with unknown precision
  shows a full-refresh notice until a successful response restores it; it cannot
  be certified by an HTTP 304 or identical-snapshot shortcut. An unfamiliar
  reserved index/trigger definition aborts the upgrade without replacing it.
- **Today**, **Unread**, **Saved**, **Media**, and **Mail** are live views over
  source caches rather than duplicate data.
- **Source health** shows last success, last attempt, newest published post,
  fetch/cache counts, the dated-item count and oldest supplied date from the
  last fetch, active rules, errors, and the next scheduled attempt.
  `r` here retries only the selected source. Diagnostic rows cannot be read,
  saved, or hidden. Source badges are `!` failed, `~` overdue/unfetched/unknown, and
  `*` queued or updating; warning counts stay visible during image loading.
  A feed is overdue after three refresh intervals without success. An old
  publication date alone does not mean fetching failed.
  `UNKNOWN` means the recorded successful-refresh time is invalid or ahead of
  your clock. Cached content stays readable; `i` explains the warning, and `r`
  retries after you check the clock. It is not a fabricated network failure.
  The list's **Newest** column shows the latest supplied item date as `1h`,
  `300d`, and similar ages alongside fetch status. `empty` means the last
  successful response had no items; `no date` means no date was supplied.
  `unknown` means old or invalidated publication metadata needs a full refresh.
  `cache 300d` uses legacy cached history whose last fetch is unknown.
  `future` and `invalid` identify unusable date evidence rather than claiming
  a fresh publication. Repository creation and SEC acceptance/filing dates
  keep their separate meanings in the details. Day-only details explicitly say
  no time was supplied; legacy untrusted publication ages require a full refresh.
  The supplied date window describes only dated items in the last parsed
  snapshot, not complete timeline coverage or retained/saved/hidden history.
  Missing optional window metadata stays `not recorded` through HTTP 304 and
  identical-response checks until a full snapshot is parsed; `r` requests one.
  Known empty and undated snapshots show `0/0` and `0/N`, respectively.
  No stale-publication cutoff, extra polling, warning badge, or automatic source
  removal is added.
- Exact destination URLs are deduplicated across feeds after a small tracking
  allowlist is removed: `utm_*`, `fbclid`, `gclid`, `mc_cid` and `mc_eid`.
  Generic `source`, `ref`, `ref_src` and `ref_url` parameters are retained;
  they can identify different content. HTTP/HTTPS, `www`, trailing slashes,
  ordinary fragments, query order, repeated keys, raw encoding and empty
  delimiters also remain distinct. Scheme/host case, scheme-specific default
  ports and an empty HTTP path can normalize. No redirect or equivalence probes
  are made. This conservative policy may leave repeats behind unverified aliases
  rather than merge unrelated content or its read/save/hide state. Fuzzy
  headline matching is intentionally excluded. The distinction follows
  [URI comparison guidance](https://www.rfc-editor.org/rfc/rfc3986#section-6.2.3),
  not a claim that every similar-looking URL is equivalent. Tracking removal
  is an application convention. Python's parser is
  [not a URL validator](https://docs.python.org/3.14/library/urllib.parse.html#url-parsing-security);
  identity extraction rejects malformed ports, userinfo and whitespace/control
  characters, and does not use parse/re-encode to rewrite unknown query data.
  A group keeps the leading displayed post's original URL verbatim for both
  Open Original and Copy Link, never substitutes its derived duplicate key.
  Publisher release notes also need the same complete review fingerprint to
  group. Different or unknown revisions stay separate, so reading one cannot
  silently mark an unseen revision read. Identical revisions still group; real
  destination URLs and original item IDs do not change. Ordinary articles keep
  URL-based grouping. The next startup rebuilds only derived queue indexes and
  metadata, preserving original posts, source state and read/save/hide flags.
  Large histories can make preparation of the first view slower; it does not
  redownload articles. Writable disk caches repair legacy summaries on the
  existing leased writer, not the input thread. Until its first complete
  snapshot, the dashboard shows `Updating cached views… q Quit`; `q` also works
  after a buffered navigation key. Cancellation rolls back the current
  uncommitted source repair; already completed derived repairs may remain and
  the next open resumes missing work. Originals and flags are not reset.
  Schema/index setup still precedes the UI, and private-memory/query-only
  fallbacks keep their existing synchronous path.
  Summary version 2 / queue projection version 4 rebuilds old destination keys.
  Verified v1 direct-URL summaries migrate from metadata; Reddit/Techmeme rows
  recover their external destination from the cached original once. Compatible
  v2/v3 queue projections retain their date/media/filter fields and replace only
  identity metadata. Missing, unknown-version or hash-invalid summaries and
  incompatible filters take the complete repair. It streams one record at a
  time; subsequent opens do not repeat completed work.
  It cannot identify read flags incorrectly set by an older build, so it does
  not reset previously read posts wholesale.

  Duplicate groups keep every eligible member, source link and existing flag
  rule. Their aggregate metadata is built once per group, not once per arriving
  duplicate. An isolated 1,500-member fixture took about 5.4 ms of aggregation
  CPU versus 667 ms before; distinct posts and small pairs were about unchanged.
  Pair-heavy input used about 72 KiB more temporary Python allocation. These
  are generated metadata measurements, not native input-latency or process-RAM
  guarantees. That aggregation optimization itself adds no requests or caches.

  Distinct RSS GUIDs/Atom IDs keep separate cache rows, including when the title
  **and** URL are reused. Identity evidence survives narrow or separate feed
  windows; a later update does not overwrite the earlier row or automatically
  inherit its Read/Saved/Hidden flags. Positive multiple-entry evidence for a
  page also keeps the updates separate in source, Today and topic queues.
  Ordinary cross-feed article deduplication is unchanged. This is conservative
  page-scoped identity, not global Atom-ID merging across URL moves.

  Existing cache IDs and flags are retained for known publisher aliases or a
  unique exact complete-body/publication-string match. A narrow exception keeps
  the existing empty-Atom-body parser repair working. Unmatched or ambiguous
  old history stays separate rather than assigning its flags to a guessed
  publication; an extra legacy row may remain. This cannot recover content
  already overwritten by an older build or infer which previously inherited
  read/save/hide flags were originally intended.

  Opaque IDs are stored as fixed-size hashes, never opened as URLs or used to
  fetch media, following the identity role described by the
  [RSS specification](https://www.rssboard.org/rss-specification) and
  [Atom format](https://www.rfc-editor.org/rfc/rfc4287#section-4.2.6).
  Missing IDs retain the legacy URL/title policy. Existing RSS/product-feed
  snapshots revalidate on their next normal sync. The next cache open creates
  one derived metadata index; it does not rewrite originals or flags. Matching
  uses indexed, bounded metadata probes rather than an archive/body scan.
  If a refresh splits a formerly grouped page, an old pending read is rejected
  rather than marking the separated updates read. Pending controls still confirm
  only after the disk write, not when queued.

  A pending read also carries a fixed-size destination receipt, not the private
  URL or body. The writer checks the current derived key before updating any
  member; one changed member rejects the whole read group atomically. Save,
  Hide and manual Unread retain their existing semantics. Headless refreshes
  can resolve compatible v1/v2 publisher IDs without rebuilding all protected
  history; an old retained row touched by a shared-page split stays explicitly
  pending until normal startup repairs its destination key.

  In five serial pairs over a generated 8,000-post legacy cache, the one-time
  complete-view migration took about two seconds; first input was available
  after about 0.17 seconds, including about 0.15 seconds of pre-UI index setup.
  The old runtime did not perform this repair, so these are correctness costs,
  not a speedup comparison. A 500-member frozen read took about 2 ms to capture
  and 5 ms to commit, versus about 0.5/3.6 ms before the destination guard.
  That feed-flag fixture reads neither bodies nor summaries. These are generated
  warm-filesystem/reference-surface measurements, not native input-to-paint,
  private-archive, process-RAM or all-day leak guarantees.

  This protection has a storage/import cost. An October 16, 2026 generated
  4,000-entry fixture grew by about 3.1 MiB, with warm bulk-import medians of
  171 ms versus 84 ms before. The single-entry median was 0.22 ms versus 0.14 ms;
  its first statement took about 1.1 ms. These are warm-filesystem, owned-cache
  samples, not native input latency, cold-disk or process-RAM guarantees. Imports
  stay on the existing worker/writer path; unchanged snapshots still skip item
  imports.
- Images render automatically through Ghostty's Kitty graphics support. A gallery
  toolbar shows **Prev**, **1/N**, **Next** and **Expand**; click its buttons or
  use `[`/`]` in the post reader to change images. End-of-gallery buttons are dim
  and inactive rather than wrapping to a different image. Video posters have a
  **Play v** button that invokes the existing player, just like Enter or `v`.
  Left/Right always navigate panes and bottom actions, including in Comments;
  they do not advance an unseen gallery. Gallery keys are inactive outside post
  content and retain the existing bounded per-session image-choice cache.
  Short windows reduce the preview's row budget to leave room for post context;
  very short panes omit the preview instead of reserving invisible blank space.
  The default preview retains the 52-column/16-row limit. **Expand** or `e` uses
  the reader's available width/height while reserving room for context and bottom
  actions; **Fit** or `e` restores the compact preview. Enlargement resets when
  selecting a different post or switching to Comments. It reuses the same cached
  PNG: no extra request, conversion, full-resolution download or video decoding.
  Expand is dim when the compact preview already uses all available space;
  widen or heighten the terminal to enable a larger budget. Fit remains usable
  after an expanded reader is resized smaller or its preview fails.
  Images still constrain only one axis to preserve their aspect ratio. Resizing
  updates text and graphics from the same budget; scrolling clears the image
  before showing shifted text. Failed previews collapse their blank slot and
  disable Expand; gallery navigation and Play remain available when applicable.
- Video posts fetch only a poster thumbnail and play on demand.
- Remote feed/mail/provider image metadata is not permission to read local files.
  Body images, cached image fields and attachment previews require absolute
  HTTP(S) URLs without credentials, malformed ports or control characters; invalid
  candidates are skipped before they take automatic preview slots. URL parsing
  alone is not validation ([Python guidance](https://docs.python.org/3.14/library/urllib.parse.html#url-parsing-security)).
  Synthetic video posters must match a valid HTTP(S) video on that item; markup
  cannot request arbitrary poster-extraction jobs. Existing TLS, redirect,
  public-address, byte/decode and cancellation checks still apply during HTTP.
  Local media and JSON items with no `_kind` (or `local`/`json`) keep local-file
  support; all other item kinds require HTTP(S) media. HTTP(S) images always use
  HTTP, never a similarly named local file. File image URLs accept only an empty
  authority or `localhost`, not another server silently mapped onto this computer.
  Original article text is not removed or rewritten.
- RSS full-article content is used when the publisher supplies it; otherwise
  the reader shows the supplied summary. No extra article scraping is performed.
- RSS, publication-index, model-metadata, and SEC rows remain in history while
  unread by default, even after they leave the publisher's rolling window.
  Read, unsaved/unhidden rows have a 30-day/500-row limit per source. Saved and
  hidden rows also retain their complete content and flags. These protected
  backlogs have no total disk cap. Queue pages are bounded, but total process
  memory is not. Gmail remains a current
  snapshot of its configured query, not a mail archive.
- Failed sources retain their last cached items. Refreshes preserve the selected
  story when possible, rather than moving the reader to the newest post.
- Source requests run in a three-thread pool, separately from image preparation
  and comment loading. A stalled comment request cannot block feed refreshes.
- Image preparation is capped at three pending jobs (at most two active).
  Selecting a new post replaces obsolete queued work and cancels admitted image
  helpers outside its three-image interest window. Priority is the selected
  image, its immediate next/previous gallery images, then nearby posts' selected
  thumbnails until those slots are filled. Cache hits do not extend that window
  into the whole gallery. This replaces, rather than adds to, next-post prefetch;
  a gallery can take those slots instead of the next two posts. Nearby work is retained.
  Cancellation is not recorded as an image failure; returning to a cancelled
  post retries normally. Comment loading has one active request and at most
  one queued request for the latest post. Managed image/poster HTTP reads now
  run in cancellable subprocesses too; slow off-window downloads no longer
  occupy image workers until their socket timeouts. Source/comment HTTP still
  finishes or reaches its socket timeout; those readers are not changed here.
- Prepared image previews have a 1,600-pixel longest edge, preserving aspect
  ratio without upscaling small source files. Preparation and Kitty file transport
  are unchanged. Inputs over 8 MiB or 24 megapixels and
  prepared PNGs over 8 MiB are rejected; **Open original** remains available.
  Web video thumbnails use the same converter rather than first making a full-size
  PNG. yt-dlp supplies single-video metadata only, ignoring external config;
  the selected poster is fetched by the same public-address/redirect-checked
  8 MiB HTTP reader as images. No video payload is downloaded for a preview.
  Local videos instead extract their first frame with ffmpeg in the existing
  cancellable image worker. Only the local `file` protocol is admitted, with a
  five-second extraction timeout, 24-megapixel decoder limit and single-threaded
  decode/filter/encode settings. The frame is resized within the same 1,600-pixel
  edge and 8 MiB PNG limits; display rotation and non-square video pixels are
  normalized before the usual image conversion. These are helper limits, not a
  total video-read, process-memory or native terminal-rendering guarantee. See
  [FFmpeg protocol admission](https://ffmpeg.org/ffmpeg-protocols.html#Protocol-Options)
  and [decoder pixel limits](https://ffmpeg.org/ffmpeg-codecs.html#Codec-Options).
- The image file cache is capped at eight entries **and 24 MiB**, with the
  displayed preview protected from prefetch eviction. Failed conversions and
  thumbnail timeouts remove staging files without replacing a valid preview.
  These are retained-file limits, not total temporary-disk, process-RSS,
  video-decoding, or Ghostty/GPU memory limits.
  Run `python3 -m unittest -q test_image_previews` for regressions; the offline
  `benchmarks/image_previews.py --image /absolute/test-image.jpg` probe reports
  actual sips preparation time and file sizes without opening the dashboard.
- Image helper subprocesses run in dashboard-owned POSIX process groups.
  Exit checks preserve the owned PID until group cleanup and unregistration
  finish; only its worker reaps it, avoiding a recycled-PID signal race.
  Python's `os.waitid` is preferred. On 64-bit macOS
  Python 3.11/3.12, a small standard-library `ctypes` adapter calls the same
  public libSystem API; no helper polling thread, extra process or required
  Python package is added. Python exposed this API on macOS in
  [3.13](https://docs.python.org/3.14/library/os.html#os.waitid).
  `python3 -m unittest -q test_child_status test_preview_processes test_ui_lifecycle`
  checks exit codes, non-reaping ownership, cancellation and cleanup. The optional
  `benchmarks/darwin_siginfo.c` probe independently validates the SDK data layout;
  it is verification tooling, not an application build/runtime dependency.
  Quit or any UI return/error stops active helpers and their descendants;
  cleanup does not wait on the input thread for their pipes or process reaping.
  Only after a denied group signal, non-reaping confirmation checks allow a
  brief pending-to-exited transition (25 ms target, at most 25 short pauses).
  A confirmed exit is accepted; a still-live owner's original denial remains
  an error. Confirmation never retries the signal, and the ordinary signal
  path adds no delay. Scheduling can overrun the grace target.
  `python3 -m unittest -q test_exit_confirmation` covers this boundary, including
  a real unreaped child with a simulated delayed observation, not proof of
  arbitrary platform permission failures or native terminal behavior.
  Cleanup is scoped to the UI call, including caught errors, interrupts and
  partial startup. A cleanup failure does not
  skip the other owners. Image staging-directory removal stays with the final
  worker so an active preparation cannot lose its files during cancellation.
  The two image-preparation threads are non-daemon: on normal interpreter exit,
  their cancelled staging contexts finish before temporary-directory finalizers.
  This adds no input-loop join or new worker; other workers keep their default
  lifetime. Exit can still wait for owned cancellation/cleanup, and OS launch or
  reaping delays are not an instant-exit guarantee.
  `PYTHONWARNINGS=error::ResourceWarning python3 -m unittest -q test_image_shutdown test_preview_processes test_video_playback`
  also checks warnings inside subprocesses. The new staging-at-exit regressions
  deliberately do not join workers or clean their directories after UI return.
  `python3 -m unittest -q test_ui_lifecycle` checks these paths with owned
  helpers/PTY, weak references and controlled terminal-restoration failures;
  it is not a native Ghostty or hours-long memory measurement.
  Timeouts are 3 seconds for metadata dimensions, 10 for conversion and 20 for
  video metadata and managed image HTTP. Captured output is limited to 1 MiB
  stdout for metadata and 8 MiB for binary image HTTP, with 64 KiB stderr.
  Image HTTP request packets are at most 16 KiB and travel through nonblocking
  stdin, not command arguments. The stateless child uses `http_client.py`, the
  same transport behind the dashboard's `fetch_url`, without importing UI,
  database, feed or configuration modules. It retains the current
  public-address/redirect validation, verified TLS context, wire/decompressed
  byte limits and user-agent handling; no config, cache or account is opened.
  Closure prevents new helper launches; image stages recheck cancellation
  before poster fetching, conversion and publication. This does not cancel
  source/comment fetches or globally bound pages fetched internally by yt-dlp.
  Each uncached remote image uses a short-lived Python child, adding cold-start
  and transient RAM overhead; already prepared previews still use the file LRU.
  In ten paired generated-loopback reads on October 13, 2026, extracting the
  shared transport reduced median managed fetch time from 126 ms to 86 ms
  (median added child overhead: 117 ms to 80 ms). These are cold Python children
  with potentially warm OS/disk caches, not public-network, TLS-handshake,
  native image-paint, video-FPS or long-session RAM measurements.
  `python3 -m unittest -q test_http_client` checks shared policy/facade behavior
  and prevents image-child imports of UI/database/feed modules.
  `python3 benchmarks/http_startup.py --samples 10` repeats the finite owned
  loopback comparison; a runner that forbids binding explicitly skips the fixture.
  Run `python3 -m unittest -q test_preview_processes` for real child-process,
  timeout, pipe-limit, descendant and curses/PTY exit regressions.
  `python3 benchmarks/image_priority.py --navigation wheel --return-to-first`
  exercises local stalled helpers, actual sips, raw navigation and retry behavior
  without accounts/network; it measures image commands, not native Ghostty pixels.
  `python3 -m unittest -q test_image_http` adds binary/request bounds, inherited
  policy checks and real owned-loopback HTTP cancellation/navigation/quit tests.
  A runner that forbids loopback binding explicitly skips the real HTTP cases.
  `python3 benchmarks/image_http.py --navigation wheel` holds two old response
  bodies open until their clients disconnect; the selected image must finish
  without releasing them. `--blocking-baseline` instead measures the former
  noncancellable path with a controlled 1.5-second hold. These are finite
  localhost HTTP/sips/PTY checks, not public-network, TLS-handshake, native
  rendering, long-session RSS or whole-app performance guarantees.
- Automatic read-on-leave updates cached queue flags without rebuilding every
  feed view or repeatedly writing already-read items. Read-only actions retain
  cached source, Today, Saved, Media and Mail pages and their gallery choices;
  only their affected members' read metadata is refreshed. Unread pages rebuild
  because membership/representatives can change. Saved/hidden/content/filter
  changes and stale snapshots keep the normal invalidation path. Retained pages
  are recharged against the existing byte/page limits; this is not a total
  process-memory bound. Read/save/hide changes
  update counts for the affected story only. Prepared source refreshes can reuse
  badge totals by recounting the source and all its old/incoming duplicate groups;
  content still invalidates decoded pages. Cold/large refreshes and first visits
  to a filter mode retain full native recounts. Returning to a warm filter mode
  reuses aggregate badge counts, not decoded pages or bodies. Minute-clock updates first check
  an indexed date range; if no visible member crosses the 24-hour boundary,
  pages, badges and searches stay warm. A crossing refreshes only Today, not
  source, Unread, Saved, Media or Mail pages. Unchanged HTTP 304s update health
  without rebuilding queues.
  Cold and targeted badge queries return their small source/view counts in one
  aggregate result, reducing Python/SQLite handoffs while background parsers
  run. Counts remain metadata-only; no article bodies or classification state
  are packed into that result, and warm badges still avoid SQL entirely.
  Cold pages similarly return up to 64 keys in one result, guarded by a 64 KiB
  packet limit. Exact timestamps and ordering anchors survive the conversion;
  oversized keys use the complete original row path. Duplicate-member summaries
  and article bodies are not packed, and existing page/body cache limits stay
  unchanged. This trades a small idle CPU cost for fewer result handoffs under
  parser contention; it does not eliminate deep-jump or whole-controller stalls.
- Session failures are limited to 128 recent entries each for images and
  comments, with messages capped at 1,024 characters. Successful source refreshes
  remove failures for posts/images no longer present in any source. `r` clears
  the current item's failure for retry; older failures can also retry after
  eviction. Successful caches remain capped at eight images and 12 comment sets.
- Automatic RSS/index/model refreshes reuse safe `ETag` or `Last-Modified`
  validators after a successfully parsed snapshot is committed. An HTTP 304
  updates source health without downloading/parsing a body or rewriting story
  rows; read, saved, hidden, and selection state are preserved. Validators
  survive restarts in the local SQLite cache, not in configuration files.
- Full RSS and official-index responses also compare the complete selected
  records and their order with the committed snapshot. An identical selection
  updates health without preparing or importing story rows, even when the
  server sends the full page again. Changed content and manual `r` still take
  the normal import path. The response is still downloaded and parsed first;
  this saves import work, not network bytes or parsing CPU. Equality of a
  bounded index selection does not establish complete publisher coverage.
- A changed source URL, parser version, or request identity forces a full fetch.
  `r` requests full content with `Cache-Control: no-cache`; automatic polling
  also requests a full response once a cached snapshot reaches 24 hours old.
  Failed parses never replace good validators. Invalid or contradictory 304s
  receive at most one unconditional retry. Sources without usable validators
  continue fetching full responses at their configured intervals.

This is a reader, not yet a guaranteed alert service. Its separate
`--refresh-once` command can collect while the UI is closed, but no schedule or
alerts are enabled. Rolling windows can still omit posts between checks. Direct lab indexes,
official RSS, and model-repository metadata improve coverage, but do not cover
every lab, API-only release, or AI financial event. Gemini/Grok API notes and
Z.ai model notes add direct coverage for those publication channels, not all
products from those companies.

Claude Code releases are software updates. Expert blogs and claude.dev articles
are not replacements for personal X posts. The free expert RSS feeds add recent
X coverage but cannot guarantee complete timelines, replies, threads or history.
The remaining gaps are listed in [CHANGELOG.md](../CHANGELOG.md#known-gaps).

### Feed history

Collected unread stories remain available in their source view and, unless the
source is browse-only, **Unread**, for 30 days after publication, even when too
old for **Today**. After that they are marked read at the next launch or content
refresh of their source. Undated posts age from when the feed last listed them.
Saved and hidden posts are never changed. Set `unread_days` in a source block to
use another limit, or `unread_days = 0` to keep its posts unread until you read
them (an explicit `retain_unread = true` does the same).

The normal read-on-leave behavior still applies: once reviewed or expired, an unsaved/unhidden story
becomes eligible for the 30-day/500-read-row limit on a later successful content
refresh. Saved and hidden rows stay protected regardless of read state.

To prefer bounded history, add this inside an existing `rss`, `index`,
`huggingface`, or `sec` source block in your configuration:

```toml
retain_unread = false
```

That source then applies the 30-day/500-row limit to all unsaved/unhidden rows,
including recent unread ones beyond 500. Here the 30 days count from when the
feed last listed a post, not from publication. The setting must be a TOML boolean, not a quoted string.
It affects the next successfully committed content response; an HTTP 304 or
failed refresh does not prune history. It does not change the request identity
or require an extra request. Gmail and local snapshots do not support unread
history retention.

Restart older dashboard processes before using the new behavior: they can
still apply the previous pruning rules. The next launch adds a read-only-row
retention index without rewriting original content or flags. This protects only
successfully collected rows, not stories already deleted or omitted upstream.
It is not a backup or an alert service.

Retaining unread history grows disk use and metadata. Before queue paging, finite synthetic
fixtures with roughly 4 KB supplied bodies, 1,300/5,300/15,300 unread rows used
6.4/26.4/76.5 MB of SQLite disk. Loading metadata and rebuilding the views read
no article bodies. At 15,300 rows, a 20-item refresh changed 21 rows in a median
3.6–4.5 ms, while six-view rebuilds took 398–403 ms and peak traced queue/view
allocation reached about 25 MB on Python 3.13/3.14. These are warm single-source
synthetic probes, not process RSS, native latency, or a total resource cap.
The paged queues below remove that full Python-list rebuild; retention still
does not bound protected history or total resource use.

### Network use

Resource checks on October 10, 2026:

- Before conditional reuse, the seven newest sources would process about
  150 MiB of decoded payloads over 24 hours open at their default intervals
  (about 50 MiB over an eight-hour day). This is a decoded-payload estimate,
  not measured network transfer or a claim about current daily bandwidth.
- A live two-request probe of all 17 shared public sources produced six 304s:
  Techmeme, filtered HN, DeepMind, Simon's workflow feed, Pete, and Mollick.
  Across 16 successful request pairs, response-body bytes fell from 768,766
  on the first pass to 491,256 on the second (36.1% less). Reddit's second
  request returned 429 and is excluded from that comparison. Ten other
  sources still returned full content. These measurements exclude HTTP/TLS
  overhead and do not establish sustained daily savings or terminal FPS.

The two API changelogs were checked on October 11, 2026. Both returned full pages
on two successive requests without usable ETag/Last-Modified validators. Together
they supplied about 0.74 MB of decoded HTML per poll: approximately 71 MB over
24 hours open at 15-minute intervals, or 24 MB over eight hours. These figures
are decoded-payload estimates before compression, not measured wire bandwidth.
Their controlled parser timings were about 15–16 ms each; parsing runs in the
source worker, not the input loop. No images or linked documentation are fetched.

There are no new runtime dependencies or browser processes. Set longer
`refresh_minutes` values if the bandwidth/latency tradeoff suits you better.
A healthy fetch still does not prove topic completeness.

### Retained content and reader caches

Header-only reader updates reuse the active article's already-wrapped body.
Age, sender, title, filter and media-error/spacing changes no longer parse or
wrap it again. Body/reference, width and post/comments changes still rebuild;
failed body loads are not treated as reusable content. No extra body cache,
worker, dependency or content truncation is introduced.

In an October 14 five-sample generated comparison, header-update medians for
500 KB plain/HTML bodies fell from 59.72/79.10 ms to 0.12/0.23 ms. Complete
layouts and 96/180-column cell captures match. Raw wheel events that also change
the age label perform no full body formatting and preserve the archived body
and read flag. These are owned curses/fixture checks, not native Ghostty paint.
That header-only pass still left first layouts synchronous (about 62/132 ms on
those fixtures); the interactive UI now handles large bodies as described below.
Run `python3 benchmarks/reader_headers.py --terminal` and
`python3 -W error::ResourceWarning -m unittest -q test_reader_headers`.

Large cached records (at least 32 KiB) and comparably long raw bodies now use
one lazy formatting worker. The selected header appears immediately while
`Preparing full article…` is shown; navigation and quit remain available.
There is at most one active and one latest queued request. Leaving, resizing
or changing content cancels obsolete work, and stale results cannot replace the
selected body. Loading or failed preparations do not automatically mark posts
read; once content is displayed, normal read-on-leave applies. `r` retries a
failed preparation, even if the source reports unchanged content.

Disk-backed bodies are read on a separate read-only SQLite connection, closed
before parsing. [SQLite's metadata-only byte length](https://www.sqlite.org/lang_corefunc.html#octet_length)
classifies record size where available; older builds use a compatible fallback.
Private `:memory:` caches must load their body on the owner thread, then format
off-thread. Raw strings are classified by character length. Complete content is
preserved; there is no added history cache or runtime dependency. Active-body
memory still scales with document size. Very long paragraphs/tokens also use
the bounded tokenizer described below; native input-to-paint latency remains
unverified.

The generated first-open probe compares the same current renderer with and
without asynchronous preparation. On a roughly 546 KB structured article,
96/180-column header medians were about 2 ms instead of 87–88 ms. Full content
took about 119–121 ms instead of 87–88 ms: this trades some completion latency
for keeping the controls usable. Complete layout hashes and expected read flags
match, and the selected archived body is preserved.
Run `python3 benchmarks/reader_first_open.py --samples 3 --scenarios` and
`python3 -W error::ResourceWarning -m unittest -q test_reader_work test_reader_async_ui`.
These are finite owned-curses checks, not native Ghostty, live-feed or leak proof.

Long paragraphs no longer run the standard tokenizer's regex over the entire
paragraph in one call. Preparation checks cancellation between 8,192-character
scans, uses the standard tokenizer on bounded whitespace-separated batches and
preserves its Unicode/hyphen boundaries for long tokens. No content is removed,
and no extra process, worker or runtime dependency is added.

In a serial October 15 generated comparison, sending an arrow during actual
1 MiB token/hyphenated-token/paragraph wrapping reached the next owned curses
frame in median 21/9/23 ms instead of 79/110/98 ms. Quit medians were about
10–11 ms instead of 76–109 ms. All 72 controlled input cases preserved source
bodies and expected read flags and closed their workers. Complete wrapping
hashes match. Full unbroken-token wrapping improved from about 182 to 116 ms;
ordinary paragraph wrapping was about 115/117 ms; the synthetic all-hyphenated
token cost increased from about 123 to 143 ms. These are finite local timings,
not a guaranteed input budget, native graphics evidence or a long-session leak
test. Long-word output copying and other normalization/decoding steps still
scale with document size.

Run `python3 benchmarks/reader_cpu.py --samples 3 --strategy stdlib` for the
previous-tokenizer control, then
`python3 benchmarks/reader_cpu.py --samples 3 --complete --capture` for the
current path. The probe uses generated private-free inputs and actual raw keys
during CPU work, not a held worker. Samples that missed the busy interval are
reported and excluded from timing summaries. `--capture` checks complete cells
against the synchronous renderer; it does not paint native terminal graphics.
`python3 -W error::ResourceWarning -m unittest -q test_reader_tokens test_reader_cpu`
checks exact output, bounded regex work, cancellation and probe ownership without
a machine-specific millisecond CI threshold.

Off-thread article extraction and wrapping also share a cooperative CPU budget:
after about 2 ms of work, the worker pauses for 0.25 ms and rechecks cancellation.
Small synchronous layouts do not pause. This gives foreground SQLite and
navigation work a chance to run, without dropping content or adding workers.
It is not a hard latency bound, and large articles take longer to finish: a
generated 1 MiB hyphenated article took about 256 ms versus 162 ms without the
budget in a two-sample local comparison. The initial 1 ms pause was rejected
because its completion penalty was larger. A mixed-session check still showed
a slow turn of about 360 ms; this does not eliminate every source of lag.

Use `python3 benchmarks/refresh_contention.py --busy 0 1 --cooperative --reader-pressure hyphens`
to stress real formatter contention; add `--parse-pressure` instead of
`--reader-pressure` for actual RSS parsing/preparation. These continuous-pressure
fixtures are not normal reading cadence or equal-background-throughput tests.
Add `--prepare-cost` to `benchmarks/reader_cpu.py` to compare complete article
costs separately. `test_reader_fairness` checks full-output parity, worker-only
pauses, cancellation and cleanup without machine-specific timing assertions.

In the normal queued-write UI, CPU-heavy article/source preparation gives
foreground read frames priority at its existing cooperative yield points.
Each checkpoint uses one two-millisecond timed wait, then can progress even
if the read is still active; idle preparation does not wait there. The UI
never waits on this guard and releases it before terminal output/input waits.
This is cooperative scheduling, not a hard latency deadline. No workers or
caches are added; fetch schedules, write acknowledgements and content policies
remain unchanged.

Five alternating generated comparisons reduced cold Today/Unread metadata
reads under a busy large-article reader from 12.7/13.8 ms to 5.5/6.5 ms.
Idle reads were roughly unchanged. Mixed-controller stalls above 100 ms still
occur; this is not a claim that the whole dashboard is twice as fast or that
native Ghostty/video latency is solved.

For an account-free mixed-session diagnostic on macOS, run
`python3 benchmarks/session_soak.py --seconds 300 --records 5000 --trace`.
It generates a disposable archive and noisy local image fixtures, then exercises
raw keys/wheels, search, flag changes, real source commits and sips through the
controller. It samples its SQLite allocator, descriptors, threads and cache
budgets. RSS is disabled by default; `--sample-rss` explicitly enables
own-PID sampling. Child CPU is not sampled. Omit `--trace` for a separate timing comparison; tracing adds
overhead. `--output` accepts only a path inside the system temporary directory.
The controller uses the normal leased queued writer, a query-only UI connection
with zero lock-wait timeout, and no second checkpoint owner. Cleanup checks that
the writer stopped, closed its connection and drained accepted writes, then
compares final badges inside a matched committed frame.
On patched SQLite in WAL mode, the queued writer now prepares count/forecast
metadata read-only inside its write transaction. The old committed epoch remains
readable while that work runs. The candidate is neither installed nor confirmed
before commit; post-commit collection checks the live epoch and exact filter
policy before reusing it and loading source health/preferences. A failed preview
falls back to ordinary collection while the write transaction remains intact.
Failed or ambiguous commits publish no prepared state. Rollback journals and
runtimes without the existing WAL safety fix keep post-commit collection: large
rollback-mode writes may already hold an exclusive lock. No journal, durability,
source, retention, flag-acknowledgement or polling policy changes.
Failed preparation also releases exception references before the worker goes
idle; request-payload lifetimes are checked with cyclic garbage collection disabled.
`python3 -m unittest -q test_prepared_handoff` checks these boundaries.
The benchmark uses non-recording replacements, requires successful imports and
checks own-body rendering and final badge parity. Its trusted generated records
admit owned local image fixtures; real RSS file-path/URI rejection is not disabled.
Check `image_shows` before claiming a mixed-media run exercised image placement:
a short, fast-selection run can cancel preparations before any placement.
Drawing is emulated and image placement silent: it does not test native Ghostty pixels, network, video/audio,
or prove zero leaks. `--seconds` accepts up to 7200 for a two-hour controlled
run. Publication time is fixed and sample reports are retained in the process;
their cost is part of measured RSS. No private config/cache is opened.
`python3 -m unittest -q test_session_soak` checks the probe's contracts.

With `--attribute`, slow-key reports separate `snapshot_frame_enter`, explicit
`snapshot_wait`, `write_receipts` and `metadata_handoff` from draw work. Snapshot
entry measures context entrance only, not its enclosed controller work or exit.
Per-key state counters distinguish ready/missing snapshots and status refreshes
before a full draw. A status refresh is feedback, not proof that navigation or
an item action has completed. Timings remain inclusive and instrumented; compare
a separate run without `--trace` before attributing a delay to the normal app.

Add `--attribute-members` to separate member-query execution, cursor steps and
fetch calls into bounded wall/CPU samples; it implies `--attribute`. This is
opt-in per-row instrumentation with its own overhead, not normal app latency.
The report retains no SQL, parameters or article payloads. Cursor-step counts
include exhaustion; elapsed time can include GIL/OS waiting, not just SQLite
CPU. Inclusive parent/child timings must not be added together.
`python3 -m unittest -q test_member_steps` checks query/return parity, connection
restoration on failure, worker/stopped bypass and temporary cursor lifetimes.

Add `--large-body-chars 524288` to exercise the asynchronous reader with sparse
large articles, rather than the default roughly 4 KB bodies. Three early rows
per physical source receive the requested payload size; all large payloads
together are limited to 16 Mi characters before fixture creation. Complete
prefix/end markers, pending unreadability, settled job counts and worker cleanup
are checked. Reports distinguish completed/cancelled/unreadable preparations
and count verified complete large bodies. For the measured five-minute run:

```bash
python3 benchmarks/session_soak.py --seconds 300 --records 5000 --sources 8 --pace-ms 50 --large-body-chars 524288 --attribute
```

The October 15 run, before this probe used the leased queued writer, completed
1,166 reader jobs (704 completed, 462 cancelled)
with no unreadable outcomes and verified 215 complete large-body displays.
Both that run and a separate traced two-minute run closed all workers, returning
to one thread, three descriptors and zero reported SQLite allocation. This is
finite generated evidence, not an all-day leak guarantee or native/media proof.
The refresh path still produced a 340 ms worst controller turn.

Add `--attribute` to record bounded operation timings, the session's worst
key-to-draw turn, and the last 32 turns exceeding 50 ms. It covers source commits,
badge counts, queue pages, selection restoration, search, reader layout and
image cancellation. Nested timings are inclusive: do not add them together.
Only calls on the creating UI thread are attributed; background source commits
are excluded rather than charged to an unrelated active key. Page-key queries,
member loading, page sizing and selection lookup have separate spans. Input
timing starts when an adaptively generated raw packet reaches `getch`, not at
independent arrival or decode; automatic deadline-quit polling is excluded.
Each operation also records calling-thread CPU time, both in its bounded timing
window and in retained slow turns. This separates computation on that thread
from elapsed waiting/scheduling time; it does not identify the wait's cause or
measure background-thread CPU. A slow emulated draw is not, by itself, proof
that native terminal rendering is slow.
`key_thread_cpu_work` also measures the complete generated-key-to-first-draw
window, including unwrapped UI-thread work; each retained turn includes
`key_thread_cpu_ms`. This whole-window measurement is separate from the nested
operation samples, which must not be added together. A large wall/CPU gap can
indicate waiting or scheduling, but does not identify the cause. It is not
independent key-arrival, native-paint or background-thread CPU timing.
Attribution adds overhead; compare against a separate run without it. Neither
mode measures native input-to-paint latency, and attribution excludes the final
verification recount and resource cleanup.

An untraced October 14 two-hour run used 5,000 records, eight sources and 100 ms
action pacing. It completed 1,840 imports and 51,004 own-body checks, with no
recorded cache-budget violations. Warm interval RSS medians were 87.11/89.72/
86.75/78.50 MiB; the peak was 174.59 MiB. Cleanup left three descriptors, one
thread and zero SQLite allocator bytes. Instrumented key-to-draw tail median/
p95 were 6.33/37.87 ms, but the session maximum was 225.24 ms. Those outliers
remain to be attributed; this is not native latency, media FPS or proof of no leaks.

A separate October 14 two-minute attribution run completed 37 imports and 1,123
own-body checks on the same generated workload. Its worst key-to-draw turn was
143.67 ms: the source commit took 82.72 ms, before/after badge work 56.03 ms,
and drawing 2.27 ms. Of the last 32 turns over 50 ms, 28 included a source commit;
the other four were dominated by recounts. Image cancellation stayed below
1.04 ms. The matching run without attribution had a 136.86 ms maximum. These
are separate noisy diagnostic runs, not a measured speed improvement or an
explanation of the earlier two-hour maximum. Import/count work is the next
optimization target; actual terminal rendering still needs separate verification.

Complete body-only source updates now compare count-relevant metadata and flags
before/after import, reusing warm badges only when both checks agree. The check
streams one source's projection, not article JSON. Content/search/page caches
still invalidate, so the reader sees the new body. Membership changes use the
normal recount path; publisher notes that can reopen read items keep their
existing targeted before/after counts. No schema or durability setting changes.

The October 14 five-sample generated benchmark reduced badge-maintenance medians
from 30–34 ms to 7.4–7.9 ms at 5,000 records and 94–96 ms to 22.8–23.8 ms at
15,000 records. Complete archive signatures, ordering, flags and full-count
parity match before/after. Database write time is largely unchanged; this is
not a claim that all refreshes or native scrolling are lag-free. Reproduce with
`python3 benchmarks/refresh_membership.py --counts 5000 15000 --repetitions 5`.
`python3 -m unittest -q test_refresh_membership test_refresh_counts` also checks
new-body rendering through the actual controller at 96/180 emulated columns.

Source writes now use bounded SQLite VALUES batches: at most 64 rows, within
the connection's binding limit and a conservative 2 MiB text-payload estimate.
Seven power-of-two batch sizes bound cached statement/binding variants.
Oversized single articles remain intact. Order, note-revision read state and
transaction rollback are unchanged. In an October 15 five-sample generated
comparison, a 625-row commit with one continuously busy preparation thread fell
from 999 to 156 ms; quiet commits measured about 12–13 ms. Metadata checks still
stall under sustained CPU pressure, so this is not a lag-free or native-input
claim. Run `python3 benchmarks/refresh_contention.py --busy 0 1 --repetitions 5`,
then compare a separate `--legacy-writer` run without other diagnostics running.
`python3 -m unittest -q test_batched_writes` checks the bounded writer and probe.

Source fetching stays concurrent, but cache-metadata preparation now uses one
worker slot with brief cooperative pauses between complete records. Synchronous
UI callers never pause. In the subsequent generated three-sample comparison,
one busy source's draw median fell from 75 to 9 ms; all archive bytes, flags and
drawn cells match. The tradeoff is slower bulk preparation: a 625-record fixture
with three large articles took about 49→86 ms; the 20-record fixture stayed near
1.1 ms. Poll intervals and full content are unchanged. This is not a native
input-latency guarantee. Compare separate runs of the same diagnostic with and
without `--cooperative`; add `--prepare-cost` for isolated fixed-work costs.

Selection restoration now checks fresh cached rows or a short-lived selection
ticket before computing a queue rank. Tickets remain valid only when a complete
ordinary source refresh proves unchanged metadata, flags and relative ordering;
reorders, other mutations, scope/session changes and Today boundaries invalidate
them. Content pages still reload, so a stable position never means a stale body.
Cold unverified hints go directly to the existing rank lookup—no extra page probe.
There is no new persistent cache, database table, worker or runtime dependency.

In a five-sample generated comparison after actual body refreshes, selection plus
reader-ready metadata on cold stable targets fell from 17.56 to 5.68 ms at 5,000
records and from 44.18 to 6.79 ms at 15,000. Wrong-position fallbacks used the same
page-query counts as the ordinal-only control. Imports, eviction and warm priming
were outside selection timings; both strategies used identical transformations
and the final code. These are not native scrolling/paint or total-refresh timings.
Run `python3 benchmarks/selection_hint.py --strategy ordinal`, then repeat with
`--strategy hint` without other diagnostics running. Regression checks are in
`test_selection_hint.py`, including 96/180-column actual-controller body updates.

Verified body-only refreshes also preserve the alternate warmed filter mode's
badge counts. Its original cutoff stays attached, so an expired alternate Today
count is rechecked before reuse. Real flag/membership/rule changes and failed
guards still discard alternate counts. The cache remains limited to one
inactive mode. This avoids repeat full recounts after body updates; it does not
remove the first cold-mode recount or recounts after actual data changes.
In a five-sample generated probe, a warm filter-toggle pair after a body refresh
fell from 23.24/70.44 ms at 5,000/15,000 records to about 0.016 ms, with zero
instead of one full recount. Archive/count signatures match. These are badge
operation timings, not native input-to-paint or complete filter-transition time.
Run `python3 benchmarks/filter_reuse.py` and
`python3 -m unittest -q test_filter_counts` to reproduce the generated checks.

List-pane headers adapt to available columns: the source/collection name and
filter state take priority over optional scope detail. Filtered Today reads
`TODAY · 24H · ALL POSTS` where it fits. Long names
and searches use an ellipsis, with the search slash still visible. Very large
filter counts compact to a filter-state label when needed. Pane widths, theme
inheritance, filtering behavior and reader tabs are unchanged. Run
`python3 -m unittest -q test_headers` for the emulated 96/104/120/180-column checks.

HTML text, links, and images share one bounded details cache. Media discovery
collects images/links without constructing article prose or plain-text tables.
It reuses an existing complete parse when available; otherwise images and links
share a media-only parse, and reading can request the full text separately.
Both variants share the same 128-entry/4 MiB budget, not an additional cache.
Original bodies, media order and reader text are preserved. Reusable content caches
are limited by both entry count and estimated key/result bytes: 4 MiB for HTML
details, 8 MiB for wrapped articles/emails, 2 MiB for wrapped comments, and
512 KiB each for timestamp and filter metadata. Complete on-demand bodies have
a separate 8 MiB/64-entry session cache. Disk search has its own worker-owned
8 MiB/64-entry body cache and a 2 MiB/8,192-entry match cache containing
metadata/digests and booleans, not complete article bodies. Ordinary queue pages
have a 4 MiB/eight-page cache; displayed search pages have a separate
4 MiB/four-page cache. Cache overhead, complete oversized entries, duplicate
groups, compact search IDs, worker payloads, images, and SQLite storage are
outside these budgets; they are not a total process-memory limit.

Run `python3 benchmarks/media_extraction.py --repetitions 3 --pressure --capture`
for finite generated ingestion cost, complete-row and reader-cell comparisons.
Its continuous source pressure is not normal user cadence, native graphics,
equal background throughput or proof of an overall interaction-latency gain.

Cold media-only parses of at least 32 KiB also check the existing source
worker's cancellation state every 64 HTML events and before/after parsing.
Closing the dashboard can stop this work without publishing a partial result.
There are no new pauses, threads or cache keys; synchronous parsing and the
complete-text reader retain their existing behavior. Media input is fed once
to avoid repeatedly buffering a large tag. A single parser/regex call, XML
parsing and JSON serialization remain non-interruptible here. Run
`python3 -m benchmarks.source_parse_cpu --samples 2` for a finite generated
owned-terminal quit comparison; it is not a native Ghostty latency benchmark.

Oversized entries are returned complete but not retained for historical reuse.
The current reader keeps one full layout so arrows and mouse scrolling do not
reformat it repeatedly. That layout is replaced when content, width, mode, or
displayed metadata changes. No bodies are shortened, saved items evicted, or
additional requests made to enforce these memoization limits. Cached SQLite
rows are streamed rather than holding all serialized and decoded bodies at once.

A controlled October 11 probe visited 80 synthetic 136,025-character articles.
On Python 3.13.5, retained traced cache allocations fell from 41.2 MB to 10.4 MB;
SQLite load peak fell from 22.0 MB to 14.6 MB. Cold formatting medians were
15.9 ms before and 17.8 ms after, so this is not a universal speedup claim.
Resource tests check full text, memory-budget eviction, concurrency, saved
state, stale-body isolation, and scrolling of an oversized reader in curses/PTY.
The probe uses forced collection, not an hours-long session or native Ghostty
mouse/video/FPS measurements. Protected content still grows on disk, and
complete active bodies, duplicate groups, and search IDs can still grow in RAM.

### Large archives

Normal file-backed queues decode metadata in 64-record pages, rather than
building a Python dictionary for every archived row and every derived view.
SQLite handles ordering, reversible filters, exact-link grouping, and badge
counts. The shared page cache retains at most eight pages/4 MiB of estimated
metadata; an oversized page is returned complete but not cached. Media and
canonical links are derived on ingestion. Opening a reader or
running full-body search loads complete original JSON from SQLite; no linked
articles or media are downloaded for this optimization. Oversized bodies remain
complete, and the active reader does not reread them on every scroll.

Search runs in the background after submitting `/`. The reader shows Searching
until the current query finishes; it does not show results from an earlier query
under the new query heading. You can change or clear `/`, switch sources, open
help, or quit while it runs. Empty completed searches and failed/partial searches
have distinct messages. Unavailable bodies are not treated as matching recovery text.
Within a physical source, search checks every eligible supplied version before
merging matching versions, so a term in a secondary version remains findable
and its own body remains attached. Combined views search their displayed
representative, as before. Hidden/filtered rows stay excluded except for the
existing saved-item filter exception.

One parsing worker and one latest queued job are kept. Disk archives use a
worker-owned read-only SQLite connection, with each cursor closed before parsing;
connections are never shared across threads. Private `:memory:` caches instead
send small body batches from their owning thread. At most two batches are queued,
each targeting 512 KiB/64 items, plus the batch being parsed. A byte target may
be exceeded by one complete oversized article; content is never truncated.
The UI's batch pump targets four milliseconds, not a hard disk-I/O deadline.
This follows [Python's SQLite thread-ownership rules](https://docs.python.org/3/library/sqlite3.html#sqlite3.connect)
without enabling cross-thread access to the main connection.
File-backed scans fetch at most 256 group keys per metadata batch. Completed
searches retain 64-bit row IDs (eight bytes per result), plus matching member
IDs for source duplicates, not a dictionary/body for every match. Only displayed
result pages are decoded, with a four-page/4 MiB estimated cache. These limits
do not bound a large duplicate group, all result IDs, or a complete active body.

The first full-body query still reads and parses the archive once, but that
work no longer blocks the input loop. Read-on-leave and hiding reuse completed
matches; saving restarts search because it can change filter eligibility.
Content, query/source, and filter changes invalidate relevant results.
Minute ticks restart only Today searches, not unchanged source/Unread searches;
health-only refreshes do not restart search. A locked/unreadable disk archive fails once
instead of waiting for a timeout on every retained row. Closing the session
cancels search, clears its rows/match cache, and releases worker-owned handles.
No search index, browser, network request, or runtime dependency was added.

A separate finite search probe used 2,400 synthetic articles with 99.6 MB of
complete logical bodies on Python 3.14.8. The synchronous query blocked its
caller for 0.88 s. The background version completed in 0.89 s, submitted in
1.6 ms, and allowed 52 input-loop pulses (median 1.0 ms; maximum 9.1 ms).
Both found a unique marker at the complete final article's tail. This measures
the search controller with warm local files, not native Ghostty latency, cold
disk, process memory, or sustained user experience. Controlled curses/PTY tests
also exercise clearing search, help, and quitting during a deliberately slow
parser, and reject obsolete query/source results.

Existing caches gain eight queue-projection columns in addition to the two
derived-summary columns, with three derived indexes. Migration streams missing
projections once per configured source; subsequent launches reuse them. Original
`data`, read/save/hide flags, ordering, and timestamps stay unchanged. Refreshes
commit original content and projections together. Older writers invalidate
changed projections so the next launch rebuilds them instead of showing a
stale body. Restart older processes before adopting this version. First launch
with an older large cache can take longer during migration; paging is not a
total RAM/disk cap or proof of zero leaks. The private `:memory:` path retains
the existing list/batched-search behavior.

The earlier on-demand-body phase's October 11 synthetic probe used eight feeds and 2,400 complete
articles (93.5 MB of logical body content). On Python 3.14.8, warm startup
retained traced allocations fell from 99.1 MB to 4.0 MB. With allocation tracing
enabled, startup fell from 12.9 s to 0.20 s and median queue rebuilds from 8.08 s
to 0.11 s. After 120 full-content reader checks, retained allocations were
12.6 MB instead of 103.5 MB. An initial derived-summary rebuild took 5.3 s in
that traced probe. These are synthetic Python measurements with tracing
overhead, not process RSS, cold-disk timings, native Ghostty latency, or video
FPS. The original user database, mail, and credentials were not accessed.

### Paging measurements

The October 11 paging probe retained 1,300/5,300/15,300 unread records with
roughly 4 KB supplied bodies and 15 successful 20-item refreshes after 90 days.
Original-row hashes, complete old bodies, and flags were preserved; queue/count
operations read zero article bodies. These are finite warm-file synthetic
checks, not process RSS, native latency, cold-disk results, or leak proofs.

At 15,300 records on Python 3.13.5/3.14.8:

- Peak traced queue/view allocation fell from 25.3 MB to 0.294 MB.
- The former six-list rebuild took 417–493 ms. The paged path replaces those
  lists with native counts (98–101 ms when uncached) and only requested pages:
  first source page 1.5–1.7 ms, first Unread page 28–38 ms, deep pages 37–45 ms.
  Count and page timings are separate, not a claim of a 1.5 ms full startup.
- Read-and-next medians were 30–34 ms; observed maxima were 45/79 ms on
  Python 3.14/3.13. Changing a flag recounts only its story group, not the archive.
- A background title query matching every record completed in 2.7–3.0 seconds;
  search-controller updates took at most 0.58 ms. Result IDs used 122,400 bytes.
- The 20-item refresh still changed 21 rows and took a median 4.3–4.5 ms.
  The largest database used 79.5 MB; derived indexes accounted for 1.70 MB on
  the Python 3.14 SQLite build. This is not a total disk cap.

A separate 28-source/15,300-record Python 3.14 probe used 0.324 MB peak traced
queue/view allocation. Source pages took 3–5 ms, combined Unread pages 40–51 ms,
read-and-next a median 40 ms (maximum 55 ms), and uncached counts 137 ms. Search
completed in 3.4 seconds with controller updates below 0.54 ms. Full recounts,
deep OFFSET jumps, and refresh selection-ordinal lookup still scale with history.
Paging reduces decoded metadata and repeated rebuilding, not all archive work.

Reproduce without user configuration, accounts, network, or media:

```bash
python3 -W error::ResourceWarning benchmarks/queue_paging.py --counts 1000 5000 15000
python3 -W error::ResourceWarning benchmarks/queue_paging.py --counts 15000 --sources 28 --repetitions 3
```

### Minute-clock measurements

The October 11 clock probe used 1,002/5,002/15,002 synthetic records across
28 sources, warm source/Unread/Today pages, and five idle clock updates. At
15,002 records, idle clock-and-page work fell from 167.706/165.088 ms to
0.042/0.044 ms on Python 3.14.8/3.13.5. Idle updates now issue one indexed date
check, zero aggregate queries, zero page queries and zero decoded records.
An actual boundary crossing took 2.315/2.154 ms in this fixture, with one
Today-only aggregate and one Today page reload; source and Unread pages stayed
warm. Only two dated records were in Today before that crossing, so this is not
a claim about the cost of a very large Today queue.

Query-plan checks on both runtimes confirm a bounded `items_queue_time` range
lookup rather than scanning archived source positions. Nineteen added
regressions cover inclusive dates and rollback, saved filter exceptions,
duplicate membership/badges, lazy counts, flags spanning clock updates,
stable completed/pending searches, own bodies, and cache accounting. Complete
original JSON and flags stayed unchanged in the probes; queue operations read
no bodies. These are finite warm-file measurements, not native input latency,
process RSS, video FPS, cold-disk results or proof of zero long-session leaks.
Initial full counts, deep jumps and large Today recounts remain separate costs.

```bash
python3 -W error::ResourceWarning benchmarks/queue_clock.py --counts 1000 5000 15000 --sources 28
python3 -W error::ResourceWarning -m unittest -q test_queue_clock test_queue_search
```

### Badge recount measurements

All source and combined-view badges now share one compact metadata projection
in one SQL statement. Source rules dispatch by source identity and keep their
original title/author/category priority. Filters run once per eligible member,
not repeatedly for each badge. The [SQLite materialization fence](https://www.sqlite.org/lang_with.html#materialization_hints)
is limited to counts; indexed page and story-restricted flag queries retain
their scope. No original JSON, supplied bodies, flags or publication dates change.

The October 11 controlled probe compared identical generated archives with
1,000/5,000/15,000 configured posts across 28 sources, cross-source duplicates,
partial flags and saved filter exceptions. At 15,000 posts, normal-filter
recounts fell from 96–97 ms to 59 ms on Python 3.14/3.13. With three title,
two author and two category rules on every source, they fell from 682–728 ms to
71–72 ms. Showing filtered items was also checked; all count and archive hashes
matched the baseline, and counts decoded no item rows or supplied bodies.

Sharing the projection trades CPU work for temporary native SQLite memory:
the measured per-statement allocation peak rose from about 2.6 MB to 4.3–6.5 MB.
Those buffers were released after each recount, and native allocated bytes were
stable across 20 repeated recounts per fixture/mode. These optional allocator
counters are not process RSS, a total memory limit or proof of zero long-session
leaks. The benchmark reports null counters if its SQLite build cannot expose them.
Full recounts remain synchronous and scale with history; native input latency,
deep paging, large Today queues and sustained mixed-media use remain separate checks.

The October 14 pass reduces that temporary projection to boolean filter/Today
membership and calculates each combined story/view's absent/read/unread state
once. With four topic collections, 28 sources and 15,000 generated posts using
the richer rules, five-sample default-mode recount medians fell from 84.98 to
69.35 ms; temporary SQLite allocation fell from 6.90 to 4.99 MB. Both filter
modes preserve all badge and archive hashes, with no decoded rows or body reads.
These are warm-file, finite measurements, not native input latency or RSS.

Repeated `f` toggles retain only one inactive-mode count snapshot. Membership-changing imports,
read/save/hide changes and rule changes discard that snapshot; health-only updates
do not. Body-only refreshes can retain it after complete membership/order checks.
Restoring counts after the cutoff moves rechecks Today, including dates
that crossed while their posts were filtered out. Page/search invalidation is
unchanged. A finite October 13 warm, fixed-clock, 15,000-record/28-source probe
measured badge work at 74.87 ms before and 0.06 ms after; total work through an
emulated draw fell from 133.39 to 56.63 ms. Count and archive hashes matched.
This is not native Ghostty latency, cold-mode or long-session memory evidence.
Run `python3 -W error::ResourceWarning -m unittest -q test_filter_counts` for
invalidation, bounded reuse, Today/retry, own-body and cleanup regressions.

```bash
python3 -W error::ResourceWarning benchmarks/queue_counts.py --counts 1000 5000 15000 --sources 28
python3 -W error::ResourceWarning benchmarks/queue_counts.py --counts 1000 5000 15000 --sources 28 --topics
python3 -W error::ResourceWarning -m unittest -q test_queue_counts
```

### Cursor traversal measurements

Search metadata batches now continue from their last ordering key rather than
discarding earlier rows with another OFFSET. Adjacent queue pages also use
forward/backward cursors while their neighboring page is cached; arbitrary
jumps retain the existing offset path. The cursor restriction applies only to
the displayed candidate, not the earlier-member lookup, so a later duplicate
cannot become a second representative. Null/zero/negative dates, source rank,
position and row-id ties retain their original order. This follows SQLite's
[scrolling-window guidance](https://www.sqlite.org/rowvalue.html#scrolling_window_queries).

Two edge keys are retained only for each cached page, included in estimated
page cost and cleared on eviction, flags/filters/content changes and close.
Today boundaries clear Today edges only. Search still closes each metadata
cursor before parsing complete supplied bodies; cancellation, matching-member
selection and thread-owned connections remain unchanged. No new index,
projection, archive retention rule, runtime dependency or provider was added.

The October 11 sequential before/after probe used identical generated archives
of 1,000/5,000/15,000 posts across 28 sources and the default eight-page cache.
At 15,000 posts (3,730 visible unread story groups after filters/partial flags),
32 deep forward/backward page moves fell from 2.130–2.138 s to 1.445–1.458 s
across Python 3.13/3.14. Metadata search fell from 1.498–1.511 s to
1.059–1.106 s; main-controller pulses stayed below 0.17 ms in those runs.
Navigation/result signatures, complete selected bodies and original-row hashes
matched. Measured metadata navigation/search read no supplied bodies; separate
body checks remained complete. Estimated peak page retention was about 3.2 MB.

These are finite warm-file measurements, not native Ghostty input latency or
process RSS. Individual page loads still reached roughly 90 ms, the first page
and arbitrary jumps still scan/sort history, and cursor traversal does not make
all search work constant-time. Large Today queues, full recounts, native
graphics/video and long mixed-media sessions remain separate checks.

```bash
python3 -W error::ResourceWarning benchmarks/queue_traversal.py --counts 1000 5000 15000 --sources 28
python3 -W error::ResourceWarning -m unittest -q test_queue_traversal
```

### Combined queue query sharing and attribution

Deduplicated combined queues share a compact, statement-scoped SQLite key
projection. Predecessor checks reuse eligible keys instead of repeating source
joins and filters. Physical sources, raw views and targeted search-result
lookups retain their indexed, non-materialized path. Ordering, cursor boundaries,
filters, flags and complete bodies are unchanged; no schema or runtime dependency
is added.

An October 11 follow-up used five unprofiled warm samples at 1,000/5,000/15,000
generated posts across 28 sources. At 15,000 posts, first-page Unread loads fell
from 86.8–87.8 ms to 50.1–50.5 ms across Python 3.13/3.14. Adjacent-page loads
fell from 60.3–68.9 ms to 48.5–49.7 ms. Single-source loads stayed around 1.7 ms.
Thirty-two deep forward/backward moves fell from 1.461–1.466 s to 1.177–1.199 s;
metadata search fell from 1.057–1.089 s to 0.841–0.874 s. Original rows,
navigation/search results and complete selected bodies matched the prior build.

The tradeoff is statement-scoped SQL allocation: Unread selectors peaked around
2.2–2.4 MB in the largest fixture, versus 0.14–0.23 MB previously. Ten warmed
repetitions showed no retained SQLite allocation delta. These are allocator
counters, not process RSS or proof against long-session leaks. Decoded page-cache
limits remain unchanged; temporary SQL work still grows with eligible history.
Small fixtures are not uniformly faster. Native Ghostty latency/media, cold disk
and full recounts remain separate work; selection restoration is measured below.
This is not evidence that Python or terminal rendering has hit its limit.

The finite operation probe separates unprofiled timings from optional cProfile
attribution, forbids body loads in metadata operations and never uses the user's
database or network. Its draw case includes fake-cell/digest overhead, not actual
terminal output. It reports optional SQLite allocation counters separately.

```bash
python3 -W error::ResourceWarning benchmarks/queue_operations.py --counts 1000 5000 15000 --sources 28
python3 -W error::ResourceWarning benchmarks/queue_operations.py --counts 15000 --profile
```

### Restoring selection after refreshes and flag changes

Restoration now resolves one eligible story/item through its existing index,
then counts distinct eligible story groups preceding it. It no longer ranks the
whole archive twice. Target lookup and counting use one SQLite statement, so
they see the same snapshot. Canonical-story priority, raw item identity, filters,
saved exceptions, hidden/read membership, date ties and complete current bodies
retain their existing behavior. An identity-only lookup cannot promote a later
duplicate; an absent target skips the prefix scan.

Five sequential warm samples on identical generated 1,000/5,000/15,000-post
archives across 28 sources verified 384 selection cases and 54 other operation
signatures on Python 3.13/3.14. At 15,000 posts (3,730 visible Unread groups),
middle-item Unread restoration fell from 45.7–48.8 ms to 18.2–18.7 ms. First-item
restoration fell from 43.7–45.5 ms to 14.8–15.1 ms; last-item restoration from
47.8–48.9 ms to 24.3–24.5 ms. Missing-item lookup fell from about 49 ms to
0.04–0.06 ms. The separate existing operation probe, using real body references,
also verified middle restoration at 18.2–19.5 ms instead of 47.1–48.5 ms.

Temporary middle-Unread SQLite allocation fell from 3.1–3.3 MB to 0.20–0.47 MB;
ten warmed repetitions had zero retained allocation delta. No persistent cache,
schema, index or runtime dependency was added. These are finite SQL allocator
measurements, not process RSS, native Ghostty input latency or long-session leak
proof. Prefix work still grows with eligible history, and full counts/large
jumps/native media remain separate work. This specifically improves restoration,
not ordinary arrow-key or video performance.

The selection probe checks first/middle/last/missing positions, filter modes,
physical/raw sources and combined views against an independent full-window
oracle. Its raw combined case exercises SQL helpers only, not an exposed UI mode.
Measured lookups decode no metadata/bodies; separate current-body checks remain
complete. All generated archive hashes and flags remain unchanged.

```bash
python3 -W error::ResourceWarning benchmarks/queue_selection.py --counts 1000 5000 15000 --sources 28
python3 -W error::ResourceWarning -m unittest -q test_queue_selection
```

### Refreshing protected archives

Refreshing a small feed no longer loads every archived read/save/hide flag into
Python or shifts every saved/hidden row. Incoming posts take a new ordering range
before the existing history; current publisher order and older retained order
stay unchanged. SQLite conflicts preserve flags, and retention runs after the
incoming posts are updated. Snapshot sources also prune correctly when the
system clock repeats or moves backward. Bodies, summaries, ordering, and HTTP
validators commit together or roll back together.

Three indexes are built automatically on the next launch. One finds the first
ordering key; the others cover bounded unsaved/unhidden pruning and default
read-only pruning, so unread bodies are not scanned for expiry. Index
creation is a one-time startup cost and does not rewrite original JSON or flags.
In an October 11 synthetic probe with 16,000 saved/hidden posts and 20 incoming
posts, median refresh time fell from 296.5 ms to 1.5 ms. Changed rows fell from
16,041 to 21 and temporary traced Python allocations from 2.56 MB to 18 KB.
The indexed database was about 672 KB larger in that fixture. These are local warm-file
measurements, not native input latency, cold-disk results, or video FPS.

A separate 1,000-refresh probe of the previous bounded policy introduced 20 new
posts per refresh. Its database stayed at 2.34 MB after reaching the 500-item
unsaved history cap, equivalent to today's `retain_unread = false` option;
32 saved/hidden posts and their complete bodies survived. This is a finite
fixed-size fixture, not a universal disk cap. Unread, saved, and hidden rows and their bodies
can still grow without limit, and SQLite reuses freed pages rather than shrinking
the file automatically. No saved content was evicted, bodies shortened, private
cache opened, or additional network request made for this change.

### Complete RSS/Atom snapshots and unchanged-content reuse

RSS/Atom collection now reads the complete supported response, not just its first
50 entries. Publisher order, supplied bodies and existing read/save/hide flags
are preserved. A malformed structure or a response over 8 MiB/5,000 entries
fails as a whole: last-good cached posts stay readable and source health shows
the error. Valid empty feeds remain successful empty snapshots. The parser follows
the direct channel/item and feed/entry structures in the
[RSS specification](https://www.rssboard.org/rss-specification) and
[Atom specification](https://www.rfc-editor.org/rfc/rfc4287).

XML is fed in 16 KiB chunks through the standard-library
[incremental XML parser](https://docs.python.org/3.14/library/xml.etree.elementtree.html#pull-api-for-non-blocking-parsing).
Completed entry trees are removed after extraction, rather than retained for the
whole feed. The current entry and complete output still use memory; this is not
a constant-memory or total-process limit. No snapshot is returned until the
entire document, including its tail and structure, has passed validation.
The Python build must use Expat 2.6.0 or newer: older XML libraries lack the
[large-token protection](https://docs.python.org/3.12/library/xml.html#xml-vulnerabilities)
needed for safe incremental parsing. They produce an update-Python error and
retain cached posts rather than attempting the parse or returning an empty feed.

Source workers check cancellation and reuse the existing brief CPU-yield budget
during XML parsing and large XHTML serialization. Quit can stop unused parsing
before media/cache preparation. Small entries keep the fast standard serializer;
synchronous library callers add no worker clocks or sleeps. This can lengthen a
complete refresh while keeping navigation responsive. No new thread, helper,
dependency, request or poll is added. Output/identity/digest rules and existing
HTTP validators stay unchanged; this repair does not force a feed re-download.

Inline Atom XHTML content and summaries now retain their supplied paragraphs,
tables, links and image references instead of becoming empty bodies. XHTML
namespace prefixes do not change the extracted content. Invalid structured
bodies reject the whole response and keep the good cache; plain/escaped-HTML
bodies keep their existing path. External `content src` articles are not fetched.
This parser change forces one fresh RSS/Atom response after restart so previously
empty bodies can recover; read/save/hide flags remain intact. It does not add
sources, enlarge publisher windows or prove complete release coverage.

Atom HTML/XHTML headlines also display readable text rather than markup or
`Untitled`. Corrected headlines keep the previous title in an internal identity
key, preserving existing read/save/hide flags and selection without a database
migration. The normal `title` field drives readers, search and filters; this is
not a second display-title setting. The RSS parser binding refreshes once after
restart. Existing link/title identity rules, including their limitations for
linkless posts and publisher title edits, are otherwise unchanged.

Atom relative article links, HTML/XHTML links and images, and image enclosures
resolve against their inherited [`xml:base`](https://www.w3.org/TR/xmlbase/),
falling back to the feed's effective retrieval URL after redirects. Resolving
these references makes no additional article or media request. Ordinary RSS
relative-link policy is unchanged. Legacy URL/video identity keys preserve
existing read/save/hide state; this is not an Atom-ID migration or a fix for
preexisting linkless/title-edit identity collisions.

URI bases and resolved relative references are capped at 8,192 characters;
the entire snapshot shares an additional 8 MiB URI-expansion budget. Over-budget
feeds fail as a whole and retain the last complete cache. A redirected retrieval
URL crosses the worker boundary only when it is a safe ASCII HTTP(S) URL of at
most 2,048 characters. Otherwise its base is explicitly unknown: relative URLs
remain unresolved unless the publisher supplies an absolute XML base. Redirect
metadata never authorizes reuse of the original feed's HTTP validators. Parser
version 6 forces one complete revalidation at the next normal refresh (or `r`),
without changing source settings or adding polling.

HTML bodies with provably absolute references can skip the URI-rewriting tokenizer.
A conservative, bounded probe sends relative, encoded, malformed or uncertain
attributes through the full tokenizer; it does not interpret or rewrite HTML
with regular expressions. Scans retain worker cancellation/yield checks and
avoid making full-body casefold copies. Item content, identities, resource caps,
source request bindings and polling are unchanged by this optimization.

The next launch invalidates only the previous RSS parser's HTTP binding. Its
first successful refresh may import old history supplied by the publisher:
an October 11 public check returned 1,287 OpenAI and 100 DeepMind entries.
Today still uses its existing 24-hour window. Default unread protection means
this extra history can grow the archive; it is not a disk limit or proof that
every current launch has been collected.

A 64-character fingerprint of complete parsed content and order is committed
with each RSS snapshot. Identical full HTTP responses update health/validators
without rewriting item rows or rebuilding queues. XML formatting/channel clocks
do not count as reader-content changes. The request/parser identity and unread
retention policy are bound to the fingerprint. Body/order/metadata changes and
missing or invalidated cache state require a complete import. Insert/delete/body
mutation invalidates the affected source fingerprint; flag-only changes do not.
Legacy caches start without a trusted fingerprint, preserving their existing
bodies and flags.

Full responses still download and parse/hash in a background worker; a content
fingerprint does not save network bytes. HTTP 304 reuse skips parsing as before.
Changed responses and manual `r` refreshes apply history pruning; identical full
responses defer it like a 304. Use `r` to force a full refresh after changing
retention settings. This adds one source-state column and three invalidation
triggers, not a runtime dependency or persistent copy of the whole feed.

Five warm generated short-body samples on Python 3.13/3.14 measured unchanged
1,287-entry health commits at 0.38–0.44 ms, with zero item-row writes. Background
parse/hash took 22.7–24.0 ms separately. That pre-preparation build's first full
imports took 51.7–53.3 ms; at 5,000 entries they took 320–344 ms. The worker
preparation path below reduces the synchronous portion. These are finite
offline measurements, not native Ghostty latency, process RSS or leak proof.
Publisher rolling windows, pagination and unsupported content variants can
still omit announcements; closed-app collection and alerts remain separate.

```bash
python3 -W error::ResourceWarning -m unittest -q test_rss_sources
python3 -W error::ResourceWarning benchmarks/feed_snapshot.py
```

### Preparing complete imports away from the input loop

UI and headless source workers now prepare item identities, complete original
JSON, media summaries, ordering/filter projections and newest timestamps before
publishing a changed snapshot. Only immutable serialized rows cross back to the
cache writer. The UI does not reparse HTML/JSON or regenerate those projections
during its commit. Unchanged/304 responses allocate no prepared rows. SQLite
writes still use the existing owning thread and one atomic transaction, with a
batched upsert; flags changed while preparation was running are preserved.

RSS/Atom imports also carry immutable publisher-address sidecars. The cache
owner may resolve these against indexed legacy metadata, returning only bounded
identity/body-digest/publication fields. It never decodes complete article JSON
for that match. A shared-page history repair processes one metadata record at
a time and rejects a failed repair atomically instead of retrying indefinitely.
Normal TUI flag capture already has exact cache addresses and adds no metadata
or body lookup to the keyboard/input path. Re-caching an explicit current-source
cache record or body reference retains that exact address rather than resolving
its publisher ID onto a sibling record.

When a snapshot contains different records with the same publisher ID and
destination, the dashboard retains them separately instead of letting the last
one overwrite the others. Complete record fingerprints include the body,
headline, publication date, full destination (including its fragment), author,
categories and explicit preview-image evidence. Exact duplicates still share
one row. Ordinary single-ID edits keep their existing address and flags.

After an ID collision is known, later narrow snapshots match that complete
record, not an arbitrary entry with the reused ID. An old cache address and its
read/save/hide flags follow only a uniquely matched record. Unmatched historical
state stays separate; it is not guessed onto a new notice. Changed records in
an already-ambiguous ID family are conservatively retained as new versions,
which can leave extra history rather than silently copy another version's read
state. These are record versions, not proof of separate real-world events.
The known derived identity index upgrades from metadata only; unrelated or
unknown user index definitions are not replaced.

The next refresh can recover conflicting notices still supplied by the feed.
It cannot reconstruct notices already removed by the publisher. This does not
enable sources, change the refresh cadence, add crawling or introduce event
grouping/ranking. To exercise the generated collision/migration regressions:

```sh
python3 -W error::ResourceWarning -m unittest -q test_feed_collisions test_feed_identity test_shared_feed_links
```

Complete imports also finish with ready queue metadata. A known dashboard-owned
trigger now distinguishes moving the JSON body key or changing serialization
whitespace from changing its value/type or other metadata. This prevents valid
refreshed posts from disappearing from Source, Unread, Today or Saved queues.
The known old trigger upgrades transactionally; unknown definitions are not
overwritten. Cached originals, flags and user indexes are not rewritten by that
schema upgrade. Raw-only content edits still invalidate stale metadata.

A bounded check covers only the new snapshot's indexed position range. If a
trigger invalidated those rows, the same transaction restores their already
prepared metadata once per identity. It does not load article bodies, regenerate
HTML/JSON in Python, repair protected history or add archive-wide ID/flag lists.
If metadata is rejected again, the whole import rolls back rather than claiming
success with invisible posts. Empty snapshots skip the check.

The October 13 generated warm-file comparison restored 102/1,103 visible records
in the 120/1,287-record body-order fixtures (the others were intentionally hidden);
the prior build showed zero. Affected 1,287-row import medians fell from
71–72 ms to about 54 ms on Python 3.14/3.13, with 1,289 rather than 3,863 row
changes. Healthy imports there were about 48–49 ms before and after. Read/save/
hide state and worker-original JSON bytes matched. These are finite synthetic
checks, not native Ghostty latency or all-day memory measurements.

No source cap, history policy, item identity, HTTP fingerprint, body, layout,
schema or runtime dependency changed. Older raw/projected cache callers remain
supported; body references resolve on their owning thread, never in a worker.
Prepared data is short-lived and discarded with its consumed worker result;
it is not a persistent whole-feed cache. Local inputs and Gmail retain their
existing source behavior; the headless collector still excludes them.

Five sequential generated samples per build/runtime, with identical complete
row hashes and cold bounded derived caches per sample, measured 1,287-entry
HTML-rich UI imports at 21.6–21.8 ms instead of 184.8–193.7 ms. The 5,000-entry
HTML-rich case fell from 812–816 ms to about 136 ms. Background preparation
took 280–291 ms and 1.11–1.16 s respectively. Total work did not disappear:
the measured improvement is time spent in the synchronous import, not an
equivalent speedup for fetching, input-to-paint, queue recounts or video.

The tradeoff is temporary memory: in the generated 5,000-entry HTML-rich case,
retained traced Python allocations increased from about 8.4 MB for raw worker
records to 12.6–12.7 MB for prepared records/derived caches, with prepared peak
near 20.8 MB. These are traced allocations, not process RSS or a total cap.
At this measurement stage SQLite commits and refreshed counts were synchronous.
The [queued cache writer](#queued-cache-writes) now moves normal disk-reader
transactions off the input thread. The source budget below bounds completed
source bursts, not the cost of all work.
Native Ghostty input/media
and long mixed-session memory remain unverified.

```bash
python3 -W error::ResourceWarning -m unittest -q test_prepared_cache
python3 -W error::ResourceWarning benchmarks/cache_import.py
python3 -W error::ResourceWarning -m unittest -q test_metadata_commit
python3 -W error::ResourceWarning benchmarks/metadata_commit.py
```

### Bounded source refreshes and queued manual retries

The UI keeps at most three source jobs outstanding, including completed results
not yet consumed. It applies at most one source result before the next input
turn, then refills available slots even during continuous keyboard navigation.
Other due sources stay eligible; no feed, post, body or history is dropped.
Comments/images keep their separate existing worker budgets. Headless collection
retains its three-slot/deadline behavior and does not adopt the UI input budget.

Manual `r` requests use an ID-only queue when slots are full. Repeated requests
for the same source coalesce, preserve FIFO manual priority, and force a full
refresh when admitted. Pressing `r` during an active request queues one forced
follow-up instead of losing the intent. HTTP state/config is copied at admission,
so the follow-up uses the latest committed snapshot. Last-attempt/content dates
do not change while waiting. `QUEUED` and `*` explain that wait; Source health
shows whether a full retry is waiting behind the current request. `*` also marks
queued/running work as before. Local reloads remain manual-only.

Worker results discarded on close cannot be published late: publication and
close are serialized, and unconsumed payloads are released. The schedule lives
in `refresh_schedule.py`; SQLite/curses ownership and full atomic snapshots are
unchanged. An arriving source may be displayed before another finishes, and the
current selected story stays selected; use source navigation to pick an explicit
source rather than assuming worker completion order.

Five controlled samples on Python 3.13/3.14 replayed identical generated archives
through the actual UI loop, paginated SQL queues and lazy complete bodies, with
fake immediate I/O and synthesized key input. At 28 sources/120 posts each and
an injected 2 ms write delay, median maximum pulse fell from 178–197 ms to
28–29 ms. Completed imports between input turns fell from 28 to one and pending
jobs from 28 to three; all sources finished under continuous key input with
identical stored-row hashes. Without injected delay, four 1,287-post sources
fell from about 150–152 ms to 52 ms. These are controlled loop probes, not native
input-to-paint, real network/FPS, process RSS or a universal latency bound.
One large commit/recount can still block input, and more turns may cost more
total work. Native Ghostty and long-session verification remain separate.

```bash
python3 -W error::ResourceWarning -m unittest -q test_refresh_budget
python3 -W error::ResourceWarning benchmarks/refresh_burst.py
```

### Failed cache updates

Rejected imports and stale unchanged-response certificates fail per source,
instead of exiting the reader. The complete last-good rows, read/save/hide flags,
HTTP validators, and last-success dates remain unchanged. Other sources can keep
refreshing; `r` retries a source with a full response, including a retry queued
behind an active request. Automatic retry backoff also applies to failed commits.

When SQLite rejects even the error-status write, Source health explains that the
warning is held only for this session. It does not claim the error was saved.
Busy, read-only, full-storage, and I/O failures show a storage-specific recovery
hint without exposing raw database errors or item contents.

Failed read/save/hide writes report `Item state not saved`; repeat the item action
after fixing the cache. Grouped duplicate flags update in memory only after the
whole SQL transaction commits. A failed automatic mark-read does not prevent
moving to another item. This recovery assumes the cache remains readable; it
does not make a corrupt or unavailable database usable.

```bash
python3 -W error::ResourceWarning -m unittest -q test_refresh_failures
```

### Incremental badges after source refreshes

A changed prepared snapshot no longer necessarily recounts every archived
source and combined-view badge. With warm counts, the reader captures aggregate
counts for the refreshing source and the complete groups of its old/incoming
canonical links. After the existing atomic import, it applies that scope's count
difference. This includes sibling sources, removed members, retention pruning,
saved exceptions, read/hidden state, dates and media membership. Original bodies,
identity rules, source order and read/save/hide transactions are unchanged.
Decoded pages and content-dependent searches still invalidate so the reader
cannot reuse an older item's text or media after a refresh.

Cold count caches, raw/unprepared callers, changed filter/clock generations,
and dominant sources/large incoming snapshots retain a full recount. The cost
fallback uses a single full count when a source or incoming snapshot contains
at least half the current raw configured archive; it never truncates content.
Transient targeted-count failures also fall back without rejecting a valid
import or reporting an already committed source as failed. Unchanged/304 checks
continue to keep counts warm. Removing the final visible raw source member
also removes its zero-valued physical count entry, matching a full recount.

Three sequential warm-file samples on each of Python 3.14.8/3.13.5 generated
28-source archives with rich filters and a 20-record refresh. Badge maintenance
fell from 22.4–22.8 to about 3.0 ms at 5,000 records, 67.7–68.2 to 8.4–8.5 ms at
15,000, and 244.4–248.9 to 27.3–30.4 ms at 50,000. Complete original/summary,
ordering and flag hashes matched, and every resulting count matched an
independent full recount. The probe decoded no item rows or supplied bodies.
These are badge-maintenance measurements, not native input-to-paint latency,
cold-disk results, a universal speedup, or a guarantee against video lag.

The tradeoff is an ephemeral set of source link keys and aggregate counts; that
scope can grow with protected source history and heavily duplicated stories.
Twenty badge-only cycles per fixture released consumed snapshots and kept native
SQLite allocated bytes constant, with traced Python peaks about 0.11 MiB. Small
traced increases occurred at cursor-creation sites. A separate 1,001-cycle probe
showed non-monotonic retained allocations, consistent with the Python SQLite
driver's [periodic weak-cursor registry cleanup](https://github.com/python/cpython/blob/v3.14.8/Modules/_sqlite/connection.c#L1041-L1069).
This is an attribution inference, not process RSS, a total memory bound or proof
of zero all-day leaks. Full recounts, source SQL imports, deep/prefix lookups and
native Ghostty/media verification remain separate work.

```bash
python3 -W error::ResourceWarning -m unittest -q test_refresh_counts test_queue_counts
python3 -W error::ResourceWarning benchmarks/refresh_counts.py --counts 5000 15000 50000 --cycles 20
```

### Incremental badges after author mutes

Muting or unmuting one Reddit author now recounts the author's unsaved, unhidden
posts and every configured-source duplicate of their canonical links. It applies
the old/new count difference to source, topic, Today, Unread, Saved, Media and
Mail badges. Saved exceptions stay visible; original posts and read/save/hide
flags are not rewritten. Pages and content searches still invalidate so changed
filter membership or reasons cannot reuse an older preview.

Cold counts, changed policy/clock generations, unexpected intervening writes,
and duplicate scopes covering at least half the raw archive use a full recount.
A transient scoped-count error cannot reject or reapply a successfully committed
preference: stale counts/pages are discarded before recovery. The legacy path
must not interleave item/flag writes with capture/preference/publish; the normal
disk reader serializes those operations through its leased writer.
The temporary snapshot holds only policies, bound source/author values and
aggregate counts, not original bodies or an archive-wide Python link list.

Three sequential warm-file samples on each of Python 3.14.8/3.13.5 used 28-source
archives and a fixed 100-post Reddit source. Complete mute/undo processing,
including the preference commit, badges, first queue page and panel refresh,
fell from 41–42 to 8–9 ms at 5,000 records, 114–118 to 10–11 ms at 15,000, and
376–384 to 14–15 ms at 50,000. Every badge matched a full recount and complete
original-item/flag hashes matched before and after. Body reads were forbidden.
These finite generated samples do not establish native Ghostty input-to-paint
latency, cold-disk performance, live Reddit continuity or video performance.

The new derived author/story index used 3.10 MiB at 50,000 generated rows in the
SQLite build with `dbstat`; its maintenance adds work to imports and startup.
Twenty complete-action cycles released every consumed snapshot, kept pages
within the existing 8-page/4-MiB bounds and sampled native SQLite allocations
constant. Traced Python retention increased about 13–14 KiB, with peaks below
0.29 MiB; this is not a flat memory baseline or proof of zero all-day leaks.

```bash
python3 -W error::ResourceWarning -m unittest -q test_author_counts test_author_mutes test_queue_counts
python3 -W error::ResourceWarning benchmarks/author_counts.py --counts 5000 15000 50000 --cycles 20
```

### Indexed Unread and Today pages and bounded member lookups

First and adjacent Unread and Today pages use an ordered derived-metadata scan plus
an independently indexed duplicate lookup. Forward/backward cursors include
an inclusive date range, then resolve source/position/row-ID ties as before.
Deep OFFSET jumps retain a shared full-scope query; the ordered prototype was
slower there. Counts, source order, filters, saved exceptions, original records,
read/save/hide state and complete supplied bodies keep their existing semantics.

Selected canonical stories and URL-less row IDs load through separate bounded
lookups. This prevents a newly available read-order index from making a small
member request scan the entire Unread archive. The dashboard-owned index is
added transactionally on startup; unknown reserved definitions are not replaced.
No archive-wide Python item list or additional network requests are added.

On generated 29-source archives, twelve read-and-GridWindow-draw samples per
view at 50,000 records improved from 122.3 to 11.9 ms on Python 3.14.8 and from
129.2 to 13.8 ms on Python 3.13.5. Original record/flag and count hashes matched.
Separate first/adjacent key queries improved across normal and rich filters;
deep jumps are not uniformly faster and cold counts still take about 156 ms
in the largest final fixture. These are finite warm generated measurements,
not native Ghostty input latency, cold-disk results or a universal speed bound.

The added index used about 1.98 MiB at 50,000 records in the SQLite build with
`dbstat`; the older build did not provide that counter. Large fresh imports
became slower: the 1,287-record samples added about 10–13 ms of synchronous
commit work; 120-record samples added about 0.08–0.15 ms. Timestamp buckets,
large duplicate groups, imports and complete recounts remain separate costs.
Five hundred generated Unread read/reload cycles kept existing page limits,
constant sampled SQLite allocations and released all retained page references
on close. That is not process RSS or proof of zero all-day leaks.

Today uses a separate timestamp-order index, including unknown/epoch/negative
date ordering and the existing overlapping-day policy. Its complete duplicate
lookup uses the same cutoff and saved-filter exceptions as the visible scan.
An October 13 comparison against the exact previous public snapshot checked
28-source archives with rich rules, both filter modes and independent window
ranking. At 50,000 records, normal-mode page-and-emulated-draw work fell from
182.52 to 11.59 ms; showing filtered posts fell from 172.63 to 16.45 ms. First,
forward and reverse keys, rendered cells/styles, counts and archive hashes matched.
Deep OFFSET jumps still use the shared full scope and are not uniformly faster.

The new Today index used about 1.61 MiB in the incrementally populated 50,000-row
fixture. Three warm-file startup builds had a 79.36 ms median there. On separate
5,000-row fixtures, 120/1,287-record prepared commits added about 1.17/2.99 ms
with the index. These are finite local measurements, not cold-disk/native input
latency, total RAM limits, sustained-use evidence or a promise about every queue.
No new runtime dependencies, network requests or archive-wide Python list.

```bash
python3 -W error::ResourceWarning -m unittest -q test_today_paging test_unread_paging test_queue_traversal test_queue_search
python3 -W error::ResourceWarning benchmarks/today_pages.py --counts 5000 15000 50000 --repetitions 3
python3 -W error::ResourceWarning benchmarks/unread_pages.py --counts 5000 15000 50000 --repetitions 3
python3 -W error::ResourceWarning benchmarks/read_pages.py --counts 5000 15000 50000
```

## Phone page

`phone_server.py` reads the cache directly and shows Today, Unread and Saved.
`--config`, `--cache` and `--port` work as you would expect.

**One owner for writes.** Only the process holding `dashboard.sqlite3.lock` may
write. When the lock is free, the service takes it for each mark and for a feed
update every five minutes. When a dashboard is running, the service leaves the
mark as a small file in `dashboard.sqlite3.marks/`, and the dashboard applies it
through its normal write queue, usually within half a second. A file is deleted
only after its mark is committed. If the dashboard starts during a feed update,
it waits for the update to finish, at most 40 seconds.

**Top stories** are ranked by `stories.py` with local rules and no AI service.
Posts that share enough uncommon words become one story. A story ranks higher
when several sources carry it, when it is a recognised development such as a
model release, when it has many Hacker News points, or when its source seldom
posts. One source cannot fill the list. Marking a story read also marks its
other coverage read, and Undo restores exactly those posts.

**Access.** The service listens on `127.0.0.1` only. It answers requests for
`localhost` and `*.ts.net` names, refuses requests that Tailscale marks as coming
from the public internet, and accepts marks only from its own page. Anyone who
can use your Tailscale network can read the page, so do not share the computer
with other people there. Sources of type `gmail` and `local` are never loaded.
Pictures load from their publishers, as in any browser.

**Without a connection** an open page keeps working. Lists carry the text of each
post, except those over 4,000 characters, so posts still open. Marks are kept in
the phone's browser and sent, in order, when the computer answers again. The page
gives up on a request after 10 seconds and tries again every 20.

The phone's browser stores the chosen look, the last Today list, your place in
it, and any marks not sent yet. Nothing else is kept there.

**When the computer is asleep** the app still opens, from a copy of the page kept
on the phone, and shows the last Today list. This needs the HTTPS address. The
copy is refreshed a few seconds after each opening, so a new version of the page
appears the second time you open the app.

HTTPS needs a certificate, so your computer's Tailscale name is listed in a
public certificate log. The page itself stays private. To avoid the listing, use
`tailscale serve --bg --http 80 8787` instead. Tailscale still encrypts the
connection, but the app then opens only while the computer is awake.

**Techmeme posts** open the article itself. A second button opens Techmeme.

The page needs Safari 17.5 or later.

## Reddit access

As of October 10, 2026, [Reddit's official changelog](https://support.reddithelp.com/hc/en-us/articles/54353370049684-Changelog-October-8-2026)
confirms RSS support ended on November 13, 2026, and remaining public Data API access
ends in March 2027. Reddit offers no official replacement for personal RSS
reading outside communities you moderate. Devvit's moderation alternatives
require community installation; creating a Devvit app alone does not provide
a personal-reader replacement.

Comments used to load on demand from the thread's Atom feed. Without that feed,
cached posts remain readable but no new posts or comments arrive. Set
`paused = true` on Reddit sources in your own configuration to stop retries.

Optional Reddit OAuth can still load comments, but only while the account/app still has API access. It is a temporary
option, not a migration strategy:

```bash
export REDDIT_CLIENT_ID='...'
export REDDIT_CLIENT_SECRET='...'
export REDDIT_USER_AGENT='signal-dash-cli/0.1 by u/your_username'
./dashboard.py
```

Prefer direct publisher RSS/Atom feeds for dependable ongoing coverage.
Third-party Reddit bridges still depend on upstream access. A user-triggered
browser export could be explored separately, but is not implemented or verified
here and would require ongoing maintenance.

## Other inputs

Load one or more feeds without changing the configuration:

```bash
./dashboard.py --feed 'https://example.com/feed.xml'
```

Load local JSON containing `{source,title,body,url,image,video}` objects:

```bash
./dashboard.py --json items.json
```

## Queued cache writes

Normal writable disk-cache sessions now use one bounded background writer by
default; no setting is needed. `ui_writes.py` owns admission and receipts,
`cache_writer.py` owns the SQLite connection and FIFO transactions, and
`cache_jobs.py` supplies refresh/error, flag, exact-row Undo and author-filter
commands. Prepared updates stay immutable; no live UI dictionaries, body
references or connections cross into the writer. Schema setup still precedes
this owner; writable disk-cache summary repair runs on it before its first
complete snapshot. Memory/query-only fixtures retain the compatibility path.

Read/save/hide flags, Undo and author rules publish only after confirmed commits
and a matching `queue_handoff.py` read frame. Pending changes are not displayed
as saved. `q` drains accepted cache jobs, including background commits; a failed drain remains visible and
requires another quit. An unknown commit stops admission and reports an unknown
outcome, never a false success or a blind retry. A duplicated lease stays held
until the actual writer connection closes, including a final checkpoint.

Automatic reads and explicit flag/Undo/author actions share one immutable wait
slot when the writer queue is full; the controller preserves one decoded input
packet until admission catches up. A Save immediately after navigation is kept
pending, not rejected because an automatic read owns the last slot. Its exact
targets and intended value are frozen once, and `q` waits for that action too.
Conflicting actions remain rejections, failed disk writes are not replayed, and
snapshot-observation retries cannot take the wait slot's next admission turn.
This does not enlarge the writer queue or retain article bodies. It does not
silently discard navigation or mark the destination read. Background read
acknowledgements do not hide selected Open/Copy controls. A buffered item/reader
click is rejected if its view changed; source selection stays available.

The UI checks session/content/count epochs before using rows and releases each
read transaction before terminal painting, graphics, input, prompts or playback.
Read-only flag changes reuse eligible bounded metadata pages, including skipped
receipts, instead of reloading article JSON. Changed membership/policy/content
invalidates them. Targeted flag-count deltas include duplicate peers and Finance
cross-feed matches; stale clocks or failed hints fall back to a full recount.
Counts have a 1 MiB metadata budget per filter mode and cumulative read addresses a 64 KiB
budget. These bounds are not total process-memory limits.

Each committed count snapshot carries both the normal and `f` / All Posts
mode. A switch selects the certified mode locally, without queuing another
writer observation or recounting on the input thread. Both modes share the
source-filter projection and story grouping in one count query; targeted flag
deltas maintain both. Today-expiry bounds remain separate, including exact/day
ties and fractional timestamps. Expired forecasts or changed policy retain the
ordinary queued recount. Counts never authorize a different data epoch or
acknowledge a pending flag change. No worker, database connection, table or
network request is added; the second bounded count map contains no article bodies.

Three serial mixed-order comparisons over generated 15,000-record archives
reduced completed filter-key median/p95 from 15.79/259.67 ms to 2.12/5.11 ms.
The median run-wide p95 fell from 19.03 to 10.91 ms. The adaptive workload
completed 29 filter draws before versus 54 after; this is not a fixed independent
arrival-rate test. One new run still reached a 153 ms overall outlier. All runs
checked complete own-body rendering, final badge parity and worker cleanup.
These are finite generated controller timings, not native Ghostty/video,
private-archive or process-memory measurements.

Targeted regression check: `python3 -m unittest -q test_filter_modes`.

Queued refreshes can also reuse counts when a complete before/after check
proves that only article bodies or order changed. Fresh bodies and pages still
reload. Changed membership/flags, expired clocks, custom database triggers or
unavailable proofs keep the full recount. Temporary proof metadata is bounded
to 1 MiB and owned by the request, including failed or uncertain commits.

Save/Hide also check the affected stories' Today-expiry bounds instead of
recalculating the whole archive's earliest expiry every time. Removing an
earliest member, ambiguous day-only/exact ties, expired forecasts or broad
duplicate scopes retain the full calculation. A story covering at least half
the unhidden archive does not pay for two extra targeted scans. This changes
neither filters nor read/save/hide behavior, and reads no original article JSON.

In three sequential owned before/after pairs with 15,000 unrelated dated items,
median Save receipt time fell from 18.43 to 7.69 ms and Hide from 19.54 to
7.67 ms. The corresponding SQLite progress-handler counts (100-opcode blocks)
fell from 7,375/7,370 to 28/23. A 5,000-member duplicate story retained identical
SQL-work counts and roughly 32 ms receipts. Small fixtures were not consistently
faster. These instrumented temporary-cache timings are not native terminal
input-to-paint, process CPU/RSS or media measurements. Counts, expiry bounds and
complete original item/flag hashes matched independent full-query checks.

An earlier controller prototype was rejected for slower input and a missed
auto-read. The revised owned comparison uses 5,000 generated records, a
1,250-record import containing three large bodies, 16 independently timestamped
arrow/mouse packets and three shuffled synchronous/queued pairs. It timestamps
the actual GridWindow flush on both paths, not an earlier decoded lookahead.
Median packet-to-flush delay fell from 29.1 to 18.1 ms; the median per-trial worst
fell from 60.2 to 55.4 ms. All final original item/flag bytes and 16 auto-reads
matched. Total controller duration increased from 221.7 to 269.0 ms: this is a
responsiveness result, not a throughput or CPU-use improvement. One queued
trial's worst delay reached 61.6 ms; not every trial was faster.

These are finite owned SQLite/pipe/controller measurements, not native Ghostty
paint, process RSS/CPU, live-provider, video or long-session proof. Durability,
journal-version guards, complete bodies and existing source settings are
unchanged.

### Cold-page loading

Writable disk-cache sessions load cold titles, duplicate groups and selection
bookmarks on one read-only metadata thread. The UI uses the same queries,
filters, ordering and deduplication rules as before, but never starts a cold
page query while processing an arrow or mouse event. Warm pages and usable
partial prefixes stay immediate. Memory-only and synchronous library callers
keep their existing path.

While loading, the list/reader show a loading state instead of a previous
post's text or image. Arrow keys, source selection, mouse scrolling and quit
remain available. Only actually rendered content can generate an automatic
read receipt; skipped loading placeholders stay unread. An outgoing receipt
can wait for its destination's metadata so Unread does not skip the next item.

One item action can wait for unknown metadata. It applies only to the same
data epoch, source, requested position, policy and reader focus. Navigating
away cancels that unsubmitted action with feedback; it is never retargeted to
the newly selected row. A Save already submitted to the writer keeps its
original targets. `q` waits for a waiting action; another `q` cancels that
unsubmitted action and exits after accepted cache jobs finish. Read errors
are shown once per request; `r` retries without exposing raw exception details.
An already identified item's read/save/hide command can be frozen immediately
while its replacement page loads; the writer still validates the original
target/version. Reloading an unchanged body hides it until metadata matches,
but does not cancel and restart its active preparation.

Worker results contain immutable metadata and body addresses, not SQLite
handles or article bodies. Adoption requires a matching pinned read frame;
changed data, filters, search results and Today membership invalidate stale
work. The worker keeps one active and one replaceable pending request, plus
one result. The last installed visible/prefetch window can temporarily exceed
the normal page-cache byte budget for a large complete duplicate group; it is
replaced, never truncated or accumulated as another archive cache. These are
work-set bounds, not a total process-memory ceiling. The worker owns one extra
SQLite handle and a duplicated cache lease until that handle actually closes.

```sh
python3 -W error::ResourceWarning -m unittest -q test_metadata_pages test_metadata_ui
```

These checks use owned disk caches, held reads, actual controller input and
temporary PTYs elsewhere in the suite. GridWindow captures verify loading,
ready and error layouts at 96 and 180 columns; they are not native Ghostty
rendering or FPS evidence. No polling interval, source, account or service is
changed by this path.

## Verify

```bash
./dashboard.py --self-test
python3 -m unittest -v  # discovers dashboard and source-adapter regression tests
python3 dashboard.py --diagnose-input  # inspect raw scroll/click events
```

For the queued-write foundation alone: `python3 -m unittest -v test_cache_writer`.
This verifies owned database/thread contracts, not live UI integration.
For frozen commands and reader handoff contracts:
`python3 -W error::ResourceWarning -m unittest -v test_flag_writes test_queue_handoff`.
For conservative destinations, authentic legacy migration, stale grouped-read
rejection and owned-terminal body/arrow/Open/Copy behavior:
`python3 -W error::ResourceWarning -m unittest -v test_story_urls test_story_migration`.
For missing-target and rejected auto-read UI flows:
`python3 -W error::ResourceWarning -m unittest -v test_missing_flag_target`.
For all shared-writer mutation plans:
`python3 -W error::ResourceWarning -m unittest -v test_cache_jobs test_cache_writer test_queue_handoff`.
For real-controller pending/drain, read-page/count handoff and resource contracts:
`python3 -W error::ResourceWarning -m unittest -v test_ui_writes test_count_handoff`.
For targeted Save/Hide expiry, day-only ties, fallback and native-work scaling:
`python3 -W error::ResourceWarning -m unittest -v test_forecast_deltas`.
For queued source-refresh count reuse, fresh bodies, trigger fallbacks and temporary-state cleanup:
`python3 -W error::ResourceWarning -m unittest -v test_source_count_proof`.
For cross-feed model/Finance hints, counts, duplicate state and owned terminal controls:
`python3 -W error::ResourceWarning -m unittest -v test_model_sql test_model_signals test_financial_signals test_update_queues`.
