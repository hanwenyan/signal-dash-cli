# Dashboard improvement checklist

## Batched refresh publication — October 20, 2026

- [x] Collect startup, periodic and manual refresh cohorts before publishing
  source results. Retain the three-worker/global and two-job/host admission
  limits; queued sources belong to the cohort even before a slot opens.
- [x] Apply a completed cohort through one owned-writer transaction, with
  source-level savepoints and one matched count/health/content snapshot.
  Failed sources retain last-good rows; disk/receipt failures cannot acknowledge
  partial success. Preserve the existing read/save/hide acknowledgement rules.
- [x] Service source completions while idle without repainting the reader or
  replacing its status for each source. Keep cached browsing, filtering,
  selection, saving, mouse input and quitting usable while collection runs.
  Manual refresh no longer clears an already displayed image just to start.
- [x] Bound retained prepared payloads to a conservative 64 MiB estimate, with
  accounting on source workers and no body decode/copy at UI admission. An
  over-budget source gets a visible cached-content/retry error. Release the
  collecting owner after handoff, completion or exit; existing worker/write
  queues retain their separate limits. This is not a total process-RAM cap.
- [x] Add 14 regression cases for out-of-order/queued results, forced followups,
  paused sources, bounds, mixed success/304/empty/error, atomic rollback,
  count/content epochs, flags, cleanup and actual controller draw behavior at
  96 and 180 columns. Adapt progressive-arrival PTY fixtures to require batched
  publication without weakening their independent fetching/input/state checks.

Verification: the final focused 372-test run passed with ResourceWarning errors;
the corrected investor-feed PTY case also passed separately. Self-test,
compilation and diff checks passed. The generated two-source controller holds
one source open, confirms zero idle redraws for the other source's completion,
accepts navigation and a saved-state commit, then shows both final bodies in one
source snapshot without changing the selection. Owned real-curses tests also
check that an already fetched source stays out of both cache and reader until
the remaining source gates are released.

A generated 20-source/10-post cache probe reduced state publications from 20 to
one: 87.92 ms versus 24.62 ms for local write-and-snapshot work in this single
probe, with identical 220-row final caches. Prepared payloads were estimated at
1,431,400 bytes. These are synthetic subsystem timings, not live refresh times,
whole-process RAM or native Ghostty latency. The evidence directory is
`signal-dash-refresh-batch.FcqqiJ`, including measurements, the owned fixture
driver, 96/180-column draw-cell renders and the full-suite log.

The 2,710-test full run was not clean: four previously reproduced mpv/socket
failures, the existing intermittent read-on-leave assertion, and one investor
fixture waiting for an old per-source status title. That fixture now waits for
the aggregate suffix (curses can reuse the existing Refresh prefix) and passed
its isolated rerun. An earlier buffered-click warning-copy assertion was also
intermittent; the action remained blocked, and the final focused/full runs
passed that case. Native Ghostty painting and live/private feeds are unverified.
Polling configuration, source selection and headless refresh behavior are
unchanged; no commit, push, service or paid call was added.

## Source curation update — October 20, 2026

- [x] Pause the four raw X feeds in shared defaults and the active private
  configuration. Keep their cached history and Saved under Paused feeds; block
  startup, periodic, manual and headless feed refreshes without changing cadence.
- [x] Give Reddit its own collection while retaining browse-only Today/Unread
  exclusion and the existing literal/author filters.
- [x] Add opt-in, explainable Balanced metadata noise hints and reuse `f` for
  All posts. Unknown posts stay visible; technical/release/financial metadata
  protects matches, explicit user filters retain precedence, and Saved bypasses
  noise hints. There is no learned quality score, body scan or extra request.

The active private configuration opts 12 public company/news feeds into these
hints and retains six-hour refresh intervals. Against the prior public-only
audit snapshot, six of 273 last-30-day entries in those sources matched the
initial rules. These are plausible promotion/noise matches, not validated
personal relevance judgments or a full-article quality assessment.

Verification: 295 focused tests passed, including real owned-PTY filter and
paused-refresh controls, Python/native-SQL parity, protected-category/financial
cases, saved/hidden exceptions and unchanged original cache data/flags. Actual
draw cells were rendered and inspected at 96 and 180 columns; this is fixture
evidence, not native Ghostty interaction or theme validation.

The 2,693-test full run was not clean. A sidebar test still expected standalone
Reddit and was updated/rechecked. Four owned mpv/socket failures reproduce in a
public-code copy with this feature removed; the read-on-leave test is intermittent
in both versions. Those media/read-timing issues are separate and unchanged.
The earlier late-financial-hint policy decision and native validation remain
unresolved. No commit, push, background collector or paid service was added.

## Current-state index — October 18, 2026

This is a historical implementation/evidence log, not a flat backlog. Older
unchecked tasks can be superseded by later entries: topic collections and the
production serial-writer integration, for example, are now implemented. The
original phase records below remain intact; their tests and limits describe
that phase, not the latest complete worktree. This index is a documentation-only
update and does not change the dashboard or private configuration.

### Goal audit

| Goal | Implemented in current code | Still unproven or awaiting a decision |
| --- | --- | --- |
| Responsive browsing/media | Bounded media transfer and caches, background preparation, serialized confirmed writes, paged metadata; see [terminal_video.py](terminal_video.py), [image_previews.py](image_previews.py), [cache_jobs.py](cache_jobs.py) and [metadata_pages.py](metadata_pages.py). | Native Ghostty paint/gestures, FPS/audio sync and whole-process mixed-media memory are not established by owned controller or protocol tests. Native/OS probes were previously denied and have not been retried. |
| Keyboard/mouse usability | Pane/arrow/Tab navigation, conserved wheel motion, media controls and committed action receipts have owned regressions; see [test_terminal_input.py](test_terminal_input.py), [test_wheel_bursts.py](test_wheel_bursts.py) and [test_media_controls.py](test_media_controls.py). | Native behavior and subjective interaction quality still need review. Passing fixtures do not certify every terminal/device. |
| Less Reddit noise | The shared Reddit source is browse-only outside Today/Unread, with literal filters and reversible author mutes; see [source_groups.py](source_groups.py), [author_mutes.py](author_mutes.py) and [test_overview_sources.py](test_overview_sources.py). | This is not a semantic meme detector. Real useful/unwanted examples are still needed to justify stronger curation rules. |
| Useful expert/workflow information | Topic collections combine existing sources; public expert feeds and official workflow notes are supported. The shared catalog currently has 46 entries: 2 Daily brief, 23 AI labs & APIs, 10 Business & finance, 10 Workflows & ideas and 1 standalone Reddit. | Shared defaults are not proof of private activation, current endpoint availability or personal usefulness. Free X-derived feeds remain best-effort bounded windows, not complete timelines. No more sources are being added in this phase. |
| Major model/financial updates | Direct announcement/release channels, primary financial metadata and explainable cross-feed hints exist. Optional official-article reads remain capped/cached; late candidates now rotate independently of cache eviction. See [release_sources.py](release_sources.py), [financial_articles.py](financial_articles.py), [test_article_fairness.py](test_article_fairness.py) and [test_durable_finance.py](test_durable_finance.py). | No complete-coverage guarantee: rolling windows, while-closed gaps, omitted publication channels and unverified headline/article hints remain. A newly learned financial hint on a Read item currently stays out of unread-only Finance updates. |

### Current consolidation work and gates

- Publisher categories/modification dates and typed HN discussion metadata are
  retained without extra requests. They do not drive a new quality score,
  category cutoff, semantic merge or visibility rule.
- Counter-only HN changes and genuine content edits keep their own identities
  and read/save/hide state through the serial writer and restart. Eight new
  integration cases are in [test_hn_refresh.py](test_hn_refresh.py).
- Public two-snapshot and owned aggregation studies are exploratory, not a
  shipped change-label or related-coverage interface. Related groups can contain
  several developments; multiple mentions do not prove independent reporting.
- Future grouping/priority must inspect attributed eligible member evidence,
  not only the displayed representative's `_finance_match`/`_model_match`.
  Current per-member view eligibility is applied before deduplication.
- **Decision pending:** how an already-read item should resurface after its
  first financial hint is learned. The proposed choice is to preserve Read and
  show it once as **Newly classified**; marking it unread or leaving it only in
  history are alternatives. No new acknowledgement state or eligibility rule
  is implemented until that choice is resolved. Hidden intent must remain intact.
- Optional private public-feed-cache inspection and a collapsed Techmeme
  Related coverage interface also remain unapproved; neither has been enabled.

### Verification and operating boundary

The latest complete worktree run before this index passed 2,680 tests on Python
3.14.8, with 119 focused compatibility tests passing on Python 3.12.14 and
ResourceWarnings treated as errors. The CLI self-test and whitespace checks
also passed. These are local/owned checks, not native Ghostty, deployed/public
repository or real private-cache validation. The broader goal remains incomplete.

The user's agreed operating policy remains six-hour refreshes while open, no
installed background collector/alerts and no paid X API. This audit does not
inspect or modify private settings to re-establish their current contents.
History retention can still grow disk usage; bounded working caches are not a
whole-process memory or total-disk cap. No commit, push or public deployment is
made by this documentation pass.

## Phase 1: feed freshness and interaction cost

- [x] Show cached content immediately; refresh remote sources at startup.
- [x] Poll periodically while open, with per-source intervals and failure backoff.
- [x] Use a bounded source worker pool, independently from image preparation.
- [x] Preserve selected story across refresh and deduplicated representative changes.
- [x] Retain a bounded RSS history; preserve Gmail query-snapshot semantics.
- [x] Read RSS full content and Atom article links correctly.
- [x] Decode gzip feed responses while enforcing compressed and decoded size limits.
- [x] Avoid rebuilding all feed views on unchanged scroll/pane gestures.
- [x] Stop mouse-wheel coalescing when the pointer crosses into another pane.
- [x] Defer temporary-image cleanup until active image workers have finished.
- [x] Add direct announcements and expert workflow feeds to shared and local config.

Verification uses real Python/curses processes in pseudo-terminals, with
controlled network responses. It exercises cached startup, background results,
idle refresh, stable selection, refresh failure, fast quit, and scrolling cost.
This is not native Ghostty graphics or playback verification.

Controlled worker measurement: with one slow one-second task ahead of a fast
task, fast completion took 1.0051 seconds on one worker and under 0.1 ms on the
three-worker pool. This measures request isolation, not network latency or
terminal rendering FPS. A scroll regression test checks that 40 reader-arrow
events do not trigger repeated full-queue rebuilds.

Live public-feed checks fetched and parsed all seven added feeds. Mollick's
feed supplies full article content. DeepMind's feed supplies no article body,
and Pete's supplies a short summary; these remain headline/summary inputs.
Pete's newest published RSS entry was February 15, 2026, despite a successful
fetch. Do not infer current X coverage from a healthy blog feed.

Final checks: 54 tests passed on Python 3.13.5 and Homebrew Python 3.14.8 with
resource warnings enabled and none reported. Both runtimes passed `--self-test`;
`git diff --check` passed. SQLite test fixtures now explicitly close connections
instead of relying on transaction context managers to do that.

Local review steps:

1. Restart `./dashboard.py`: cached items should be readable while remote
   sources refresh, and the newly configured sources should appear.
2. Select a post, enter its reader, scroll, and press `r`: the selected story
   should remain selected when new feed items arrive; a failed source should
   retain cached content. Manual review here is still required in Ghostty.

## Phase 2: transparent filtering and source health

- [x] Add optional literal title, exact author, and exact category filters.
- [x] Retain matching posts in the cache without changing read/hidden state.
- [x] Let `f` reveal matches; saved posts bypass filtering and hidden posts do not.
- [x] Explain matches in the reader without changing image-slot geometry.
- [x] Preserve RSS/Atom author/category metadata for source-specific rules.
- [x] Expose last success, last attempt, newest publication, counts, and errors.
- [x] Add source badges and persistent warnings that survive image status updates.
- [x] Let `i` inspect the current source and return to the same story after refresh.
- [x] Let `r` in Source health retry one source; keep diagnostic rows read-only.
- [x] Keep Help/Quit and new shortcuts visible at the 96-column minimum.

The Impeccable Operate/hardening guidance informed reversible controls,
specific recovery actions, and preservation of the existing terminal layout.
No new runtime packages or AI classification calls were added.

Live Reddit RSS check: 25 posts, authors on all 25, only `r/accelerate` as a
category, and zero matches against the conservative default rules. Post flair
was not supplied. This is filter infrastructure, not evidence that unlabeled
memes have been removed. Filtering applies to raw posts before story deduplication;
the physical-source filtered count excludes saved and explicitly hidden posts.

Verification: 71 tests passed on Python 3.13.5 and Homebrew Python 3.14.8,
with resource warnings enabled and none reported. Both self-tests and
`git diff --check` passed. New tests cover config validation, metadata, saved
exceptions, database migrations, failure timestamps, quiet feeds, read-only
diagnostics, footer overflow, and real curses/PTY filter/health navigation.
Layout inspection used actual `draw()` cells rendered at 96 and 180 columns
with controlled data. These captures are emulated, not native Ghostty screenshots;
native image/video performance remains unverified. Two inspection rounds completed.

Local review steps:

1. Restart `./dashboard.py`, select a story, and press `i`: health should open
   for its source. Check last successful fetch separately from newest publication.
2. Press `r` in health: only the selected source should refresh. Press `i` again:
   the same story should be selected, even if new posts arrived meanwhile.
3. Add a known author or literal title term to your private configuration,
   restart, and toggle `f`: matched posts should reappear with an explanation.
   Saving a matching post should keep it visible when filters are active.

## Phase 3: direct model announcements and AI business news

- [x] Wire Mistral's official RSS and FT's public AI headlines/summaries.
- [x] Read Anthropic news and engineering indexes without a browser runtime.
- [x] Include featured root-level Anthropic model pages, not only `/news/` links.
- [x] Read the embedded publication archive as JSON, never execute scripts.
- [x] Wire Meta AI's initial server-rendered blog cards, with card-specific dates.
- [x] Add small public DeepSeek/Qwen model-metadata requests; no weights or inference.
- [x] Label repository creation separately from publication/release dates.
- [x] Use the existing bounded workers, startup/periodic polling, failure backoff,
  stable identities, source health, and 30-day bounded history for new source types.
- [x] Validate provider/owner/limits, same-origin links, metadata schema, and index size.
- [x] Test featured links, archive framing, date/summary isolation, parser failure,
  repository visibility, stable identity, and real curses cache/history retention.

Live verification fetched all seven additions through the dashboard's fetch/parser
code. Counts: Mistral 50, FT 25, Anthropic news 100 (bounded), engineering 25,
Meta AI 5 initial cards, DeepSeek 20, and Qwen 20. The three featured Anthropic
model announcements on the live index were present with the correct root URLs.
FT supplied summaries, not unrestricted full articles. The Meta index's newest
visible post was July 27; Meta Llama's model-metadata endpoint was even older
(April 2025) and was not added as another default source. A successful fetch
of either would not establish comprehensive current Meta release coverage.

All-day-open estimate for these seven additions: 149.5 MiB decoded payloads at
the default intervals; this is not measured network transfer and does not assume
HTTP-validator savings. No new dependencies, browser renderer, model downloads,
paid scraper, account subscription, background monitor, commit, or push.

Verification: 90 tests passed on Python 3.13.5 and Homebrew Python 3.14.8,
with resource warnings enabled and none reported. Both self-tests and
`git diff --check` passed. Actual `draw()` cells were inspected at 96 and 180
columns for repository metadata, publication excerpts, source health, and
Open/Copy controls. These are emulated captures, not native Ghostty screenshots.

Controlled untraced adapter medians: Anthropic news 13.91 ms, Meta AI 8.08 ms,
Qwen metadata 0.14 ms (20 parses of fixed public payloads). After 300 warm-up
Anthropic parses, a further 600 parses with explicit garbage collection showed
74.6–88.3 KiB retained traced Python memory across the checkpoints and a
3.51 MiB peak. The small increase tapered but did not establish a flat baseline;
this does not prove zero leaks or measure a long mixed-media dashboard session.

Local review steps:

1. Restart `./dashboard.py` and select Anthropic News or Mistral News: new
   announcements should appear after background refresh; cached items remain
   readable during a retry. Anthropic entries label excerpts/headline-only text.
2. Select Qwen or DeepSeek: the reader should say MODEL REPOSITORY, with
   repository creation explicitly distinguished from an official release date.
3. Press `i`: Source health should show successful-fetch and newest-publication
   or repository-creation times separately. `r` retries only that source.

## Phase 4: unchanged-source polling cost

- [x] Reuse safe HTTP validators only after a parsed snapshot is committed.
- [x] Bind them to the source URL, parser revision, and request identity.
- [x] Persist bounded validator metadata in SQLite, without raw response bodies.
- [x] Treat 304 as unchanged, not as an empty feed; retain story rows and flags.
- [x] Update last-success/attempt health without resetting publication times.
- [x] Keep valid empty and hidden-only snapshots eligible; reject missing caches.
- [x] Force full content on manual refresh, changed bindings, and a daily guard.
- [x] Retry contradictory/malformed 304s once without conditions, then fail safely.
- [x] Strip conditions on redirects and avoid unsafe `Vary`/`no-store` reuse.
- [x] Close HTTP error responses explicitly, including 304, 403, 429, and 500.
- [x] Migrate older caches without losing story state or existing diagnostics.
- [x] Test restart persistence and manual refresh in a real curses/PTY process.

Verification: 111 tests passed on Python 3.13.5 and Homebrew Python 3.14.8,
with resource warnings enabled and none reported. Both self-tests and
`git diff --check` passed. The HTTP tests exercise
saved/read/hidden state, stable selection, parser failures, request binding,
redirects, empty snapshots, migration, missing caches, and bounded recovery.
These tests use controlled HTTP responses and isolated caches, not user data.
Actual `draw()` cells were inspected at 96 and 180 columns for the unchanged
status, selected saved/read story, reader actions, and source health. These
are emulated captures; native Ghostty graphics/gesture claims remain unverified.

Live public verification made two sequential GETs per endpoint, with at most
three sources concurrent, using the dashboard's fetch/parser code and ephemeral
SQLite. All 17 first responses parsed successfully. Six follow-ups returned
304: Techmeme, HN, DeepMind, Simon's workflow feed, Pete, and Mollick. Ten returned
200/full content; Reddit returned 429 and was not retried again in this probe.
Across the 16 successful pairs, response-body bytes were 768,766 on the first
pass and 491,256 on the follow-up: 36.1% less. Failed requests are excluded from
the savings calculation. This measures response bodies before decompression,
not HTTP/TLS overhead, sustained daily traffic, native scrolling, or video FPS.

Local review steps:

1. Restart `./dashboard.py`: cached stories remain readable during startup
   refresh. For a source supporting validators, an unchanged check should
   update health while keeping the same selected story and saved/read state.
2. Press `r`: a full fetch is requested even when validators are cached. In
   Source health, only the selected source is refreshed.
3. Leave the app open through a configured polling interval: automatic checks
   should not clear an unchanged feed or repeatedly parse its body on a 304.
   The upstream may still choose to return full content.

## Phase 5: primary financial news and opt-in filing metadata

- [x] Add AMD's official investor RSS to shared defaults and the existing private config.
- [x] Explain headline-only feed entries instead of displaying an unexplained empty reader.
- [x] Add an optional SEC source for selected company report forms and amendments.
- [x] Keep routine ownership and proxy filings out, without filtering current reports by title.
- [x] Distinguish filing-day precision, SEC acceptance time, and reporting/event dates.
- [x] Keep read/save state tied to accession numbers, not mutable document names or titles.
- [x] Bound one metadata request per refresh; no full reports, exhibits, or older archives.
- [x] Require an explicitly supplied contact email, never infer it from Gmail or private config.
- [x] Restrict the contact header to the configured SEC endpoint, with redirects disabled.
- [x] Test cache retention, 304 recovery, malformed columns, endpoint identity, and request pacing.
- [x] Preserve the existing terminal layout and side-by-side keyboard reader actions.
- [x] Enable and verify live SEC access after the user supplies a consented contact email
  (NVIDIA verified October 11; see SEC contact setup and developer feed freshness).

AMD live refresh verification on October 11 used the current dashboard fetch/cache
code and an isolated in-memory database. Both GETs returned 200 with 7,743 decoded
bytes; all 10 headlines survived the follow-up. The feed contains an earnings-call
announcement, actual quarterly results, and acquisition announcements. It contains
no full article bodies. No SEC request was made, and no contact/account data was
used. The shared config now contains 18 remote sources; the existing private config
contains 20 including its unchanged Gmail/local-media entries.

Public investor endpoints for Broadcom, TSMC, Oracle, Meta, Alphabet, and Amazon
returned 403 in the bounded discovery probe. They were not added as failing
defaults or bypassed. These checks describe this environment, not universal
availability. The SEC adapter is metadata-only and opt-in; it is not proof of
complete financial coverage, financial-figure extraction, or private-company
funding coverage. Its official setup references are in README.md.

Verification: 135 tests passed on Python 3.13.5 and Homebrew Python 3.14.8 with
resource warnings enabled and none reported. Both self-tests and
`git diff --check` passed. New cases cover company/form validation, per-row
metadata isolation, date precision, malicious document paths, stable accession
identity, size limits, missing contact, header privacy, redirect response closure,
conditional and unconditional refreshes, and a real curses/PTY refresh failure
preserving cached/saved filings. Parser revision 2 invalidates older validators
once so changed parser output is not indefinitely retained behind a 304.

Controlled SEC parse cost: 1,000 synthetic rows, 40 selected reports, 30 returned,
130,480-byte payload. Forty untraced parses had a 0.936 ms median and 1.224 ms max.
After warm-up, traced retained memory at 200/400/600 parses was 8.1/16.5/17.2 KiB,
with a 573.1 KiB peak. The increase tapered but is not proof of zero leaks or a
long mixed-media-session measurement. No new runtime dependency was introduced.

Impeccable clarification guidance informed honest date/coverage labels, removal
of repeated company/form labels, and actionable headline-only copy. Final actual
`draw()` cell captures were inspected at 96 and 180 columns for filing content,
selected Open original, setup diagnostics, and the public AMD snapshot. SEC rows
are explicitly controlled fixtures. These are emulated captures, not native
Ghostty screenshots, gestures, image/video rendering, or FPS proof. Two batched
visual review rounds completed; no further visual-polish loop was run.

The credentials-free review ZIP uses an explicit source/evidence allowlist and
SHA-256 manifest. An isolated extraction passed the same 135 tests and self-test
on Python 3.14.8. Private configuration, contact emails, and user databases are
not included. The artifact is local, not a public deployment.

Local review steps:

1. Restart `./dashboard.py`, select AMD Investor News, and enter the reader:
   the headline-only note should appear with Open original and Copy link below.
2. In the reader, press Right to select Open original and Right again for Copy
   link; Enter activates the selected action. Left returns to content scrolling.
3. If opting into SEC, follow the private-config and contact steps in README.md.
   Without a contact, no SEC request is made and Source health names the setup
   action; with one, a live fetch still needs verification in your environment.

## Phase 6: bounded navigation work and retained memory

- [x] Cap image preparation at three pending jobs, including active and unpolled work.
- [x] Replace obsolete queued foreground jobs without cancelling active downloads.
- [x] Separate comments from source refreshes; allow one active and one latest queued comment request.
- [x] Update read flags incrementally instead of rebuilding all feed queues on navigation.
- [x] Preserve Unread dedupe representatives/order and the minute-based full view update.
- [x] Avoid rewriting already-read rows in SQLite.
- [x] Release consumed worker payloads, task arguments, and old refresh-selection snapshots.
- [x] Bound image/comment failure history and remove entries that leave all source snapshots.
- [x] Add PTY regressions for rapid images, auto-read/wheels, slow comments, and failed-image pruning.

Controlled before/after checks on October 11, Python 3.13.5:

| Check | Before | After |
| --- | --- | --- |
| 99 moves with image preparation deliberately stalled | 100 pending jobs | 3 pending jobs |
| 40 moves across a 5,000-post cached dataset | 252 full view calls; 5.363 seconds | 12 startup view calls; 0.137 seconds |
| 60 distinct comment visits with comment requests stalled | 60 pending jobs; source refresh blocked | 2 pending jobs; source refresh completed |

The navigation timings cover sending keys through a real curses/PTY loop and
draining the changed reader text. They are single controlled runs, not Ghostty
FPS, live network latency, or a general speedup guarantee. Source refreshes were
disabled only in the 5,000-post navigation probe to isolate read-on-leave cost.
The current Python 3.14.8 navigation run took 0.116 seconds for the same 40 moves.

The memory probe navigates 1,200 posts in a fixed 1,250-post fixture, prepares
tiny controlled PNGs, injects a failure on every fifth image, and then replaces
the source with 100 new posts. Before the memory fixes, failure history reached
241 entries and retained all 241 after replacement. It now stops at 128 and
clears obsolete entries after replacement. The successful image cache stays at
eight entries; sampled temporary-file counts were eight to nine.

On the final Python 3.14.8 run, retained traced Python allocations were
3.15–3.18 MB at the navigation checkpoints and 0.93 MB after source replacement.
On Python 3.13.5, they stayed at 3.01–3.03 MB and fell to 0.78 MB after replacement;
before the memory fixes, that replacement retained 4.69 MB on the same runtime.
The OS resident-memory high-water mark reached 50.7 MB; a high-water mark cannot
show memory being returned. Tracing overhead and forced collection are included.
This is a bounded fixture test, not an hours-long mixed-feed/video session or
evidence of zero leaks. Already-active I/O still uses its existing timeouts.

Verification: 147 tests and the self-test passed on both Python 3.13.5 and
3.14.8, with ResourceWarnings enabled for the suites and none emitted.
No new runtime dependencies, public pushes, account changes, or background
monitors were introduced. Native Ghostty input/media validation remains missing.
Wide and narrow captures of actual `draw()` cells were inspected together in
one batched visual round. They preserve the existing layout and bottom reader
actions; they are emulated captures, not native terminal screenshots.
The allowlisted review ZIP was extracted into an isolated temporary folder;
all 147 tests, the self-test, and its portable comment-isolation probe passed
there on Python 3.14.8. No private configuration or user database was included.

## Phase 7: independent API update coverage

- [x] Add official Gemini and Grok API changelog sources to shared and private config.
- [x] Keep each Gemini dated section and Grok update heading as a separate item.
- [x] Preserve section links through deduplication and read/save/hide identity.
- [x] Read only the known article region; exclude navigation, scripts, and images.
- [x] Bound page bytes, HTML depth/nodes, retained text, metadata, and update excerpts.
- [x] Use publisher dates; disclose Grok archive-year inference rather than using the fetch clock.
- [x] Fail on unrecognized/partial section structures and retain the last cached snapshot.
- [x] Label the reader API UPDATE and preserve bottom, side-by-side keyboard actions.
- [x] Test distinct bodies, date rollover, identity edits, malformed/oversized pages, and PTY recovery.

Live verification on October 11 made two public requests per source through the
dashboard's fetch/parser/cache code, with an isolated database. Both passes
retained 100 Gemini updates (the configured bound) and 55 Grok updates. All 155
remained distinct after deduplication, with distinct bodies, no media requests,
and read/save state preserved on the second refresh. These are API updates,
including tooling and deprecations, not 155 new model releases. The shared
configuration now has 20 sources; private configuration has 22, including its
unchanged Gmail and local-media entries. No credentials were used in this probe.

Neither endpoint supplied reusable cache validators in this sample. Together
they delivered about 0.74 MB decoded HTML per poll: roughly 71 MB over 24 hours
open, or 24 MB over eight hours, at the 15-minute default. Those are decoded
payload estimates before compression, not measured on-wire traffic. Parsing
runs on the existing workers, with no browser, linked-article fetch, or image
download. The controlled fixed-page probe records timing and retained allocation
samples in parser-profile.json. Final medians were 16.23 ms for Gemini and
15.49 ms for Grok. After 100 parses with forced collection, retained traced
allocations were 27.6 KB and 26.2 KB, with 1.5 MB and 2.0 MB peaks. This is not an
hours-long session or proof of zero leaks.

The discovery step completed in the preceding goal turn identified these two
working endpoints and their section-deduplication risk. Other public investor
endpoints returned HTTP 403 and were not added or bypassed. This phase does not
replace retired Reddit access, enable SEC, connect X authors, run while closed,
or guarantee every lab announcement is captured. HTML changelogs are not stable
APIs. Read/save identity remains stable only while the publisher's section anchor
remains stable; Grok's recent headings omit the year, so the reader explains its
resolution from publisher page metadata and descending archive order.

Verification: 161 tests and both self-tests passed on Python 3.13.5 and 3.14.8,
with ResourceWarnings enabled and none emitted. `git diff --check` passed.
Impeccable clarification guidance informed the API/date/coverage labels. Actual
`draw()` cells were inspected at 96 and 180 columns in two batched rounds, using
controlled API fixtures. These captures are emulated, not native Ghostty mouse,
graphics, or FPS evidence. No runtime dependencies, commit, push, account changes,
subscriptions, or background monitor were introduced. An isolated extraction
of the allowlisted review bundle passed all 161 tests and the self-test on
Python 3.14.8; archive hashes and unchanged extracted source hashes passed.
The bundle excludes private configuration, user databases, credentials, contact
details, and full publisher HTML payloads.

Local review steps:

1. Restart `./dashboard.py`: Gemini and Grok API Updates should appear; cached
   content should remain usable during their background refresh.
2. Select two different updates: the reader should say API UPDATE and show only
   the selected section's body. Right selects Open original, then Copy link;
   Enter activates it, and Left returns to content scrolling.
3. Save an update and press `r`: the update and saved state should survive the
   refresh. Source health separates successful fetches from publication dates.

## Phase 8: bounded derived-content retention

- [x] Share one HTML extraction for text, media, and links instead of three parses.
- [x] Bound reusable caches by estimated key/result bytes as well as entry count.
- [x] Return oversized content unchanged, without admitting it into historical caches.
- [x] Keep one active reader layout so oversized content does not rewrap on each scroll.
- [x] Invalidate that layout for body/title/metadata, width, preview mode, and comment changes.
- [x] Stream SQLite rows; do not retain all serialized bodies alongside decoded snapshots.
- [x] Preserve body text, order, flags, and reader cells/styles at 96 and 180 columns.
- [x] Clear derived content on UI exit and reject cache publication after in-flight invalidation.
- [x] Test byte/count eviction, oversized keys/results, thread safety, payload release, and PTY navigation.

The previous phase made progress by adding independent Gemini/Grok API updates
and a verified review artifact. This phase follows the remaining memory/lag gap.
Inspection found count-only caches retaining whole HTML and wrapped layouts.

The controlled 80-article probe uses synthetic 136,025-character bodies, releases
the callers' references, and forces collection. On Python 3.13.5, retained traced
derived-cache allocations fell from 41.2 MB to 10.4 MB; on Python 3.14.8 the new
implementation retained 10.2 MB. HTML extraction calls fell from 240 to 80.
SQLite load peak fell from 22.0 MB to 14.6 MB on 3.13.5. Complete body content,
including end markers, remained present in every parsed and cached article.

This has a tradeoff: eight-run cold-format medians were 15.9 ms before and
17.8 ms after on 3.13.5, and 16.9 ms after on 3.14.8. SQLite load's retained
allocations rose from 11.0 MB to 13.0 MB because shared extraction caches now
retain a bounded amount of plain text as well as media facts. There is no
blanket CPU or total-memory improvement claim. The improvement is lower
obsolete derived-content retention and lower serialized/decoded overlap peaks.

Reuse budgets total 15 MiB in estimated keys/results. This is not RSS or a
whole-app memory limit: cache-container overhead, source snapshots, saved
bodies, current full reader layout, pending worker results, images, and SQLite
are separate. Active content is not truncated to fit a cache; navigation
replaces the single active layout. Saved/hidden data and retention policy are
unchanged, with no account access, network probe, new runtime dependency,
configuration change, commit, push, or background monitor in this phase.

Verification: 180 tests passed on Python 3.13.5 and 3.14.8 with ResourceWarnings
enabled and none emitted. Both self-tests and `git diff --check` passed. New
tests compare actual reader cells/styles with and without active-layout reuse,
preserve full Gmail bodies, assert byte limits, and exercise a real curses/PTY
reader with a deliberately one-byte historical-layout budget. Forty scroll
arrows do not rewrap that article; selecting the second article shows its own
body, and returning correctly rewraps once. These are controlled terminal and
allocation checks, not native Ghostty gestures, graphics, video FPS, an
hours-long mixed-media session, or proof of zero leaks.

One batched visual inspection covered wide article and narrow newsletter
captures of actual `draw()` cells, using the same active-layout object across
selection changes. These are emulated fixtures, not native screenshots. The
credentials-free allowlisted ZIP was extracted into a fresh temporary folder:
all 180 tests, the self-test, and its account-free demo navigation passed there
on Python 3.14.8. Archive and unchanged extracted-file hashes passed. No private
configuration, user database, OAuth data, or contact information is included.

Local review steps:

1. Restart the dashboard and open a long article or newsletter. Its text and
   Open/Copy controls should remain unchanged.
2. Right into the reader, then use arrows and mouse scrolling. Select a shorter
   item afterwards: only that item's body should remain, with no stale lines.
3. Resize between wide and narrow layouts, then refresh a saved item: wrapping
   should update and read/save state should remain intact. Native review is
   still needed; the ZIP includes account-free local fixtures for this check.

## Phase 9: primary investor feeds and readable tables

- [x] Add Intel's advertised investor RSS and Microsoft's press-release tag RSS.
- [x] Add both sources to the public and existing private configurations without touching Gmail/media settings.
- [x] Use the existing bounded RSS worker, 15-minute scheduling, retention, and HTTP-validator paths.
- [x] Keep earnings-call announcements distinct from results and repeated quarter notices distinct by permalink.
- [x] Preserve full Microsoft `content:encoded` bodies, categories, authors, and read/save state across refreshes.
- [x] Preserve cached items on errors and skip parsing/body transfer on an unchanged Microsoft response.
- [x] Fix concatenated table cells without computing, dropping, or repeating publisher figures.
- [x] Preserve blank cells, supplied merged-cell spans, nested rows, and omitted HTML end tags.
- [x] Bound nested row buffering to eight levels, streaming deeper content without truncation.
- [x] Verify table/feed isolation, complete bodies, reader actions, and actual draw cells at 96/180 columns.

The preceding implementation turn made progress: two primary feeds and eight
integration tests were already in the worktree. Current inspection reproduced
`Sample revenue42` instead of separate metric/value cells. This phase fixes that
reader defect and finishes verification of the feeds rather than repeating the
Reddit migration discussion or treating a healthy endpoint as complete coverage.

The official [Intel archive](https://www.intc.com/news-events/press-releases)
advertises its RSS; [Microsoft's press-release archive](https://news.microsoft.com/source/tag/press-releases/)
is narrower than its general news feed. On October 11, two finite refreshes per
source returned 12 unique Intel items and 10 unique Microsoft items. The newest
entries were dated October 6 and October 7, respectively. Both newest entries
were upcoming-results notices, not published quarterly results. No AI-only
keyword filter is applied: these feeds also contain other corporate news.

Intel supplies headlines only and did not send validators. Microsoft supplied
full bodies, including a 33,297-character results body with six HTML tables.
Its second refresh returned HTTP 304, transferred no body, and preserved the
largest body and read/save flags in an isolated in-memory database. Four feed
fetches received 144,369 decoded bytes in total; this is not wire traffic, an
ongoing bandwidth measurement, or an end-to-end UI performance benchmark.
The live verifier fetched no articles or images and accessed no user database
or accounts. Micron's ordinary HTTP client request returned 403 during discovery;
it was not added and no alternate access/bypass was attempted.

Table rows use explicit cell separators; blank cells remain visible and merged
cells retain their supplied span labels. Nested rows are grouped up to eight
buffered levels, with a streamed fallback deeper than that. Content is not
truncated to satisfy a cache budget. This is a readable linear preview, not
a fully aligned browser table grid or a numeric-data extractor. Impeccable's
readability guidance kept the terminal-owned font/theme, existing bold titles,
dim metadata, body wrapping, and Open/Copy controls unchanged.

Verification: 202 tests passed on Python 3.13.5 and 3.14.8 with ResourceWarnings
enabled and none emitted. Both self-tests and `git diff --check` passed. Fourteen
new HTML-table regressions cover empty cells, negative values, entities, media,
merged cells, captions, omitted end tags, 2,000-row complete content, 2,500-level
nesting with bounded buffering, and selection changes at both reader widths.
Feed tests include a real curses/PTY navigation session, not native Ghostty.
The typography detector returned no findings; it is not evidence that a
Python/curses parser or native rendering has been verified.

One batched visual inspection covered table bodies at 180/96 columns, a narrow
headline-only item, and a distinct next article using the same active reader.
Cell boundaries, complete end markers, selected bottom actions, and replacement
content were readable. The captures render actual `draw()` cells with an
approximate terminal palette; they are synthetic, not native Ghostty screenshots.
In a finite 12-run synthetic probe, cold parses of 2,000 rows took median
21.3/22.8 ms on Python 3.13.5/3.14.8; 2,500 nested tables took 22.7/24.4 ms.
Traced peaks were about 437 KB and 257 KB respectively, with complete sentinel
content preserved. These are parser-only measurements, not native scrolling,
video FPS, total application RAM, or an hours-long leak check.

The explicitly allowlisted review ZIP was extracted into a fresh temporary
folder. All 202 tests, the self-test, and the account-free PTY demo passed on
Python 3.14.8 there; extracted-file hashes stayed unchanged. Final packaging
checks that runtime, tests, and public configuration still match that tested
snapshot. Only review/documentation metadata changed afterwards. The archive
excludes private configuration, databases, OAuth data, live article bodies, and
contact information. No commit, push, account setup, or monitor was created.

## Phase 10: Meta's primary investor headlines

- [x] Verify the RSS endpoint linked from Meta's official investor resources.
- [x] Add Meta investor news to both public and existing private configurations at 15 minutes.
- [x] Preserve headline-only bodies, publisher dates, permalinks, and distinct quarters.
- [x] Test HTTP 304, response closure, and preserved read/save/hide state without reparsing.
- [x] Test a quiet feed separately from successful fetch health and coverage completeness.
- [x] Test full-results to headline-only selection changes at 96/180 columns.
- [x] Exercise real curses/PTY source selection, headline navigation, and saved state offline.
- [x] Run 207 tests and the self-test on Python 3.13.5 and 3.14.8.
- [x] Inspect four emulated actual-draw captures in one bounded review.
- [x] Validate and package an account-free, allowlisted source/evidence snapshot.

The preceding Reddit question turn yielded current official policy evidence;
it did not implement a Reddit replacement. This goal turn closes another
financial-source gap instead of repeating the RSS workaround discussion.

[Meta's investor resources](https://investor.atmeta.com/resources/email-alerts-and-rss/default.aspx)
advertise the exact configured RSS URL. An ordinary public-client discovery
returned ten dated, headline-only items including a quarterly-results notice.
Two subsequent finite configured refreshes returned a 3,839-byte decoded feed
then HTTP 304 with zero body bytes. The second fetch retained every cached row
and read/save state in an isolated in-memory database. These are decoded-body
counts, not wire traffic or end-to-end performance measurements. Three ordinary
feed fetches in total were made including discovery; no linked article, image,
account, contact address, or user database was accessed.

The newest Meta feed entry was dated September 10, 2026. Its archive is
client-rendered and did not expose a recent item list in the inspected public
HTML, so omissions were not independently ruled out. Fetch health remains
separate from newest-publication age. This feed also includes dividends and
non-AI announcements, is limited to ten rolling items in the live response,
and does not supply financial figures or full article bodies. No keyword
exclusions, automatic article downloads, or new renderer behavior were added.

Adding Meta costs four scheduled source checks per open hour, excluding
startup/manual checks. HTTP validators can avoid repeated body transfer and
parsing; they do not eliminate scheduled requests. The private configuration
was changed only by adding this source; existing Gmail/media settings remain
unchanged and are excluded from the review snapshot.

Five new tests cover metadata/control labels, quiet-feed health, 304 state
retention, body isolation, and a real curses/PTY save/navigation session.
All 207 tests passed with ResourceWarnings enabled and none reported on both
Python versions; both self-tests and diff-whitespace checks passed. A batched
inspection covered full results, wide/narrow Meta headlines, and a distinct
next headline with the same active reader. Open/Copy actions remained at the
bottom and the previous body did not remain. Impeccable's bounded review
guidance preserved the incumbent terminal roles; its web-specific audit was
not used to claim terminal accessibility or native performance compliance.
The captures are synthetic emulated draw cells, not native Ghostty screenshots.

The allowlisted review archive was extracted into a fresh temporary directory.
Its 13 focused investor tests, self-test, and network-denied offline PTY demo
passed on Python 3.14.8. Archive integrity and unchanged extracted-file hashes
passed. Final packaging binds runtime, tests, and shared configuration to that
tested manifest. Private configuration and databases are excluded; remaining
source changes after the extraction are review/documentation metadata only.

Amazon's inspected investor pages offered email alerts but did not expose a
usable advertised RSS feed. It was not added via a guessed endpoint, internal
API, or account subscription. Alphabet, Amazon, wider transactions/private
funding, supported personal X ingestion, closed-app capture, and native/long
session performance remain open. The full goal remains active.

## Phase 11: complete article bodies on demand

- [x] Measure a realistic retained archive before changing queue/body ownership.
- [x] Keep queue metadata and precomputed media/story links separate from full bodies.
- [x] Keep complete original JSON in SQLite; load bodies only for reading or searching.
- [x] Bound the per-session body cache to 8 MiB and 64 entries; preserve oversized content.
- [x] Reuse one active reader without rereading oversized bodies on every scroll.
- [x] Reuse one active search result while navigating; invalidate on content or visibility changes.
- [x] Backfill derived metadata atomically without changing order, timestamps, or read/save/hide state.
- [x] Invalidate derived metadata when an older writer changes original JSON.
- [x] Reject stale projected writes and prevent another post's body from replacing the selected body.
- [x] Clear session body/search references on exit and exercise finite release/collection checks.
- [x] Add 25 archive, migration, state, reader, search, and real curses/PTY regressions.
- [x] Run all 232 tests and self-tests on Python 3.13.5 and 3.14.8.
- [x] Inspect wide/narrow emulated actual-draw captures without redesigning the terminal UI.

The benchmark used eight synthetic sources with 2,400 retained articles and
93.5 MB of complete logical body content in an isolated disk database. It
accessed no user database, private configuration, Gmail, credentials, images,
or network. Warm metadata was present for the normal startup comparison;
legacy-summary backfill was measured separately. Impeccable's performance
guidance informed measuring the largest bottleneck before changing the code
and checking the existing reader afterwards.

With Python allocation tracing enabled, retained startup allocations fell
from 99.1 MB to 4.0 MB, startup from 12.90 s to 0.20 s, and median queue rebuild
from 8.08 s to 0.11 s. After 120 complete-reader checks and five queue rebuilds,
retained allocations were 12.6 MB versus 103.5 MB before. First-reader formatting
did not materially improve: median 10 ms and maximum 41 ms in both runs.
The one-time legacy backfill took 5.33 s under tracing. These are controlled
Python allocation/timing measurements, not process RSS, cold-disk startup,
native terminal latency, video FPS, or an hours-long leak check.

Complete bodies remain available, including oversized newsletters that are
too large for cache admission. Metadata and saved rows can still grow, and
a new full-body search still scans the retained archive once. No global total
RAM/disk cap or asynchronous first-search implementation is claimed. A failed
or changed body produces a recovery message; it is not replaced with text from
another article. Eager full-body loading remains available to existing callers.

All 232 tests passed on both Python versions with ResourceWarnings enabled
and none reported; both self-tests and `git diff --check` passed. The new PTY
tests exercise oversized wheel scrolling, arrow selection, saving, a full-body
tail search, and repeated navigation without repeated archive scans. Wide and
narrow render inspection confirmed distinct selected bodies and bottom Open/Copy
actions using actual `draw()` cells with an approximate palette. The captures
are synthetic/emulated, not native Ghostty screenshots. No user data was accessed
or migrated during verification, and no commit, push, dependency, or monitor
was created. Native media/gesture evidence and the broader goal remain open.

## Phase 12: cancellable full-body search

- [x] Measure the remaining synchronous first-search input stall.
- [x] Move full-body parsing onto one cancellable worker, independent of source/media work.
- [x] Read disk archives with a worker-owned read-only SQLite connection; close cursors before parsing.
- [x] Keep private in-memory database access on its owning thread via bounded body batches.
- [x] Bound search work to one running and one latest queued job; discard obsolete results.
- [x] Keep Searching, empty, partial, and failed states distinct, with recovery controls.
- [x] Preserve complete body-tail matching, Unicode, AND terms, source scope, and filter exceptions.
- [x] Reuse match outcomes for navigation and ordinary Unread/Saved/visibility changes.
- [x] Add a 2 MiB/8,192-entry metadata/digest/boolean cache without retaining complete bodies.
- [x] Preserve correct results even when that reuse cache evicts earlier matches.
- [x] Fail once on a locked/unreadable archive instead of incurring one timeout per row.
- [x] Stop synchronously re-running active full-body searches when sources refresh.
- [x] Add 26 controller, thread/handle, memory, state, and real curses/PTY regressions.
- [x] Run 258 tests and self-tests on Python 3.13.5 and 3.14.8.
- [x] Generate and inspect a bounded batch of actual-draw search-state captures.

The sequential account-free probe used an isolated disk cache, 2,400 articles,
and 99.6 MB of complete logical body content. On Python 3.14.8, synchronous
search blocked its caller for 0.88 s. Background search completed in 0.89 s,
submitted in 1.6 ms, and permitted 52 input-loop pulses with a 1.0 ms median
and 9.1 ms maximum. Both found the unique complete-body tail marker. This is
a responsiveness improvement, not a claim that total search CPU or completion
time fell. It is a controlled search/controller probe, not native Ghostty
latency, a cold-disk benchmark, process RSS, or a long-session leak proof.

Workers receive immutable metadata, original JSON/text packets, or trusted
archive addresses, never the main SQLite handle or live item dictionaries.
Native disk handles are read-only, have a small page-cache target, and close on
completion/error/cancellation. In-memory handoff targets four milliseconds per
UI pump and at most two queued batches of 512 KiB/64 items plus the current
batch. A byte target can be exceeded by one complete oversized article; no
content is truncated and no hard disk-I/O deadline is claimed. No global
search index, network fetch, new dependency, user account, or monitor was added.

All 258 tests passed on both Python versions with ResourceWarnings enabled
and none reported. Both self-tests and `git diff --check` passed. Real curses/PTY
tests clear a query, show Help, quit, replace a query, and refresh a source
while parsing is active. Unit checks verify source isolation, stale digests,
complete oversized bodies, correct results under match-cache eviction, thread
ownership, read-only enforcement, released handles/references, and bounded
pending work. A locked 100-row synthetic archive failed once within the test's
half-second limit and recovered after unlocking.

The bounded render review covers wide/narrow Searching, a distinct selected
result with bottom actions, and a failed search with recovery. It uses actual
`draw()` cells with synthetic fixtures and an approximate palette, not native
Ghostty screenshots. It checks that an earlier article body and its Open/Copy
actions do not remain during a new query. Native interaction/media review and
the broader coverage goal remain open. No original user database, Gmail, OAuth,
or private configuration was accessed or changed in this phase.

## Phase 13: Alphabet and Amazon investor announcements

- [x] Inspect the publishers' public page widgets and verify their bounded metadata routes.
- [x] Add both providers to the shared defaults, without accounts, browser code, or report downloads.
- [x] Preserve publisher dates and use day precision when local clock times lack a timezone.
- [x] Preserve read/save/hide state through headline and permalink corrections using publisher IDs.
- [x] Restrict announcement links to publisher news and listed letter/proxy paths.
- [x] Fail visibly on malformed, empty, partial, or conflicting metadata; retain cached notices.
- [x] Test HTTP revalidation, unchanged cache state, source health, distinct quarters, and body isolation.
- [x] Add 14 regressions, including keyboard/save/refresh flows through real curses/PTY for both providers.
- [x] Run all 272 tests and self-tests on Python 3.13.5 and 3.14.8.
- [x] Inspect five synthetic narrow/wide captures from actual draw calls, including a failed refresh.
- [x] Document source blocks for existing private configurations and the polling/coverage limits.
- [x] Verify both offline JSON launch commands, action selection, saved state, and a new refresh timestamp.

The October 11 configured live probe returned 50 entries from each provider.
Alphabet's newest returned publication date was October 6 and Amazon's was
July 30. Initial responses totaled 132,536 decoded bytes, about 129 KiB, and
both conditional follow-ups returned HTTP 304 without a response body. Read
and saved state survived each follow-up in isolated in-memory SQLite caches.
No private config, user database, credentials, Gmail, article bodies, reports,
or media were accessed. These are dated announcement signals, not financial
figures or proof that the publishers' rolling windows contain every event.

Both routes are used by the publishers' public Q4 page widgets. Alphabet's
investor-news category is distinct from its general product-news widget, and
Amazon's investor route is distinct from its multilingual general press archive.
Neither is a documented stable API or RSS contract. Earlier failed investor
page/feed probes did not establish that these separately advertised routes
were unavailable. The current routes succeeded without authentication or an
access-control bypass; a future block or format change must remain visible.

Each provider polls every 15 minutes while the app is open, for eight combined
scheduled checks per hour plus startup/manual requests. Response size is capped
at 2 MiB and the rolling metadata window at 50 entries. HTTP validators reduce
body transfer, not polling frequency. No new dependency, subscription, scheduler,
background service, private configuration change, commit, or push was added.

The Impeccable review preserved the existing terminal interface and checked
that a previous article body clears, long headlines wrap, Open/Copy stay at
the bottom, and cached notices remain readable after an error. The five captures
use actual draw cells, synthetic fixtures, and an approximate palette, not native
Ghostty rendering. The writing skill kept setup instructions, date precision,
resource costs, and coverage boundaries explicit. Native media/gesture review
and the broader goal remain open.

The offline review uses the existing `--json` input, not an unsupported TOML
source type. Its older synthetic notices are reviewed from their source rather
than Today. The PTY regression now waits for fresh action/save/refresh feedback
and verifies that the successful-refresh timestamp advances. Matching text from
startup cannot satisfy the manual-refresh check. Both demos deny network and
browser access and use new isolated caches.

## Protected archive refresh performance

Small refreshes were doing work proportional to the entire source archive:
loading every item's flags and rewriting every ordering key, including saved
and hidden posts. The new storage path prepends a disjoint ordering range,
upserts current records while preserving their flags, and prunes only
unsaved/unhidden history. Source-order and partial-retention indexes avoid
scanning protected body rows during these checks. No original content is
truncated or removed to achieve the improvement.

- [x] Measure 20-item refreshes with 0, 4,000, and 16,000 protected rows in isolated synthetic databases.
- [x] Remove the full-source flags dictionary and global ordering-key update.
- [x] Preserve publisher order followed by historical order, including duplicate IDs and empty snapshots.
- [x] Preserve read/save/hide flags for expired current posts and keep protected rows byte-for-byte unchanged when absent from a refresh.
- [x] Keep snapshot pruning independent of equal or backward-moving wall clocks.
- [x] Test legacy schema/index migration and rollback after both an early summary failure and a late source-state failure.
- [x] Add 11 offline regressions; demonstrate four failing assertions against the prior review snapshot.
- [x] Run all 283 tests and self-tests on Python 3.13.5 and 3.14.8.
- [x] Run 1,000 changing-feed refreshes with the existing 500-item unsaved history cap and 32 protected posts.
- [x] Inspect actual-draw captures at 96 and 180 columns; preserve full own-body rendering, retained order, and bottom actions.
- [x] Exercise fresh keyboard/action/save/manual-refresh feedback in network-denied curses/PTY on both runtimes.

At 16,000 protected rows, median warm-file refresh time fell from 296.475 ms
to 1.534 ms, and changed rows from 16,041 to 21. Temporary traced Python
allocations fell from 2,564,141 to 17,745 bytes. These are eight measured
20-item refreshes per case, with allocation tracing run separately. Protected
JSON, timestamps, and read/save/hide flags stayed unchanged. The indexed
database was 671,744 bytes larger in this fixture; saved/hidden disk use is
still unlimited.

The changing-feed probe introduced 20,000 unique posts across 1,000 refreshes.
At every sampled checkpoint it held 500 unsaved rows and kept all 32 protected
rows. Database size stayed at 2,342,912 bytes from refresh 50 through refresh
1,000. Freed pages were reused. Fixed-size synthetic articles, warm files,
traced Python allocations, and process high-water marks do not establish a
universal disk limit, current RSS, zero memory leaks, or native input latency.

The Impeccable performance guidance kept the interface and retention policy
unchanged and required before/after measurements. The writing guidance keeps
the finite measurements separate from native Ghostty, mixed-media, and
long-session evidence. No private configuration, cache, mail, credentials,
browser, network service, dependency, scheduler, commit, or push was used.

## Phase 15 Kimi Cohere and MiniMax publication metadata

Three direct announcement sources reduce dependence on Reddit. The shared
configuration now includes Kimi research, Cohere announcements, and MiniMax
news at 15-minute intervals. Existing private configurations remain unchanged;
README.md supplies optional source blocks to copy.

- [x] Verify the publishers' public metadata and current publication dates.
- [x] Include Kimi's advertised repository links and dotted publication IDs.
- [x] Include Cohere's latest featured and product-carousel cards, not only Browse all.
- [x] Read MiniMax's advertised public news-widget route without running JavaScript.
- [x] Bound each response to 2 MiB and output to 100 notices; do not fetch linked articles or media.
- [x] Preserve stable publisher identity, own-item excerpts, literal markup, and publisher date precision.
- [x] Add 26 offline regressions for schemas, malformed tails, URL restrictions, HTTP reuse, cache flags, and real curses retries.
- [x] Run all 309 tests and self-tests on Python 3.13.5 and 3.14.8 with ResourceWarning checks.
- [x] Verify two production refreshes per provider against live public metadata in an isolated cache.
- [x] Inspect actual-draw captures at 96 and 180 columns for distinct own-item excerpts and bottom actions.

The October 11 live checks returned 19 Kimi, 22 Cohere, and 8 MiniMax notices,
with newest publisher dates July 16, October 9, and August 26. Each source made
one metadata request per refresh, and read/save flags survived the second poll.
No SEC contact header, account, private configuration, original cache, mail,
credentials, linked article, report, image, model card, or weight was accessed.

The two combined polls transferred 234,953 and 235,154 compressed response-body
bytes. No reusable HTTP validators were supplied, so normal polls currently
fetch full responses. Extrapolating that sample gives about 23 MB over 24 hours
open or 7.5 MB over eight hours at the configured intervals. The estimate
excludes protocol overhead and is not a guarantee of future bandwidth.

Fifteen warm parser trials had median times of 4.280 ms for Kimi, 28.940 ms
for Cohere, and 0.196 ms for MiniMax. Separately traced single-parse peaks were
420,786, 8,863,871, and 17,917 bytes. Cohere embeds rich page data even though
only small publication metadata is retained. A finite 101-parse check retained
5,639, 40,849, and 8,184 traced bytes after cleanup. These measurements do not
establish process RSS, native input latency, sustained memory use, or zero leaks.

These adapters validate recognized publication collections before committing a
snapshot. Empty or changed schemas, conflicting identities, invalid dates,
unexpected links, and incomplete Cohere pagination retain cached content and
report a source error. Kimi's dotted IDs are accepted without allowing arbitrary
paths. Nullable Cohere excerpts no longer accept false-valued objects as text.
Summaries cannot turn into tracking images or reuse another article's body.

MiniMax's news widget is not its complete product-launch feed. Cohere's first
Browse all page and available featured cards do not cover its whole archive;
link-only legacy references are not materialized. Z.ai model release notes are
connected in the later phase below. No closed-app capture, durable alert service, X-timeline access,
or native Ghostty media verification was added. This phase improves direct
coverage but does not satisfy the full "never miss" requirement.

## SEC contact setup and developer feed freshness

- [x] Persist the user-approved SEC contact in ignored local config, with owner-only permissions.
- [x] Pass private SEC configuration through background jobs without retaining UI bodies.
- [x] Restrict the contact header to SEC; keep the address out of SQLite and source-health output.
- [x] Enable NVIDIA filings locally and verify the canonical live submissions endpoint.
- [x] Replace the old Anthropic engineering index with the publisher's advertised claude.dev RSS.
- [x] Remove Pete's quiet feed from active shared and local polling without deleting its cache.
- [x] Test contact isolation, overrides, header validation, worker dispatch, and feed/history migration.

October 11, 2026: claude.dev's feed supplied 15 articles, newest October 8,
with 8,674 decoded bytes and no embedded images. A second production refresh
returned HTTP 304 without reparsing. The legacy engineering index supplied 25
articles, newest May 25; Pete's 50-item RSS snapshot had no item newer than
February 15. These are publication ages, not failed-fetch diagnoses. The
engineering source keeps its existing ID so saved/read history survives;
Pete's removed source can be restored with its original ID.

Four bounded public requests exercised claude.dev and NVIDIA's SEC submissions
metadata. SEC returned 30 selected reports, newest accepted September 3. No
filing bodies, exhibits, media, accounts, Gmail, or original dashboard database
were accessed. The contact stayed out of the isolated cache and health text;
read/save flags survived a second refresh. SEC returned full responses rather
than usable revalidation, so its normal polling remains bounded full metadata.

320 tests and self-tests passed on Python 3.13 and 3.14 with ResourceWarnings
treated as errors. A real curses PTY test exercised private-config contact
dispatch and failure recovery; emulated 180/96-column captures checked article
and filing headers, distinct content, and bottom actions. This is not native
Ghostty validation or closed-app monitoring. The broader coverage goal remains open.

## Active source configuration and drift checks

- [x] Compare the active local configuration with shared sources without exposing private settings.
- [x] Revalidate the five shared providers missing locally with two bounded production metadata polls each.
- [x] Enable Alphabet, Amazon, Kimi, Cohere, and MiniMax in the ignored local config, preserving existing settings.
- [x] Add a read-only `--check-sources` CLI and document intentional omissions and local precedence.
- [x] Test private-data exclusion, unchanged config/cache/credentials, endpoint overrides, and input-mode validation.
- [x] Run all 329 tests and self-tests on Python 3.13 and 3.14 with ResourceWarnings treated as errors.

The local config replaced rather than merged the shared file. Before this pass,
it enabled 22 of 27 shared source IDs, plus three custom sources. It now enables
all 27 shared IDs plus those same three custom sources; no endpoint overrides
were found. The SEC contact and Gmail settings stayed private, and the local
file remains Git-ignored with owner-only permissions. The dashboard must be
restarted to load these additions.

Ten October 11 production metadata polls returned 50 Alphabet, 50 Amazon,
19 Kimi, 22 Cohere, and 8 MiniMax notices. Alphabet and Amazon returned body-free
HTTP 304 responses on their second polls. The labs returned full metadata again.
All read/save flags survived refreshes in an isolated cache. No article bodies,
reports, images, video, accounts, or original dashboard database were accessed.

The source check reads config only. It reports public shared labels, counts,
missing optional IDs, and names of changed request-identity fields, without
serializing local endpoint values or custom source details. It never auto-merges
or treats a deliberate omission as an error. Its nine regressions include a
real CLI run with sentinel credential and cache files that remain unchanged.

Configuration presence is not live fetching or complete topic coverage. Kimi's
latest returned research notice was July 16 and MiniMax's latest news was
August 26; those quiet indexes do not certify every product launch. Native
Ghostty behavior and closed-app capture remain unverified.

## Z.ai model release notes

- [x] Find an advertised official release-note export and verify its reading-page section links.
- [x] Add the bounded `zai-api` provider to shared and ignored local config at 15-minute intervals.
- [x] Keep each update's own publisher date, title, body, and stable section identity.
- [x] Treat fenced examples as text; never fetch linked articles, media, model weights, or accounts.
- [x] Preserve read/save/hide flags and cached updates on edits, 304s, and format failures.
- [x] Add 16 parser, cache, draw-cell, and real curses PTY regressions.
- [x] Run 345 tests and self-tests on Python 3.13 and 3.14 with ResourceWarnings treated as errors.
- [x] Check active config, public snapshot integrity, and emulated 180/96-column reader captures.

Three October 11 public requests exercised two production Markdown polls and
one HTML reading-page validation. Both polls returned eight distinct updates,
newest GLM-5.3-Flash on August 26. All eight anchors existed on the HTML page,
which advertised the Markdown export. Read/save flags survived the second poll
in an isolated cache. No user database, mail, credentials, or private config was
included in the public evidence bundle.

Each production poll transferred 2,198 compressed response-body bytes and
decoded 5,365 bytes, without usable HTTP validators. At that snapshot size,
four scheduled checks per hour use about 8.8 KB of response bodies, excluding
HTTP/TLS overhead, startup, and manual refreshes. Normal polling never fetches
the 254,035-byte decoded HTML reading page. Network work and parsing run in the
source worker, not the input loop; these checks do not establish native input
latency or sustained memory use.

The active config now has 31 sources: all 28 shared IDs and the same three
custom sources, without request-identity overrides. Private settings remain
ignored and owner-only. Restart the dashboard to load the new source.

These are publisher release-note dates, not inferred first-launch timestamps.
The export is a rolling publication channel with a format that can change;
cached history survives failures, but it does not guarantee detecting every
Z.ai product release. Native Ghostty behavior, closed-app capture, and the
broader "never miss" goal remain open.

## Source health publication age

- [x] Show fetch status and latest supplied item age side by side in Source health.
- [x] Distinguish empty responses, missing dates, legacy cached dates, future dates, and invalid timestamps.
- [x] Keep old publication age independent of errors, overdue fetching, and queued refreshes.
- [x] Preserve read-only diagnostic rows, saved stories, per-source retry, and return navigation.
- [x] Add 18 metadata, timezone, rendering, privacy, cache, and real curses PTY regressions.
- [x] Run all 363 tests and self-tests on Python 3.13 and 3.14 with ResourceWarnings treated as errors.
- [x] Inspect emulated 96/120/180-column captures and test the 96-column, 12-row minimum.
- [x] Measure finite metadata-only row-building cost without network or body reads.

The Newest column uses the latest successful response's supplied item date;
an `OK` source can therefore show `300d` without becoming a fetch warning.
Empty successful responses do not inherit a misleading recent date from old
cached history. Legacy dates are explicitly prefixed `cache`; future or invalid
dates do not become `now`. Repository creation and filing acceptance dates remain
distinct from model releases or financial-event dates in the details.

This change uses existing metadata and adds no source polling, article-body
loads, automatic removals, publication-frequency assumptions, or stale-age
alerts. It helps inspect coverage but does not establish topic completeness.
The terminal regression retries a failed source from health and returns to the
same saved story. Synthetic draw-cell screenshots cover healthy-but-quiet,
failed, updating, empty, and undated sources; these are not native Ghostty
screenshots or measurements of mouse latency.

The first new age implementation rebuilt 28 synthetic health rows in median
254.1 ms on Python 3.14 and 250.8 ms on Python 3.13. Repeated local-time
conversions accounted for the cost. Numeric elapsed-time calculation and a
formatter using the [timestamp's own local offset](https://docs.python.org/3.14/library/time.html#time.struct_time)
reduced those medians to 6.79 ms and 6.77 ms without adding a cache. Subprocess
regressions checked four dates in each of seven timezones, including DST and
half-/quarter-hour offsets, against the previous local formatter.

A finite 1,000-rebuild allocation check retained 1,864 traced bytes on Python
3.14 and 5,364 on Python 3.13 after collection. Peak traced allocation stayed
below 34 KB. Guards rejected archive iteration, article-body loads, and network
access throughout the probe. These are synthetic Python cost measurements,
not process RSS, native scrolling latency, or evidence of zero long-session leaks.

## Headless feed collection

- [x] Add `--refresh-once` and repeatable `--source` selection, with no curses UI or account access.
- [x] Reuse existing RSS/index/model/SEC parsers, validators, atomic cache commits, flags, and retention.
- [x] Persist hashed request identity independently of HTTP validators and exponential failure counts.
- [x] Exclude Gmail/local inputs, archived body loading, media downloads, and comments.
- [x] Bound active plus pending/completed work to three requests and check a 120-second budget between commits.
- [x] Preserve successful sources on partial failure and reject late worker results after deadline.
- [x] Coordinate UI/collector ownership before SQLite/network access, including crash and symlink tests.
- [x] Add 33 regressions, including real headless subprocesses and curses PTY overlap/backoff checks.
- [x] Pass all 396 tests on Python 3.13.5 and 3.14.8 with ResourceWarnings treated as errors.
- [x] Verify two live metadata cycles and an immediate not-due run in a new temporary cache.
- [ ] Choose and enable a background schedule or alerts; neither is installed by this pass.

The October 11 live check collected 20 DeepSeek repository entries, 10 Meta
investor headlines, 30 NVIDIA filing records, and eight Z.ai release notes.
One request per source delivered 175,381 decoded response-body bytes. A second
cycle used a 304 for Meta and full bodies for the other three, totaling 171,542
decoded bytes. Only the disposable probe cache's check times were made due for
that second cycle. An immediate third invocation made zero requests. Eight
sampled rows retained their read/save/hide flags and complete content. The approved SEC contact was
absent from cache rows and the report. No original user database, Gmail data,
media, scheduler, commit, or push was accessed or created.

In a finite synthetic 28-source/140-story probe, the first collection took
209.7/196.3 ms on Python 3.14/3.13 and produced a 3,002,368-byte cache. Warm
not-due cycles had median 0.746/0.651 ms with zero requests, SQLite writes, or
worker threads. After 1,000 not-due cycles and collection, traced retained
allocation was 11,831/11,834 bytes with peaks around 40 KB. These are imported
process probes, not interpreter startup, native latency, process RSS, real
network cost, or evidence of zero long-session leaks.

The lock is nonblocking and advisory: all new dashboard processes participate;
older versions or external SQLite tools do not. The default lock file is private
and stays on disk so live owners cannot be bypassed by unlinking it. The command
can support a separately approved schedule, but does not yet provide autonomous
closed-app coverage, notifications, sleep/offline recovery, publisher-omission
detection. Unread retention is covered in the next phase; read history still has
30-day/500-row limits. The full goal remains open.

## Unread feed history

- [x] Reproduce unread loss at both age expiry and the history count limit.
- [x] Preserve complete unread history by default for RSS, indexes, models, and SEC sources.
- [x] Keep the existing 30-day/500-row read-history limits and saved/hidden protection.
- [x] Add an explicit boolean `retain_unread = false` source option for bounded history.
- [x] Apply the same policy in the collector and UI without changing Gmail/local snapshots.
- [x] Add a partial read-retention index without rewriting original JSON or flags.
- [x] Add 15 regressions for flags, expiry, count limits, configuration, rollback, 304s, body isolation, restarts, and real curses refreshes.
- [x] Measure unread-backlog refreshes, disk, metadata/view cost, and complete-body access on both runtimes.
- [x] Pass all 411 worktree tests and self-tests on Python 3.13.5/3.14.8 with ResourceWarnings treated as errors.
- [x] Page large retained queues and keep their counts/search accurate without discarding unread history (next phase).

The new default protects captured unread items; it does not recover previously
pruned records or prevent upstream omissions. Read-on-leave still marks a
reviewed story read. Read, unsaved/unhidden history is eligible for pruning on
later content commits. Saved and hidden content stays protected. An explicit
opt-out also makes unread rows eligible. Revalidation and failures leave item
rows unchanged. Restart older dashboard processes because they can still prune
under the previous policy.

Finite synthetic single-source probes retained 1,300/5,300/15,300 unread records,
including complete original bodies after 90 days. Fifteen 20-item refreshes
each changed 21 rows; hashes verified that older records were not rewritten.
The corresponding databases used 6,389,760/26,406,912/76,480,512 bytes. Queue and
view rebuilding used metadata only, with zero article-body reads; an explicit
old-item read returned its complete own body.

At 15,300 rows, median small-refresh time was 4.484/3.643 ms on Python 3.14/3.13,
but median full six-view rebuild time was 398.539/402.957 ms. Peak traced
queue/view allocation was about 25 MB. Releasing the queue/views/caches left
1,500/1,532 traced bytes in that finite check. These are warm synthetic probes,
not process RSS, native latency, or proof of zero long-session leaks. This
exposes a concrete next performance requirement: page large retained queues.

No original user cache, account, private configuration, network, schedule,
alert, commit, or push was accessed or changed by this phase. It keeps the
full goal open while removing one silent-loss path.

## Paged retained queues

- [x] Replace normal file-backed source and combined Python lists with SQLite-paged sequences.
- [x] Decode 64-record pages with an eight-page/4 MiB estimated metadata cache; leave complete bodies on demand.
- [x] Add derived projections/indexes with atomic ingestion, streamed migration, and older-writer invalidation.
- [x] Preserve original JSON, timestamps, order, flags, saved filter exceptions, duplicate grouping, and selection.
- [x] Count badges natively; apply read/save/hide deltas only to the affected canonical story.
- [x] Search on a worker-owned read-only connection and retain compact row IDs, not all result dictionaries.
- [x] Search eligible physical-source versions before merging matches; preserve the matching version's own body.
- [x] Bound displayed search pages at four/4 MiB; retain cancellation and one-active/one-latest-queued semantics.
- [x] Reuse matches across read/hide and health changes; Today searches rescan only when a visible member crosses the date boundary.
- [x] Preserve bounded gallery choices across page eviction, but discard them when the body changes.
- [x] Add 33 regressions, including real curses PTY navigation/search, a draw-level no-full-scan assertion, and missing-batch body isolation.
- [x] Pass all 444 worktree tests and self-tests on Python 3.13.5/3.14.8 with ResourceWarnings treated as errors.
- [x] Verify the unchanged 28-source public configuration audit without accessing private configuration.
- [x] Run finite 1,300/5,300/15,300-record probes on both runtimes and a separate 28-source stress probe.
- [x] Inspect actual draw-cell renders for wide/narrow deep queues, source health, own-body search, and reader actions.
- [ ] Measure native Ghostty and long mixed-media sessions; paging does not complete those checks.

At 15,300 records, the former six-list rebuild took 416.537/492.732 ms on
Python 3.14/3.13. Peak traced queue/view allocation fell from
25,364,931/25,327,779 bytes to 294,628/293,544 bytes. Released allocations were
912/944 bytes in the finite paged probe. Counts now run in SQLite (median
98.064/101.297 ms when uncached); first source pages took 1.533/1.655 ms,
first Unread pages 37.924/28.017 ms, and deep pages 37–45 ms. Counts and page
timings are separate work, not a total startup or native input-latency claim.

Read-and-next medians were 33.656/30.024 ms, with observed maxima
44.801/78.987 ms. The initial all-title search completed off-thread in
2,949/2,750 ms; controller updates took at most 0.575/0.322 ms. All 15,300 match
IDs used 122,400 bytes. The small-refresh medians stayed at 4.537/4.255 ms,
with 21 changed rows and unchanged original-row hashes. Queue/count operations
read no bodies; explicit old-row reads returned complete own-item content.
The largest file used 79,491,072 bytes, including 1,703,936 bytes of derived
indexes on the Python 3.14 SQLite build. Python 3.13's SQLite build lacked dbstat, so
index bytes were not separately measured there.

The 28-source/15,300-record Python 3.14 stress probe had a 323,654-byte traced
queue/view peak, 3.174/4.930 ms source pages, 39.783/50.626 ms combined pages,
40.284 ms median read-and-next (maximum 54.609 ms), and 136.705 ms uncached
counts. Metadata search took 3,385 ms with controller updates at most 0.536 ms.
No original archived rows were rewritten by its 15 small refreshes.

Tests reproduced three additional regressions before their fixes: badge
fallback decoding an entire queue, stale filter visibility after unsaving a
source-search result, and minute ticks restarting unchanged Unread searches.
The first was also caught by the rendered probe. Goldens cover tied dates,
Unicode/literal filters, partial duplicate flags, source order, and negative
timestamps. Emulated screenshots verify text/layout only, not native colors,
mouse gesture timing, image aspect ratio, video FPS, or process RSS.

Full native recounts, deep OFFSET jumps, and selection-ordinal lookup still
scale with archive size. Protected rows/disk, complete active bodies, duplicate
groups, and compact search IDs are not globally bounded. The first projection
migration costs a streamed scan; the private `:memory:` path still uses the
existing list/batched-search implementation. These finite allocations and close
checks do not establish zero long-session leaks. Reproduce with
`benchmarks/queue_paging.py`; no new runtime dependency is required.

This phase follows Impeccable's measured optimization and bounded rendered
review guidance. It does not access the original user cache, account, private
configuration, network, schedule, alerts, commit, or push. The full goal remains
open. The evidence supports data-flow/query improvements before a language
rewrite; the remaining SQLite work is not evidence of a Python CPU bottleneck.

## Keep queues warm across minute-clock updates

- [x] Reproduce idle minute-clock archive recounts and page eviction in finite offline probes on both runtimes.
- [x] Check only the inclusive/exclusive date range crossed by the clock, using the existing time index.
- [x] Ignore hidden, inactive, local and filtered-unsaved boundary rows; retain saved filter exceptions.
- [x] Keep source, Unread, Saved, Media and Mail pages and searches warm across date changes.
- [x] Evict only Today pages and lazily update only its total/unread badges when an eligible member crosses.
- [x] Keep unchanged completed and pending Today searches without resubmission; restart changed Today membership.
- [x] Preserve gallery choices, complete own bodies and incremental flag counts; reject stale clock-spanning flag snapshots.
- [x] Add 19 regressions, including a query-plan guard against source-position archive scans.
- [x] Pass 475 tests and self-tests on Python 3.14.8 and 3.13.5 with ResourceWarnings as errors.
- [ ] Verify native Ghostty clock/input latency and sustained mixed-media memory use.

At 15,002 synthetic records across 28 sources, five idle minute updates fell
from median 167.706/165.088 ms to 0.042/0.044 ms on Python 3.14/3.13. Each idle
update now runs one date-range query, no aggregate queries, no page queries and
decodes no records. The actual crossing took 2.315/2.154 ms, with one Today
aggregate/page reload rather than two archive aggregates and three page
reloads. That fixture had only two dated Today records; larger Today queues
still need measurement. SQL plans on both runtimes show the existing time
index bounded by both dates. Original JSON, positions, timestamps and flags
were unchanged; queues read no supplied bodies.

The first scoped fix avoided global invalidation but the query planner still
chose source-position scans, costing 17 ms at the largest fixture. The final
Today query keeps the date scan ahead of the configured-source join, removing
that archive-dependent idle work. This is a measured query/data-flow fix, not
evidence that rewriting Python would speed up the same SQL.

These are finite warm-file, offline checks, not native Ghostty input latency,
video performance, process RSS, cold-disk behavior or zero-leak proof. The
remaining cold full counts, deep OFFSET/ordinal lookups, large Today recounts,
protected-archive disk growth, release/financial coverage gaps and closed-app
collection/alerts keep the full goal active. No private configuration, original
database, Gmail, credentials, network, schedule, commit or push was used.
Impeccable's optimization guidance constrained this phase to measured work and
preserved the incumbent interface; its web-only checks do not validate curses.

## Cursor traversal for long queues and background search

- [x] Measure OFFSET repetition and compare seek, join-shape and extra-index prototypes using disposable archives.
- [x] Use the measured seek-only path; do not add an index that failed to improve the prototype.
- [x] Continue 256-key search batches from bound ordering anchors, closing cursors before body parsing.
- [x] Use forward/backward cursor pages when a neighboring ordinary page is cached; preserve arbitrary jumps.
- [x] Keep predecessor lookups outside the cursor restriction so later duplicates cannot become extra representatives.
- [x] Charge two edge keys per cached page, bound them by page/byte retention and clear them on relevant invalidation/close.
- [x] Add nine tests for exact forward/backward keys, dates/ties, duplicate boundaries, own bodies, search batches and resource lifetimes.
- [x] Pass the 70 focused queue/search/clock/count/traversal tests with ResourceWarnings treated as errors.
- [x] Compare 12 full-navigation/search fixture/scope pairs sequentially across Python 3.13.5/3.14.8 with original/result signatures unchanged.
- [ ] Verify native input/video latency and long-session process memory; this offline phase does not replace them.

Five warm end-to-end samples used 1,000/5,000/15,000 generated posts across
28 sources, cross-source duplicates, partial flags and the default eight-page
cache. The largest archive had 3,730 visible unread story groups. Thirty-two
deep forward/backward page moves fell from 2,137.911/2,130.406 ms to
1,458.101/1,445.324 ms on Python 3.14/3.13. Metadata search fell from
1,511.150/1,498.246 ms to 1,105.843/1,059.124 ms. The current main-controller
maximum was 0.167/0.157 ms in those fixtures; this is not terminal-input latency.
Original rows, complete selected bodies, navigation members/digests and compact
search-ID signatures matched. Measured metadata work loaded no supplied bodies.

The cursor-only selector prototype improved traversal, while an extra ordering
index and forced join shape did not. Neither shipped. Page-edge retention
added about 5.4 KB to the largest estimated page-cache peak (roughly 3.2 MB).
That estimate excludes allocator/SQLite/process overhead and is not a total
RAM limit or leak proof. Search still has one worker plus the latest queued
job, compact result IDs and unchanged complete-body/matching-member semantics.

The full suite passed 493 tests on Python 3.14.8 and 3.13.5 with
ResourceWarnings treated as errors; both self-tests and `git diff --check`
passed. Four before/after draw-cell captures were identical after deep
forward/backward traversal: physical source, Unread, Mail with Copy Link
focus, and completed search. Each reader retained its independently expected
own-body marker. The contact sheet was inspected; these are emulated draw
captures with example colors, not native Ghostty screenshots or mouse evidence.

Individual page loads still reached roughly 90 ms. The first page, arbitrary
OFFSET jumps and selection-ordinal restoration still scan/sort history. This
phase reduces repeated work; it does not establish lag-free native navigation,
constant-time searching, video FPS, exhaustive financial/model coverage or
closed-app alerts. No original cache, private config, account, credentials,
provider, schema/index migration, schedule, commit or push was used.

Impeccable's measure-first guidance selected the cheaper query shape, and its
bounded finish guidance preserves the incumbent interface. Browser-only
detectors cannot verify a curses application.

## Shared compact keys for combined queues

- [x] Attribute remaining queue costs with separate unprofiled timing and cProfile runs on disposable archives.
- [x] Compare predecessor, shared-eligible and window-ranking selector prototypes with exact keys and allocation counters.
- [x] Share six key columns only for deduplicated combined scans; preserve source/raw/targeted early exits.
- [x] Preserve the full predecessor scope outside cursor/identity restrictions so duplicates cannot become extra representatives.
- [x] Add an independent full-window oracle across views, filters, raw modes and restricted identities, plus query-strategy guards.
- [x] Compare 54 operation and 24 allocator key signatures across Python 3.13.5/3.14.8 with original archives unchanged.
- [x] Compare 12 full-navigation/search scope pairs, unchanged complete selected bodies, compact result IDs and page-cache bounds.
- [x] Pass 495 full-suite tests and both self-tests on Python 3.13.5/3.14.8 with ResourceWarnings treated as errors.
- [x] Inspect one batched set of four unchanged draw-cell captures with independent own-body and action-focus expectations.
- [ ] Verify native Ghostty responsiveness and sustained mixed-media process memory; offline checks do not replace them.

The 15,000-post/28-source fixture had 3,730 visible unread story groups.
First Unread pages improved from 87.757/86.755 ms to 50.469/50.145 ms on
Python 3.14/3.13; adjacent pages improved from 60.275/68.884 ms to
48.503/49.669 ms. Physical first pages remained near 1.7 ms. The combined
selector, not drawing or interpreter overhead, was the measured target.
Materializing every selector was rejected: source scans and bounded completed
search lookups need indexed early exits. No schema/index migration was added.

Thirty-two deep forward/backward moves improved from 1,461.488/1,466.371 ms
to 1,199.005/1,176.525 ms. Metadata search improved from 1,088.621/1,056.798 ms
to 873.948/841.441 ms. Main-controller maximums in the largest follow-up
fixtures were 0.269/8.246 ms; these are controller pulses, not native input
latency, and do not establish a universal latency bound. No body was read during
measured metadata work; separate selected-body checks remained complete.

The SQL allocation tradeoff is explicit: warmed Unread selector temporary peaks
were 2,202,768/2,355,728 bytes versus 142,240/226,256 bytes before. Ten repeated
selectors had zero retained native SQLite allocation delta. Dropping unused
columns reduced temporary memory versus the broad shared-row prototype.
Estimated decoded-page retention stayed near 3.2 MB with the same limits.
These are separate allocator/cache counters, not total RSS or a long-session
leak proof; SQL temporary work still scales with eligible rows. Small fixtures
are not uniformly faster.

`benchmarks/queue_operations.py` is finite and offline. Its optional cProfile
run is separate from all timing samples; draw-cell timing includes fake-grid
and digest overhead and is not terminal rendering. Metadata operations forbid
body reads. Original data, flags and archive signatures remain unchanged.

The four emulated captures preserve physical-source, Unread, Mail Copy Link
focus and completed-search states after deep forward/backward traversal.
They use actual draw cells with generated content/example colors, not native
Ghostty graphics, theme, gestures or video evidence. `git diff --check` passed.

Remaining full counts, selection-ordinal restoration, deep/cold jumps, protected
disk growth, native media and coverage/collection/alert gaps keep the full goal
active. No original cache, private configuration, account, credentials, provider
requests, schedule, commit or push was used. Impeccable's measured optimization
guidance constrained the change to the actual bottleneck and preserved the UI.

## Shared badge projection and source-dispatched filters

- [x] Reproduce repeated filter evaluation in full badge recounts without user data.
- [x] Compare two-query materialization and shared compact projections before editing production code.
- [x] Share one compact derived-metadata projection across source and virtual badges in one statement.
- [x] Dispatch source filters once by source identity, preserving literal rules, priority, bound values and repeated-policy behavior.
- [x] Keep canonical-story restrictions ahead of materialization; retain indexed incremental flag counts.
- [x] Preserve original JSON, complete supplied bodies, dates, order, read/save/hide flags and duplicate grouping.
- [x] Add nine regressions for single-query counts, bounded filter evaluations, full list-oracle parity, flags, empty archives and interrupted-query recovery.
- [x] Pass all 484 tests and self-tests on Python 3.13.5/3.14.8 with ResourceWarnings treated as errors.
- [x] Compare 24 fixture/mode pairs sequentially on both runtimes and verify archive/count hashes.
- [x] Measure native SQLite temporary allocation and finite repeated-recount retention separately from timings.
- [x] Compare all rendered cells in four before/after Saved/Mail captures, including saved filter exceptions, own-body text and Copy link focus.
- [ ] Verify native Ghostty input latency and long mixed-media process memory; these probes do not replace them.

The controlled warm-file count probe generated 1,000/5,000/15,000 configured
posts across 28 sources with duplicates, partial flags and filter exceptions.
At 15,000 posts with ordinary title rules, medians fell from 96.173/97.140 ms
to 58.785/58.906 ms on Python 3.14/3.13. With three title, two author and two
category rules per source, they fell from 681.884/728.423 ms to 70.892/71.829 ms.
Title-filter instrumentation counted 517,400 evaluations before and 39,800
after in that rich-filter fixture. Instrumentation and allocation tracing were
excluded from timing samples. All filtered/unfiltered count hashes and complete
original-row hashes matched; queues loaded no bodies or item dictionaries.

Simply materializing each of the old two queries was slower than sharing one
compact projection, especially when showing filtered items. The shipped query
uses the latter, plus source-based rule dispatch. Its statement-scoped native
SQLite allocation peak increased from roughly 2.6 MB to 4.3–6.5 MB at the
largest fixtures. Native retained deltas after each recount were zero, and the
allocator's current bytes stayed constant across 20 repeated recounts per
fixture/mode. Traced Python checkpoints include the probe itself; neither
allocator statistics nor finite checkpoints establish process RSS, a total
RAM bound or zero long-session leaks. Unsupported allocator counters are null.

The nine tests reproduced redundant statements, thirteen-fold title-rule
evaluation and repeated source-identity parameters before the production fix.
The fix changes neither database schema nor the projection version. It does
not materialize ordinary page queries or discard older unread history.
Four 96/180-column captures were cell-for-cell identical to the verified clock
baseline; they exercise the actual draw function with generated content, not
native Ghostty. A separate 15,300-record/28-source paging probe kept ordinary
source pages around 3–5 ms and unread pages around 33–45 ms on both runtimes.
Its matched Python 3.14 recount fell from 113.715 to 75.297 ms without body reads
or changes to complete supplied content. These are finite offline measurements.
Full cold recounts, deep OFFSET/ordinal lookups, large Today scans, native
media/input verification and release/financial coverage remain open. No original
cache, private configuration, account, credentials, schedule, commit or push was
used. Impeccable's measure-first and bounded finish guidance preserved the
incumbent interface; its browser-only detectors cannot verify a curses app.

## Seven-issuer primary filings and readable 8-K events

- [x] Add an optional public preset for NVIDIA, AMD, Intel, Microsoft, Alphabet,
  Amazon, and Meta, using canonical SEC company identifiers and no contact address.
- [x] Explain supplied 8-K item codes without inferring financial figures or AI relevance.
- [x] Preserve reports with missing/unknown categories, amendments, full code context,
  accession identities, and read/save/hide state.
- [x] Invalidate only SEC HTTP snapshots when this parser changes; unrelated feeds
  keep their HTTP identities.
- [x] Verify all seven issuer identities and two finite metadata cycles, then check
  flags and not-due cadence offline against the same disposable cache.
- [x] Enable the six missing issuers in the ignored owner-only local config at
  hourly cadence, preserving all 31 existing source settings and NVIDIA's 15-minute cadence.
- [x] Add 12 offline regressions, including reused-reader body isolation at
  96/180 columns and keyboard-focus styling for both bottom actions.
- [x] Pass all 456 worktree tests on Python 3.13.5/3.14.8 with ResourceWarnings
  treated as errors, plus self-tests and public-default/preset configuration checks.
- [ ] Establish native Ghostty/long-session evidence, private-funding and remaining
  issuer coverage, supported X ingestion, and a user-approved schedule/alert policy.

Both live cycles returned 30 matching reports per issuer. The seven endpoints
supplied 1,136,250 decoded bytes per cycle (2,272,500 across 14 requests); the
six new issuers account for 976,474 bytes per full cycle. Those payloads imply
about 23.4 MB decoded over 24 continuously running hourly polls for the six
new sources. These are finite payload sizes and an estimate, not wire traffic,
sustained bandwidth, native input latency, or a total resource cap.

The live harness completed its requests, identity assertions, flags, and
contact-exclusion check, then failed in its final cadence bookkeeping. The
corrected check reused that disposable cache offline: all seven were not due,
with zero requests/writes and all 14 marked rows intact. The two live full
fetches did not test HTTP conditional reuse. No original user database, Gmail,
full filings, exhibits, media, schedule, alert, commit, or push was accessed/added.
The approved SEC contact was read only for request headers and remained outside
cached metadata, public configuration, and review artifacts.

The mapping follows the current [SEC Form 8-K](https://www.sec.gov/files/form8-k.pdf),
including item 1.05 for material cyber incidents. Up to three category hints
appear in titles; every supplied code stays in the reader. Unknown/missing
codes remain eligible. These hints do not establish an event's outcome or AI
relevance. SEC-only parser identity changes refresh old labels without resetting
accession state or unrelated feed validators.

Impeccable's scoped clarification and bounded review guidance preserves the
existing terminal layout, colors, and controls. The render checks use actual
`draw()` cells, public cached metadata, and explicitly controlled unknown/missing
code cases; they are emulated, not native Ghostty screenshots or mouse/FPS proof.
The broad continuously-improve goal remains active.

## Indexed selection restoration and prefix ordinals

- [x] Attribute full-window selection restoration separately from body/render work.
- [x] Compare full ranking, lazy/shared prefix counts, predecessor counts and a
  single-statement prefix variant on generated archives before choosing a strategy.
- [x] Resolve one eligible target with existing story/item indexes, then count
  preceding groups in the same SQLite statement. Missing targets skip that scan.
- [x] Preserve canonical priority and raw identity; reject identity-only later
  duplicates without ranking every archived record.
- [x] Add seven regressions covering all sources/views, raw/filter modes, ties,
  saved/hidden/read changes, Today boundaries, removed sources, refreshed bodies,
  changed canonical URLs, missing identities and the indexed single-statement plan.
- [x] Verify 384 before/after selection cases and 54 other operation signatures
  on Python 3.13.5/3.14.8, using identical generated archives and five warm samples.
- [x] Pass all 502 tests with ResourceWarnings treated as errors and both self-tests.
- [x] Compare actual draw cells after source refresh, changed RSS representative,
  Mail Copy Link focus and hidden-item fallback at 96/180 columns; all cells and
  complete current-body markers match the previous public build.
- [ ] Verify native Ghostty responsiveness/media and long mixed-media retention;
  remaining counts, deep/cold jumps, coverage/collection/alert work remain open.
- [ ] Audit the internal raw-combined sequence count contract separately: a
  two-member story reports one row through `len()` but has two raw SQL keys, so
  accessing row 1 raises IndexError. The current UI uses raw only for physical
  sources; this diagnostic does not describe an exposed raw-combined UI mode.

At 15,000 generated posts/28 sources/3,730 visible Unread groups, middle-item
restoration fell from 45.7–48.8 ms to 18.2–18.7 ms; first/last positions fell to
14.8–15.1/24.3–24.5 ms and missing targets to 0.04–0.06 ms. The existing
real-body-reference operation probe independently measured the same middle path
at 18.2–19.5 ms instead of 47.1–48.5 ms. Full recounts and ordinary paging were
not changed by this phase.

Temporary middle-Unread SQLite allocation fell from 3.1–3.3 MB to 0.20–0.47 MB.
Ten warmed repeats retained zero extra native allocation; this is not total RSS
or hours-long leak proof. Prefix work still scales with eligible history.
Decoded-cache limits, complete selected bodies, archive flags and original-row
hashes were unchanged. No new schema/index, persistent cache or runtime dependency
was added, and no private config, original database, account, provider request,
schedule, commit or push was used.

Impeccable's measure-first and bounded visual review guidance preserved the
incumbent terminal interface. The first render fixture incorrectly treated a
Gmail message as a deduplicating news story; both builds rejected that expectation.
The corrected RSS-representative fixture passes with identical cells. These are
emulated draw captures with generated content/example colors, not native Ghostty
screenshots, mouse latency, graphics/FPS or live-account proof. The full goal is
active and incomplete.

## Complete RSS snapshots and validated identical-content reuse

- [x] Reproduce the silent 50-entry cutoff with generated RSS/Atom snapshots and
  replay identical captured public OpenAI, DeepMind, NVIDIA and AMD responses.
- [x] Parse every supported entry, preserving publisher order, supplied bodies,
  alternate links, dates, author/categories, existing identities and flag state.
- [x] Reject malformed/misplaced entries and over-limit responses as a whole;
  retain last-good rows, validators and fingerprint while exposing source errors.
- [x] Add explicit 8 MiB/5,000-entry resource guards and preserve valid empty feeds.
- [x] Bind a per-source fingerprint to complete parsed content/order, source/parser
  identity and unread-retention policy; skip unchanged full-response row writes.
- [x] Invalidate fingerprints on row insert/delete/body changes, but not flags;
  migrate generated legacy caches without trusting missing digests or losing content.
- [x] Reject stale worker results after snapshot mutation and roll back failed
  content/fingerprint commits atomically. Manual refresh bypasses fingerprint reuse.
- [x] Add 30 regressions, including real curses/PTY navigation and saving entry 75,
  changed-tail data after entry 50, complete current-body isolation, limits/errors,
  retention/config identity, empty snapshots, legacy migration and flag preservation.
- [x] Measure finite 50/120/1,287/5,000-entry generated snapshots on Python
  3.13.5/3.14.8, separating background parse/hash from synchronous UI commits.
- [x] Capture four actual draw-cell states at 96/180 columns: unchanged old reader,
  entry beyond 50 with Copy Link focus, cached-error reading, and valid empty feed.
- [x] Verify the exact public review ZIP with all 532 tests, ResourceWarnings
  treated as errors, self-tests, 28-default/7-optional-SEC source audits and
  generated feed-reuse smokes on Python 3.13.5/3.14.8 in a fresh public extraction.
- [ ] Move/reduce large changed-snapshot commit work after profiling real terminal
  responsiveness; initial imports still scale with entries and supplied content.
- [ ] Verify native Ghostty gestures/media and long-session process memory; public
  snapshot collection is not proof of total release/financial coverage or alerts.

The same captured public XML supplied 1,287 OpenAI, 100 DeepMind, 20 NVIDIA and
10 AMD entries. Before/after parsing counts are 50/1,287, 50/100, 20/20 and 10/10.
Payload hashes match and existing first-50 content hashes are unchanged. The
omitted entries were largely historical; the newest supplied item was within
the old window in all four snapshots. This fixes demonstrated truncation, not a
demonstrated missed recent launch or a guarantee of never missing one. Production
bounded fetch/decompression was used; raw public XML remains temporary and is
excluded from the review bundle. No private config/original cache/account/media
or linked article was opened, and no schedule, alert, commit or push was added.

Five warm generated short-body samples measured identical full-response
1,287-entry commits at 0.38/0.44 ms (Python 3.14.8/3.13.5), with zero item-row
writes and unchanged stored rows/flags. Background parsing/fingerprinting took
24.0/22.7 ms separately. Initial full imports took 53.3/51.7 ms; the 5,000-entry
imports took 343.7/320.4 ms. Traced parse/hash peak at 5,000 entries was about
4.56 MB; that is Python allocation, not process RSS or hours-long leak evidence.
Full HTTP bytes are still downloaded unless ordinary validators yield a 304.
Changed and manually forced snapshots apply history pruning; identical full
responses defer it like a 304. Initial upgrades can import publisher-supplied
old history and increase unread-protected disk use. Today remains a 24-hour view.

The pure parser is in `rss_sources.py`; cache/health/UI semantics remain in the
incumbent implementation. Atom XHTML/mixed markup and RSS GUID/Atom ID identity
are not newly supported. Other provider windows and publisher omissions remain
coverage gaps. Larger changed commits, active complete-body/search-result limits,
protected archive disk growth, personal X ingestion and closed-app alerts remain
separate work toward the full active objective.

Impeccable's hardening and bounded finish guidance preserved the native-color
layout and tested the complete read/error/empty paths. The old 40-entry reader is
cell-for-cell identical to the previous verified public build. The screenshots
are emulated actual draw cells with generated data/example colors, not native
Ghostty captures, mouse/video proof or live-account verification.

## Worker-prepared complete cache imports

- [x] Profile full source imports separately from parsing and SQLite ownership;
  generated 5,000-entry HTML-rich imports stalled the UI for roughly 0.8 seconds.
- [x] Compare preparation/commit separation with SQL-only batching and a separate
  database writer; choose the existing worker pool to avoid new connection/write
  coordination while removing the dominant measured preparation work.
- [x] Add immutable serialized prepared rows, preserving complete original JSON,
  metadata, source binding and summary/projection version guards.
- [x] Prepare on UI/headless source workers and use a batched atomic upsert on the
  existing SQLite owner. Unchanged/304 results do not allocate prepared snapshots.
- [x] Preserve original rows, identities, source order, duplicate-item semantics,
  latest read/save/hide flags, protected history, HTTP fingerprints and rollback.
- [x] Refuse BodyReferences on workers; retain the owner-thread projected/raw
  cache paths. Test empty and pre-epoch newest timestamps independently.
- [x] Add 14 regressions covering no UI HTML/JSON/projection work, immutable row
  isolation, source/version guards, late SQL rollback, failed worker preparation,
  owner-thread flags, consumed-result release and a real curses/PTY blocked-worker
  navigation/save/read flow followed by complete current-content replacement.
- [x] Compare 12 complete-row hash signatures across Python 3.13.5/3.14.8 and
  generated 120/1,287/5,000-entry plain and HTML-rich feeds, five samples each.
- [x] Inspect four actual draw-cell states at 96/180 columns through the prepared
  path; all cells/styles match the prior exact public build.
- [x] Provide an exact public ZIP verifier for all 546 tests, self-tests, source
  audits and prepared-import smokes on both runtimes in a fresh extraction;
  its actual results and tested archive hash are recorded in `isolated-check.json`.
- [ ] Reduce/profile the remaining synchronous SQL/queue-recount and multi-result
  burst work; establish native input latency and long mixed-media process memory.

The profiler attributed most rich-body import cost to media/HTML extraction and
summary creation, not just database execution. Prepared rows move that work into
the existing fetch workers, contain no connections/body references/flag snapshots,
and replace rather than accompany raw worker result dictionaries. Original JSON
is still the source of truth. No schema, source configuration, identity, parser
binding, persistent cache or dependency was added. SQL remains owner-thread and
atomic; read/save/hide mutations made before commit win over the prepared data.

Five sequential samples with cold bounded derived caches measured 1,287-entry
HTML-rich UI imports at 193.7 -> 21.8 ms on Python 3.14.8 and 184.8 -> 21.6 ms on
3.13.5. At 5,000 entries: 812.0 -> 136.1 ms and 816.4 -> 136.0 ms. Plain-body
1,287-entry imports fell from 51.5–54.5 ms to about 8.6 ms; the plain 5,000-entry
case from 322.6–340.4 ms to 107.8–110.6 ms. Background preparation now takes
about 280–291 ms at 1,287 rich entries and 1.11–1.16 seconds at 5,000. This is
work isolation, not an equivalent overall-fetch, input or media speedup. The
same source/item/order/JSON/flags/summary/projection hashes and row-change counts
match in every before/after fixture, including first/last complete supplied bodies.

Prepared data/derived-cache retained traced allocation at 5,000 rich entries is
about 12.6–12.7 MB versus about 8.4 MB for raw result/derived-cache state; prepared
peak is about 20.8 MB. Preparation transiently serializes while raw input exists.
This is a bounded finite fixture, not process RSS, a total memory cap or hours-long
leak proof. A weak-reference regression verifies release of a consumed prepared
result by an idle real worker. No linked pages, images or video were downloaded.

The PTY fixture initially changed titles, which changes the incumbent item ID;
it was corrected to update the same identified items' bodies. The raw/prepared
fixture also needed the same seed clock for protected rows. Those were test
assumptions, not application regressions. Item IDs still include titles; a more
general revision-identity policy is separate work, not changed silently here.

Impeccable's measure-first and bounded finish guidance preserved the terminal
layout/colors and exposed the memory tradeoff. Captures use generated data and
actual draw cells, not native Ghostty screenshots. Preparation failure leaves
cached content readable and the source failed; the actual keyboard flow can
navigate/save while a controlled source worker is blocked. Real native mouse,
graphics/FPS, disk stalls, queue-recount bursts and all-day retention remain open.
Private configuration, the original user cache/accounts, schedules, alerts,
commits and pushes were untouched; the broad objective remains active.

## Bounded source admission and input-turn refresh budget

- [x] Reproduce the unbounded startup/result drain with controlled ready results;
  28 full snapshots previously committed before the first input check.
- [x] Keep at most three outstanding source jobs and apply one source result per
  UI turn. Pending keys remain occupied until consumed, including completed work.
- [x] Refill slots during continuous key input and prioritize oldest due automatic
  sources, preserving all source/content eligibility rather than trimming work.
- [x] Coalesce ID-only manual full-refresh intent when capacity is busy; maintain
  manual FIFO priority and queue one forced follow-up behind an in-flight request.
- [x] Copy latest configuration/HTTP state only at admission; preserve cadence,
  failure backoff, manual local reloads, flags, complete bodies and atomic writes.
- [x] Show queued/full-follow-up diagnostics without changing fetch/content dates;
  reset ephemeral session flags on a new scheduler, not historical errors/dates.
- [x] Serialize worker close/publication and discard unconsumed results on close;
  test real-thread limited polling, admission backpressure and payload release.
- [x] Add 15 regressions, including all-source progress during continuous input,
  manual force after a slot frees in real curses/PTY, latest saved flags, manual
  coalescing/order/current state, failure follow-up, local/closed/session behavior
  and publication/close serialization.
- [x] Compare six final complete archive signatures and deterministic budgets on
  Python 3.13.5/3.14.8 with three generated cases and five sequential samples each.
- [x] Inspect four unchanged reader/error/empty/action-focus states plus two new
  queued/follow-up health states at 96/180 columns with actual draw cells.
- [x] Correct the existing health-target test to select its intended source
  explicitly, rather than relying on worker finish order during progressive arrival.
- [x] Provide an exact public ZIP verifier for all 561 tests, both self-tests/source
  audits and controlled source-budget smokes in a fresh account-free extraction;
  actual results and the tested archive hash are recorded in `isolated-check.json`.
- [ ] Profile individual synchronous commit/recount cost and native input/media;
  this budget does not establish a per-turn latency or total process-memory cap.

The first controlled probe used the legacy non-paginated UI path and observed a
28-commit pulse. The final comparison uses the production paginated queue/lazy
body path on both builds, identical original SQL row hashes, fake immediate I/O,
synthesized continuous keys and an explicitly controlled optional write delay.
At 28 sources/120 posts each/2 ms injected delay, five-sample median maximum pulse
is 196.9 -> 28.0 ms on Python 3.14.8 and 178.1 -> 28.7 ms on 3.13.5. Eight sources
of 120 posts with no injection: 27.3 -> 11.6 ms and 25.2 -> 11.3 ms. Four sources
of 1,287 posts, no injection: 151.8 -> 52.3 ms and 149.8 -> 52.4 ms. One completed
source per input turn, maximum three outstanding jobs, full source completion
and complete final row signatures hold in every sample. These controlled pulses
are not native Ghostty latency, live network behavior or FPS. The earlier single
sample was variable; five sequential samples are the reported comparison.

Bounded source admission limits active/unconsumed source jobs, not total RAM,
archive size, chosen-body size, all worker types or process RSS. Manual IDs are
bounded by configured sources and do not hold raw bodies or cached runtime data.
Body/flag/HTTP identities, source counts/definitions, fetch payloads, persistent
schemas and runtime dependencies are unchanged. Individual large SQL commits,
counts/deep jumps and extra recounts across more turns remain synchronous costs.

The existing health-target PTY test assumed First was selected once Second
appeared. Progressive arrivals can display Second first and correctly preserve
that selection; `i` then targets Second. The fixture now waits for both and
explicitly selects physical First before checking its retry and read-only flags.
The failed case passed independently on both runtimes after that correction;
application selection restoration was not changed to force a different story.

Impeccable's measure-first and bounded finish guidance preserved the existing
native-color terminal world. Four incumbent render observations are identical;
two new queue/follow-up observations show explicit wait information and unchanged
cached dates. They are emulated draw captures, not native screenshots. A real
curses/PTY flow verifies a queued fourth source receives an unconditional forced
request after one of three blocked source slots frees, and its saved flag survives.
Private configuration/original cache/accounts, live providers, schedules, alerts,
commits and pushes were untouched. Reddit rules stay conservative pending useful
and unwanted examples; the broad goal remains active and incomplete.

## Cache rejection and item-state recovery

- [x] Reproduce an actual curses crash from a controlled late SQLite rejection
  using a disposable cache; verify rollback retained the original complete rows.
- [x] Share complete/unchanged source-result commits between reader and collector,
  and isolate rejected or stale results per source in the UI.
- [x] Preserve last-good bodies, flags, validators, digest and success/publication
  dates; apply retry backoff after failed acceptance without losing manual intent.
- [x] Keep an explicitly session-only error when saving error metadata also fails;
  do not reload old health state over that warning.
- [x] Show safe busy/read-only/full/I/O hints without raw database/item details.
- [x] Reproduce and fix grouped flag state published before transaction success;
  test late-row and deferred commit-time rejection for atomic in-memory flags.
- [x] Keep read/save/hide and automatic mark-read errors nonfatal, preserve flags,
  and name the correct retry action without claiming a save succeeded.
- [x] Pass 17 regressions including five real curses/PTY paths for failed imports,
  read-only navigation/actions, stale certificates, healthy neighbors, queued
  forced follow-up and complete-body/flag preservation during recovery.
- [x] Pass the full 578-test worktree suite on Python 3.14.8/3.13.5 with
  ResourceWarnings treated as errors; inspect four new wide/narrow failure and
  recovery captures plus four unchanged existing-reader observations.

The exact allowlisted public extraction is checked again by the review verifier:
full suites, self-tests, 28 shared defaults, seven contact-free optional SEC
presets, source-budget and prepared-import smokes. No runtime dependency or
database schema was added.

The pre-fix SQLite transaction correctly rolled back, but the reader exited with
a traceback. A separate grouped-save reproduction left SQL saved flags at zero
while one in-memory group member became saved. Imports now fail per source;
flags publish only after commit. Tests deliberately use generated content and
controlled SQLite rejection, query-only mode and deferred foreign-key failure.
They do not simulate all filesystem faults or make an unreadable/corrupt cache
usable. Read failures, individual synchronous SQL latency and real long-session
memory remain separate work.

Impeccable hardening/polish guidance kept core reading/navigation available and
made failures and recovery explicit while preserving the incumbent terminal
world. The broad objective remains active; neither healthy fetching nor a passing
cache test proves no missed model/financial announcements. Native Ghostty/media,
private config/cache/accounts, schedules, alerts, commits and pushes remain outside
this controlled phase.

## Reader/write overlap and checkpoint isolation

- [x] Reproduce a source commit and keyboard/save stall with a held read
  transaction in real curses/PTY using generated content and a disposable cache.
- [x] Enable WAL only on SQLite builds with the WAL-reset fix; keep a visible
  rollback-mode fallback on unpatched runtimes and verify mode conversion does
  not alter bodies, flags, or source state.
- [x] Preserve FULL durability and the single owner of source/flag transactions.
- [x] Move reader checkpoints off the input loop, allow only one outstanding
  passive job, retry incomplete/busy work once per second, and restore automatic
  checkpoints on startup failure, job failure, and close. Join before cache release.
- [x] Add metadata-only `--check-cache` without config/account access, item
  contents, cache creation or migration; show active cache notices in Source health.
- [x] Add 24 regressions for safety gates, compatibility, concurrent snapshots,
  flag commits, checkpoint backlog/failure/cleanup, CLI diagnostics and two
  real curses flows. WAL-only tests explicitly skip on unpatched runtimes.
- [x] Pass 602 worktree tests on Python 3.14.8 and 3.13.5 (seven WAL-only cases
  deliberately skipped on unpatched SQLite); inspect four actual runtime
  diagnostic captures at 96/180 columns and four unchanged reader captures.

The public review verifier repeats full suites, self-tests, shared-default and
optional SEC audits, reader/checkpoint and prepared-import smokes from its exact
allowlisted extraction. Captured cells are bound to actual runtime metadata;
Pillow only rasterizes them and is not an application dependency.

The initial default-WAL prototype exposed a cold-import regression at 5,000 rich
entries (about 141 to 181 ms in three sequential samples). Moving reader
checkpoints out of the commit reduced that cost in the final comparison:
1,287 rich entries measured 26.8 to 24.2 ms; 5,000 rich entries 151.7 to 157.5 ms.
Plain fixtures measured 9.1 to 10.6 ms and 111.3 to 126.4 ms. Complete original
row hashes matched. This is not a uniform speedup or input-to-paint measurement;
bulk SQL and total checkpoint work remain, and close may finish current work.

The controlled held-reader probe demonstrates the intended concurrency:
rollback-mode input and source commit wait for release; patched WAL responds and
commits while the reader retains its old snapshot. Python 3.13.5 links unpatched
SQLite 3.49.1 and deliberately remains rollback-mode; Python 3.14.8 links patched
SQLite 3.53.4. This is controlled SQLite/PTY evidence, not native Ghostty proof.

A finite 64-update/32-KiB nominal-body probe kept the old read snapshot and latest
complete body/saved flag, observed roughly 1.6 MB of WAL with a held reader,
checkpointed after release and removed sidecars on clean close. Its manual
truncate runs only in the probe. It does not bound real disk/RAM growth or prove
absence of long-session leaks. Checkpoint failure notices omit private errors.

Impeccable optimization/polish guidance kept the incumbent terminal world and
required before/after measurements, explicit tradeoffs and recovery. No original
cache, private configuration, accounts, provider/media fetch, schedule, alert,
commit or push was accessed or changed. The broader goal remains active.

## Incremental source-refresh badges

- [x] Reproduce archive-wide recount cost for a 20-record refresh in generated
  28-source archives with 5,000/15,000/50,000 rows and rich filters.
- [x] Capture the refreshing source plus complete old/incoming canonical groups
  before its atomic import; apply aggregate deltas afterward without body reads.
- [x] Preserve decoded-page/search invalidation, cross-source duplicate changes,
  flags, saved exceptions, dates, media membership and history pruning.
- [x] Keep single full recounts for cold/unprepared/dominant-source/large-snapshot
  paths and invalidate stale snapshots after filter/clock/flag generations change.
- [x] Recover from transient scoped-count errors without rejecting a valid import
  or reporting already committed content as a failed source write.
- [x] Correct zero physical-source entries when the last visible raw member is
  removed; share that correction with existing incremental flag counts.
- [x] Add 15 regressions, including four actual UI-loop input/draw flows and
  complete list-oracle parity, index use, own bodies, pruning and interrupted counts.
- [x] Compare sequential before/after runs on Python 3.14.8/3.13.5 and verify
  six matching archive/count hash pairs against independent complete recounts.
- [x] Inspect one batched narrow/wide cached/refreshed render: four actual
  UI-loop cell/style captures are identical to the prior public build.
- [x] Probe consumed-snapshot release, 20-cycle native allocations and a separate
  1,001-cycle attribution run without private data, accounts, network or media.
- [x] Pin the existing beyond-fifty curses fixture's wall clock after the exact
  extraction exposed its fixed-date posts aging out of Today. Real monotonic
  deadlines and the application's 24-hour membership behavior are unchanged.

The 20-record refresh's badge maintenance measured 22.4–22.8 to 3.0 ms at 5,000
rows, 67.7–68.2 to 8.4–8.5 ms at 15,000, and 244.4–248.9 to 27.3–30.4 ms at
50,000. This removes repeated full-filter/group work on the measured warm path;
it does not make every query constant-time. Source SQL is unchanged and still
synchronous. Dominant sources and large imports retain one full recount rather
than adding two expensive scoped counts. All supported content is preserved.

Snapshots retain only transient link keys/counts and are released after use;
the scope can grow with protected source history and duplicate membership. Native
SQLite allocated bytes stayed constant in the 20-cycle fixtures, while traced
Python peaks stayed near 0.11 MiB. Small cursor-site allocation increases were
investigated: the 1,001-cycle trace varied non-monotonically, consistent with
the CPython driver's periodic weak-cursor registry compaction. This is finite
attribution evidence, not a universal RAM cap or long-session leak proof.

The public bundle's verifier runs the complete 617-test suites on both runtimes
(seven intentional WAL-only skips on unpatched SQLite), self-tests, the 28-source
public-default audit, contact-free optional SEC audit, controlled source-budget
and prepared-import smokes, and the new badge-refresh probe from a fresh exact
extraction. Rendered cells use generated fixtures/example colors, not native
Ghostty. Native interaction/media remains app-policy blocked; it was not retried
or bypassed. Impeccable optimization/polish kept the incumbent terminal layout,
theme and behavior and required measurements plus explicit failure recovery.
No original cache, private configuration, account/credential, schedule, alert,
commit or push was accessed or changed. The full goal remains active, including
model/financial coverage, expert sources, Reddit filtering and native usability.

## MiniMax research-index coverage

- [x] Verify that dated model/product announcements exist in the separate public
  research index, not just the existing news widget; inspect one bounded HTML
  response without JavaScript, linked-article, image or weight access.
- [x] Read semantic SSR publication cards independently, preserving publisher
  days, categories, own excerpts and canonical-permalink identity. No model names
  or CSS utility classes are matched by production code.
- [x] Reject malformed tails, invalid links/dates, missing fields, conflicting
  identities, truncated HTML and resource-limit violations as whole snapshots.
- [x] Add the optional public default/README block; preserve the existing news
  source and all private/local configuration, accounts, original caches and flags.
- [x] Add 17 regressions covering schema/security/limits, cache flags, 304 reuse,
  real curses failures and own-excerpt draws at 96/180 columns.
- [x] Verify two live production-path polls in disposable SQLite: 12 notices,
  one GET/18,017 gzip body bytes per poll, stable metadata and read/save/hide flags.
- [x] Compare parser signatures and separate timing/allocation probes on Python
  3.14.8/3.13.5; inspect a batched four-state generated reader render.
- [x] Correct the cross-source naive/day-only timestamp interpretation and
  derived queue projections in the separate date-policy pass below.

The October 12 UTC live research-index check includes M3, H3 and Music 3.0 with
newest publication date August 13. It exposes a concrete model-launch gap in the
corporate news widget without scraping full articles or downloading media.
The 15-minute polling sample extrapolates to 1.73 MB/day or 0.58 MB/eight hours
of response bodies, excluding protocol overhead and future changes. Public
review artifacts exclude raw publisher HTML and article excerpts.

Twenty warm offline parser samples measured 4.76/4.94 ms on Python 3.14.8/3.13.5,
with separately traced single-parse peaks around 0.37/0.40 MB. After 100 finite
parses, tracing retained around 2.2 KB; this does not establish process RSS or no
long-session leaks. These page formats are not stable APIs. Permalink-derived
identity cannot preserve flags through a publisher URL move, and complete
research/news indexes do not cover every product/API launch.

The public verifier runs 634 tests on both runtimes, self-tests, the 29-source
public audit, contact-free seven-issuer SEC preset and controlled import/source
budget/badge smokes from a fresh allowlisted extraction. Seven WAL-only tests
intentionally skip on unpatched SQLite. Source rendering uses generated excerpts
through the actual parser/cache/queue/draw path, not native Ghostty. The legacy
mock backoff test now derives its provider count, without changing the real
three-pending-source admission budget.

Native Ghostty remains app-policy blocked, without retry or bypass. No private
configuration, original cache, account/credential, schedule, alert, commit or
push was accessed or changed. The full goal remains active, including native
usability/media, broader model/financial and expert coverage, Reddit filtering,
closed-app collection/alerts and long-session resources.

## Consistent publication dates and transactional cache upgrades

- [x] Reproduce the machine-timezone dependency against the exact public
  predecessor: a supplied day displayed as `17h` in Los Angeles but `1d` in UTC.
- [x] Preserve explicit offsets, use UTC for missing-offset ordering, retain
  supplied day strings and calendar-day labels, and include overlapping UTC days
  in Today without fabricating publication hours.
- [x] Keep exact cutoff inclusivity and existing unknown/future-date inclusion;
  test day-end exclusivity, rollback, duplicate membership, badges, flag deltas,
  filters, complete own bodies and Today-search invalidation.
- [x] Upgrade derived metadata from validated summaries without reading bodies;
  fallback only for missing/corrupt summaries. Include hidden records for safe
  restoration. Original JSON, flags, order and last-good HTTP metadata stay intact.
- [x] Wrap schema/index/trigger changes in an explicit transaction and close the
  connection on failure or interruption. Replace only recognized reserved
  definitions; preserve custom indexes and roll back unfamiliar definitions.
- [x] Fix the existing trigger that could invalidate an identical rebuilt
  summary. Verify repair/reopen idempotence and interruption rollback.
- [x] Preserve the latest supplied publication string on successful snapshots;
  show unknown legacy precision and a full-refresh recovery notice instead of
  trusting an old locally interpreted float. Flags do not invalidate this field;
  original content mutations do. Conditional/identical reuse cannot bypass repair.
- [x] Add 23 offline regressions; run all 657 tests on Python 3.14.8/SQLite 3.53.4
  and Python 3.13.5/SQLite 3.49.1 with ResourceWarnings treated as errors. Seven
  WAL-only cases intentionally skip on the unpatched runtime.
- [x] Inspect eight actual reader/health draws at 96/180 columns in one batch;
  UTC and Tokyo cells match. Generated colors/data are not native Ghostty proof.

The 5,000-record generated migration preserved original-record/flag and
last-good-source-state hashes across LA creation and Tokyo upgrade. Valid
metadata rebuilding read zero original bodies and used about 27 KB of traced
Python peak allocation. The traced projection pass took 337/404 ms on the two
runtimes; schema replacement took about 14 ms. Repeat upgrades changed zero
rows. Missing-summary legacy caches still need original-record reads, and larger
archives have larger one-time startup migration costs.

Cold counts took 20–22 ms; the first clock boundary crossed exactly timed posts
and took 11–14 ms including the Today recount. Subsequent idle samples were
0.02–0.06 ms. These are finite offline observations, not native input latency or
long-session memory proof. The new metadata/index used 128 KiB of additional
logical pages; the file grew about 1.39 MiB including reusable free pages from
index replacement. No vacuum or destructive compaction was performed.

The fixture's Today total stayed 3,530 while its membership hash changed:
day-only records were correctly included and previously local-interpreted
naive datetimes corrected. Equal counts alone would have concealed this error.
The date policy is a convention for missing publisher timezone information,
not evidence of exact launch times. The source parser identity bumps once so
old snapshots can obtain trustworthy last-fetch metadata on a full response.

Native Ghostty remains app-policy blocked; no retry or substitute native proof.
No private configuration, original cache, accounts, credentials, schedules,
alerts, commits or pushes were accessed or changed. The full goal stays active.

## Read-on-leave page reuse

- [x] Measure the synchronous read-action-to-draw path against the exact public
  predecessor using generated 5,000/15,000/50,000-record archives and 29 sources.
- [x] Retain bounded non-Unread pages after explicitly read-only mutations,
  refresh their cached member flags through indexed metadata only, recompute
  duplicate read state, and rekey page/anchor generations without changing bodies.
- [x] Rebuild Unread membership/representatives normally. Save/hide/content/filter
  changes, cold counts and stale generation/clock snapshots keep existing fallbacks.
- [x] Recalculate affected page costs, enforce page/byte caps after retention,
  preserve gallery choices, close metadata cursors and release page references.
- [x] Add 17 regressions covering full/partial/older duplicates, read/unread,
  filters, saved exceptions, source/mail/media/raw views, forward/reverse anchors,
  clock rollback safety, error recovery, smaller/disabled budgets and closure.
- [x] Exercise raw arrow and SGR click/wheel bytes through the actual input loop;
  leaving a post reads only the previously displayed post, not skipped posts.
- [x] Run the dual-runtime suite and finite resource probes; inspect six
  before/after input pairs at 96/180 columns in one render batch.
- [x] Correct the old paging benchmark's stale 21-write assertion: a changed
  snapshot now has one publication-provenance invalidation plus its replacement.

At 50,000 generated records, the twelve-sample median Today read-to-draw path
fell from 182/196 ms to 4.0/5.2 ms on Python 3.14.8/3.13.5. It reloaded zero
pages/rows rather than twelve pages/3,840 decoded members. Original-record/flag
and count hashes matched before/after at all three archive sizes. These measure
Python/SQLite work and GridWindow drawing, not native Ghostty wheel latency/FPS.

Unread still reloads its changing membership: the same 50,000-record fixture
took 107/133 ms after this change. Cold full counts remained about 166–167 ms.
Those separate synchronous costs are not fixed by this pass and remain next
performance targets; no claim of universally smooth input is made.

After 30 warmups, 500 read-toggle cycles retained seven pages within the existing
four-MiB/eight-page cap. Native SQLite allocator samples stayed at about
814/761 KB on the two runtimes; traced Python current allocation fluctuated to
about 11 KB at cycle 500, with peaks of 136/333 KB. Cached page references all
released on close. This is a finite fixture, not process RSS or long-session
leak proof. No new worker, account access, network request or cache schema was
introduced. Original/private caches and configuration remain untouched.

The worktree suite passes 674 tests on both runtimes with ResourceWarnings as
errors; seven WAL-only cases intentionally skip on older SQLite. The review
bundle verifier repeats the suite, source/import/burst/badge/clock/paging/read
smokes and actual input captures from an exact public extraction. Native
Ghostty remains app-policy blocked, and the full goal stays active.

## Indexed Unread paging and bounded metadata members

- [x] Compare shared scopes, window ranking, ordered scans and separate duplicate probes on generated archives.
- [x] Reject candidate SQL plans that exceeded a bounded experimental statement budget.
- [x] Add one transactionally initialized read-order index; preserve original rows, flags and custom indexes.
- [x] Use indexed first/adjacent Unread pages with forward/reverse range seeks and full duplicate eligibility.
- [x] Retain shared full-scope paging for deep OFFSET jumps after its ordered prototype regressed.
- [x] Bound selected-member access by canonical story or integer row ID instead of a mixed OR scan.
- [x] Add sixteen regressions covering full-window parity, filters, source subsets, tie/date edge cases, migrations, metadata limits and real raw-input flow.
- [x] Verify 66 paired generated flag/frame, key-page and import observations across Python 3.14.8/3.13.5.
- [x] Check 500 repeated Unread read/reload cycles per runtime and release cached member references on close.
- [x] Inspect one batched set of six Unread input-loop before/after pairs at 96/180 columns.
- [ ] Validate actual Ghostty input latency and sustained process memory; app-policy restrictions still prevent native review.
- [ ] Build the user-approved topic collections, each opening a combined feed with optional individual source children.

The largest final read-to-GridWindow medians fell from 122.3/129.2 ms to
11.9/13.8 ms on Python 3.14.8/3.13.5. No supplied body was truncated or replaced,
and original/flag/count hashes matched. Key-page probes use a separate complete
window-ranking oracle. The input-loop cases confirm that leaving Post 0 marks
only that post read; a wheel jump shows Post 3 while skipped posts stay unread.
Captures use generated content and example terminal colors, not native Ghostty.

The tradeoff is about 1.98 MiB of index pages at 50,000 generated records in
the build exposing dbstat, plus extra import writes. The 1,287-record import
samples added about 10–13 ms, and 120-record imports added 0.08–0.15 ms.
Deep offsets are not uniformly faster; final cold counts remain about 156 ms.
Large timestamp/duplicate buckets, import work and prefix restoration still
need investigation. Sampled SQLite allocated bytes stayed constant during
500 reload cycles; traced Python retention varied rather than growing steadily,
and cached member references were released. Neither counter is total RSS or
an hours-long leak proof.

Source organization is now decided: topic groups with merged streams. This
performance phase does not change the sidebar, source identities or configured
membership. Private configuration/cache, credentials/accounts, source requests,
schedules, commits and pushes were not used. The full goal remains active.
Impeccable's measured optimization and bounded finish guidance preserved the
existing terminal interface; the new source organization is the next UI phase.

## Coverage ledger and next work

| Requirement | Current evidence | Still missing |
| --- | --- | --- |
| Major model releases | Direct OpenAI/DeepMind/Mistral RSS with complete supported response ingestion and malformed/over-limit failure isolation, Anthropic/Meta/Kimi/Cohere indexes, MiniMax news plus live-verified research/publication cards, DeepSeek/Qwen repository metadata, live OpenAI/Gemini/Grok/Mistral/DeepSeek API changelogs, Z.ai model release notes, verified headless collection, default unread-history protection and timezone-independent publication precision | Remaining labs/product/API-only releases, including MiniMax changes outside research/news; an enabled closed-app schedule and alerts; publisher rolling windows/pagination and unsupported content omissions |
| Major AI financial updates | Techmeme, NVIDIA news, FT AI summaries, lab announcements including MiniMax news, live AMD/Intel/Meta investor RSS, Microsoft press releases, Alphabet/Amazon/Oracle investor metadata, live-verified NVIDIA/AMD/Intel/Microsoft/Alphabet/Amazon/Meta SEC metadata configured locally with readable 8-K categories, and contact-free optional Oracle/Broadcom filing additions | Private opt-in for new issuer sources, Broadcom press-feed access, remaining issuers, extracted outcomes/figures, transactions/private funding, detecting publisher omissions, and durable alerts |
| Expert agent-workflow tips | Simon's workflow feed, Mollick's blog, Claude Code updates, current claude.dev RSS, and live-checked free FxEmbed RSS for Boris, Thariq, Pete and Mollick | Complete X coverage, replies/threads/history, other authors and continued third-party availability; Pete's quiet blog remains optional |
| Fewer unwanted Reddit posts | Reversible rules with explanations and saved exceptions | Actual useful/unwanted examples; flair absent; default rules matched zero live posts |
| Responsive interaction/media | Bounded source/image/comment backlog, independent refreshes, one source result per UI turn with manual intent preserved and all-source progress during navigation, worker-prepared complete imports with owner-thread batched atomic writes, paged metadata queues and incremental flag/source-refresh counts with duplicate closure and full-recount fallback, indexed target/prefix selection restoration, complete bodies on demand, byte-bounded body/derived/page/match caches, one active reader and cancellable compact-ID search, streamed SQLite rows, indexed small-refresh writes, finite archive/disk/paging/selection/import/burst/badge probes, curses PTY and draw regressions | Native Ghostty input latency/gestures/FPS/aspect ratio, hours-long mixed-media profiling, individual synchronous SQL/recount cost and total work across extra turns, full-recount/deep-jump/prefix growth, and protected-row/disk/active-body/search-result limits |

Healthy fetching is not proof of "never miss." HTML indexes have no stable feed
contract; creation timestamps are not release dates. Do not mark the full goal
complete based on source count or passing parser tests.

- [ ] Establish real useful/unwanted Reddit examples and tune source rules;
  the current feed does not provide flair and default rules matched no posts.
- [ ] Continue model-announcement coverage for remaining labs and product-only
  releases; repository metadata, API notes, and partial indexes do not cover every launch.
- [x] Add HTTP-validator reuse for unchanged public feeds/indexes, with tests
  preserving cached items and health semantics on a 304 response.
- [x] Remove silent RSS/Atom entry truncation and reuse validated identical full
  RSS snapshots without item-row rewrites; keep full-response resource limits explicit.
- [ ] Broaden primary AI funding, earnings, and filing coverage. AMD/Intel/Meta investor
  RSS, Microsoft press releases, and Alphabet/Amazon/Oracle metadata are connected; the original seven-issuer
  SEC watchlist is configured locally, with live-verified optional Oracle/Broadcom additions. Private funding and additional
  companies remain uncovered. NVIDIA's corporate-
  category feed returned old entries and its investor feeds returned HTTP 403;
  neither is added as a separate financial default.
- [x] Add a free, best-effort route for Thariq, Boris Cherny, Pete and Mollick's X posts.
  Mollick's blog and claude.dev remain connected; Pete's quiet blog is no longer an active default.
- [ ] Verify continued free-feed availability and useful expert coverage;
  other authors, reply/thread completeness and rolling-window omissions remain open.
- [ ] Decide whether scheduled collection while closed or background alerts are
  worth the extra process/network use. The bounded collection command is ready;
  no monitor or scheduled task has been created.

## Topic collections and source navigation

Approved by Hanwen: topic groups with combined feeds, October 12, 2026.

- [x] Separate Reading, Collections, Personal and Tools without changing pane geometry.
- [x] Collapse the 29 public defaults into four combined topic feeds; leave Reddit standalone.
- [x] Expand sources with Space or the disclosure marker; preserve pane arrows and Tab/Shift-Tab.
- [x] Skip headings/hidden children during arrows, wheel, Home/End and source clicks.
- [x] Count distinct visible unread stories per collection, not summed source badges.
- [x] Scope topic read/save/hide, full-body search and manual refresh to its members.
- [x] Preserve source IDs, original cache rows, own article bodies, filters and read/save/hide flags.
- [x] Inherit only matching public catalog display groups; respect explicit local grouping/standalone overrides.
- [x] Keep collapsed sources fetching normally; Mail includes all configured Gmail sources.
- [x] Add 41 regression tests covering metadata, queries, budgets and actual raw input/draw transitions.
- [x] Replace integration-test flat-sidebar position assumptions with identity-based real SGR selection.

Worktree checks passed 731 tests on Python 3.14.8 and 3.13.16 (both SQLite 3.53.4),
with ResourceWarnings treated as errors. The older SQLite 3.49.1 runtime has
seven intentional checkpoint-policy skips. Exact public-bundle verification is
recorded in the separate review artifact, not implied by these worktree checks.

The four topic counters share the existing metadata/count projection; no new
database, persistent index, worker pool, polling request or media transfer is
added. Existing metadata pages remain bounded to 8 pages/4 MiB; complete bodies
remain on demand in the original cache. Topic names/source IDs are bound SQL
values; group labels cannot inject terminal control characters.

Finite 5,000/50,000-record, 29-source probes verified global badge parity,
independent window-ranked topic pages, full recount parity after flag changes,
unchanged data/IDs/save/hide fields, and zero article-body reads during metadata
navigation. Each fixture performed 20 page-switch/read cycles across four topics.
The new topic windows retained about 1.0–1.1 MiB under the existing cache cap;
sampled Python peaks were about 1.5 MiB during the finite loops. This is not a
process-RSS measurement, long-session stress test, or proof of zero leaks.

Topic badges add measured cold-query work: roughly 2–4 ms at 5,000 records and
28–51 ms at 50,000 records, versus the preceding public bundle on these local
probes. Warm badge lookup performs no SQL. First topic-page key queries measured
2.6–4.3 ms at 5,000 and 26–39 ms at 50,000 records. They do not measure initial
counts, decoded rows, terminal output or native event-to-screen latency. Other
checks ran on the same machine; these timings are observations, not hard bounds.

Rendered review: 12 actual input/draw cell captures at 96/180 columns and
12/24 rows, including collapsed/expanded groups, child/combined readers and
conditional Personal. Example colors illustrate the existing terminal styling;
no user theme, native Ghostty graphics or live inbox/feed behavior was inspected.

## Quarterly-results coverage and view scope

- [x] Label Today `24H + UNDATED` and collections `ALL DATES`, without renaming configured topics.
- [x] Add four-quarter NVIDIA results metadata in Business & finance, independent of its general news feed.
- [x] Ignore fiscal/catalogue dates as publication dates; label the fiscal period and retain undated notices.
- [x] Use one bounded public request per refresh; never download PDF figures, transcripts, charts or webcast.
- [x] Preserve stable notice IDs, read/save/hide state and own body on refresh; changed schemas retain cache.
- [x] Add 13 regressions for parser limits, strict links, dates, state, raw source interaction and scope labels.

October 12, 2026 live verification: the general NVIDIA RSS was healthy with
20 recent mixed newsroom/blog items, but no results notice in that snapshot.
The old guessed investor press-release page returned 404, while the advertised
investor home/quarterly-results pages remained public. The financial widget's
public FinancialReport GET returned four recent quarters in 17,858 decoded bytes.
The real `--refresh-once` collector successfully cached those four notices into a
disposable test database. No private configuration, original cache, account or
credentials were opened. General-news health does not prove financial coverage.

The catalogue's FY2027 Q2 `ReportDate` was June 30, 2027, although its linked
results notice was already published. The adapter deliberately does not use
that date, a fiscal-year guess, or fetch time for the age badge. Future empty
catalogue placeholders do not become announcements. The source covers the four
most recent supplied quarters, not all financial news; older cached notices
retain the existing archive policy. At the sampled size, four polls/hour read
about 70 KiB of decoded metadata, not a measured compressed wire count.

The live claude.dev RSS had 15 entries and already included Thariq's writing.
This verifies one existing expert-writing route, not his or Boris's X timeline.
Direct X access, private-company funding coverage, closed-app collection/alerts,
native Ghostty performance and full “never miss” coverage remain unachieved.

Worktree verification: 744 tests passed on Python 3.14.8 and 3.13.16, with
ResourceWarnings as errors. Six generated actual draw/input cell captures at
96/180 columns were reviewed as a batch. Reader/media geometry and native-theme
color calls are unchanged; screenshots are not native Ghostty proof.

## Bounded image preparation and retained files

- [x] Measure full-resolution conversion before changing preview preparation.
- [x] Resize large images to a 1,600-pixel longest edge before PNG encoding,
  retaining aspect ratio and small-image resolution; reject inputs over
  8 MiB/24 megapixels and prepared PNGs over 8 MiB.
- [x] Bound the session image cache to eight entries and 24 MiB; protect the
  displayed file from completed prefetch jobs and normalize macOS path aliases.
- [x] Publish validated previews atomically and clean staging on download,
  metadata, conversion and thumbnail failure/timeouts. Keep prior valid files.
- [x] Prepare downloaded video posters through the same bounded converter;
  disable inherited yt-dlp config and remove its full-size PNG preconversion.
- [x] Add 20 regression tests, including real sips aspect/no-upscaling checks,
  byte eviction, alias/pinning, failure cleanup and real curses/PTY arrow/wheel
  navigation during an image failure. Add an offline fixture benchmark.

October 12, 2026, three actual local preparation samples per generated fixture:
the 4,832,298-byte 4,800×3,200 JPEG became a 45,155,241-byte PNG before and a
3,920,363-byte 1,600×1,066 PNG after. Median preparation fell from 1,666 ms to
461 ms. Portrait, panorama and small transparent fixtures retained aspect ratio
and the small image's original dimensions. These are synthetic/local sips
measurements, not a live-feed latency, native Ghostty FPS or GPU-memory claim.

The retained PNG budget excludes files being downloaded/prepared by the two
active image workers. At this phase, yt-dlp thumbnail transfer had a 20-second
timeout but no measured transfer-byte cap; the following lifecycle phase replaces
that path. These changes do not bound total process memory or establish leak-free
hours-long use. Native rendering still requires verification.

## Image-helper exit and bounded poster transfer

- [x] Reproduce a real orphaned thumbnail helper after curses/PTY exit using an
  owned, nonce-labelled local child with observed live heartbeats.
- [x] Give image helpers dedicated POSIX groups and cancellable, byte-bounded
  pipe readers in the existing image workers. Stop/reap helpers and descendants
  on timeout/output failure; stop active groups on quit or exceptional UI exit.
- [x] Close the image worker and process owner before terminal cleanup, and
  unregister the completed UI cleanup callback instead of retaining it at exit.
- [x] Replace extractor thumbnail downloads with single-video JSON metadata
  and one central 8 MiB, public-destination/redirect-checked poster fetch.
- [x] Cap helper stdout/stderr at 1 MiB/64 KiB; prevent new work or publication
  after cancellation without changing article/body identity, flags or geometry.
- [x] Add 23 regressions for real processes, deadlines, group descendants,
  output floods, weak-reference release, posterior HTTP byte/address checks,
  metadata selection, PID-reservation before reaping, macOS exited-group signal
  denial versus live failure, cancellation boundaries,
  and ordinary/exceptional PTY exit.

October 12, 2026 actual local reproduction: before, the dashboard exited with
code zero but the diagnostic child continued producing heartbeats. After, the
same probe exited in 13 ms and the child's heartbeat stopped. This is one local
exit sample, not a general startup/navigation speedup or native Ghostty proof.
The tests also exercise two active children and a descendant whose parent has
already exited. No live platform, account, private config/cache or paid API was
used. An installed yt-dlp synthetic-info check verifies the metadata-only CLI
path; it is not proof of live YouTube/Reddit extraction.

At this phase's end, Python HTTP requests were not interrupted mid-read. The poster's body
is byte-bounded, but upstream video-metadata page transfer bytes are not measured
or globally capped. The later cancellable-image-HTTP pass below resolves the
image-read cancellation gap, not the extractor-page byte limit. Native video/FPS,
long-session RSS, source-quality coverage,
closed-app collection and the complete never-miss requirements remain open.

## Selected-post image priority

- [x] Measure image-command delay when two old thumbnail helpers occupy the pool.
- [x] Keep selected/next-two post preparations, cancel only off-window helper
  groups and reject obsolete queued preparations before launching work.
- [x] Make stop requests idempotent while a signalled helper is exiting; do not
  treat supersession as a permanent image failure or prevent a later retry.
- [x] Release per-job tokens on completion; retain only the current interest
  window and existing two active/three pending job bounds.
- [x] Add 12 regressions for retained nearby work, stale admission, cancellation
  boundaries, repeated signals, retry, token release, arrow/wheel priority and
  the explicit limitation that existing Python HTTP reads are not interrupted.
- [x] Add a reproducible offline image-priority benchmark with return navigation.

October 12, 2026 controlled before/after: two local 1.5-second metadata helpers
ran while raw input jumped to post nine. Its own body appeared in 6–7 ms in both
versions, but its image command took 1,858 ms before and 221 ms after. Before,
both obsolete helpers completed; after, neither did. This uses actual helper
processes, sips and curses/PTY with a bounded HTTP stub, not native Ghostty,
network latency, or an average speedup guarantee. Regressions use 2.5-second
helpers and verify that returning to a cancelled post has no unavailable error.

At this policy phase's end, an admitted Python HTTP read could not be interrupted;
two such reads could still delay the latest image until they finished or timed out.
The later image-HTTP pass below resolves that specific image-worker gap.
Native playback/FPS, real long-session memory, source-quality effectiveness,
expert/X authority, closed-app delivery and full never-miss coverage remain open.

## Cancellable image HTTP completion

- [x] Finish the previously in-progress stateless HTTP child using the existing
  shared fetch policy; no duplicated HTTP client, private-address bypass switch,
  account/config/cache loading or terminal output is introduced.
- [x] Send bounded JSON requests through nonblocking stdin, transfer binary
  results with an 8 MiB cap and keep metadata stdout at 1 MiB / stderr at 64 KiB.
- [x] Exercise real held-body HTTP reads: supersession and q disconnect their
  clients, release workers and discard staging without waiting for response
  completion. The selected image prepares while old bodies remain withheld.
- [x] Add 28 regressions for binary EOF/pipe cleanup, request schema/byte caps,
  production private-address rejection, inherited gzip/size policies, real
  redirect/oversize responses, deadlines, raw arrows/wheels and q shutdown.
- [x] Add an owned-loopback benchmark with a controlled blocking baseline;
  record both command latency and actual old-client disconnect observations.

The controlled localhost probe held two old bodies for 1.5 seconds in the
blocking baseline. Matched arrow input produced selected body output in about
7–10 ms; the selected image command was 1,594 ms before and 231 ms with managed
cancellation. In the
managed run both old clients disconnected, the bodies were never released,
and workers closed with no image error. This is a finite HTTP/sips/PTY
measurement, not a historical whole-app replay, live public-network speedup,
native input-to-paint result or average performance guarantee.

The stateless child reuses the existing TLS/public-address/redirect policy and
wire/decompression caps; real tests only use an owned loopback origin admitted
by a test-only bootstrap. Production still rejects loopback/private addresses.
The policy has not been upgraded to connection-level DNS pinning. Source and
comment fetches and upstream metadata-extractor transfers remain unchanged.
One fast plaintext-localhost fetch took 20 ms directly and 221 ms through a
cold managed child. This is one overhead sample, not a public-network estimate.
Cold child startup and transient memory are costs, not global RAM guarantees;
extracting the shared low-level HTTP policy from dashboard imports is a possible
next performance step, preferable to maintaining a second fetch implementation.
Native Ghostty/media, long-session RSS, source-quality effectiveness, free X
coverage continuity, closed-app delivery and full never-miss coverage remain unfinished.

## Local video startup and terminal return

- [x] Reproduce local playback with a generated silent clip and installed mpv
  in an owned controlling PTY, separately from remote extraction and accounts.
- [x] Reject missing/inaccessible local files and malformed paths before
  handing over the terminal; support ordinary paths and local `file:` URLs.
- [x] Report nonzero mpv exits and launch failures instead of always reporting
  a successful return. All three UI triggers keep the player's result message.
- [x] Restore mouse reporting, cursor and curses input modes in `finally` for
  Kitty and TCT; keep keyboard pause/stop and command input isolated.
- [x] Use one-based Kitty video positions and suppress player status/OSC/OSD
  output that can interfere with terminal graphics.
- [x] Clear old reader content and status once before inline playback; preserve
  the source/item list and controls when the frame does not fill the reader.
- [x] Add an account-free, in-memory local-video demo and regression tests for
  actual local startup, pause/resume, q return, mouse re-enable/navigation,
  missing/corrupt files, launch errors, interruption and resize failures.

October 12, 2026: a generated local clip emitted real Kitty raster frames and
TCT true-color output through installed mpv 0.41.0. Both returned on q; the
Kitty run also paused/resumed on Space. Before the fix, mpv disabled mouse
reporting without the app re-enabling it; after, the raw output re-enables both
mouse modes and a supplied SGR wheel event navigates to the next item's own
body. A corrupt local fixture reproduces a hidden nonzero startup exit and now
shows a failure status. The earlier ai_bubble filename could not be found among
top-level Downloads files; a stale path is possible, not a confirmed diagnosis
of the user's private configuration. No private config/cache was read or changed.

These are finite local player/control/geometry checks, not native Ghostty,
the user's current clip, audio, sustained FPS/CPU, or a mixed-session leak check.
Impeccable hardening guidance drove actionable failure states and guaranteed
terminal-mode restoration; the incumbent layout and theme are unchanged.

## Native media and long-session review

- [ ] Measure image placement/aspect ratio and video FPS/CPU in actual Ghostty.
- [ ] Test long mouse-scroll bursts, resizing, galleries, video stop/return,
  and keyboard reader actions with rendered screenshots.
- [ ] Profile memory over a long mixed-feed/media session. Worker/caches are
  bounded, but that is not evidence of zero memory leaks.
- [x] Measure full source/saved-body memory in a finite 2,400-article synthetic
  archive and introduce on-demand bodies without truncating complete content.
- [x] Move first full-body searching off the input loop, with cancellation,
  bounded backlog, thread-owned SQLite access, and measured controller latency.
- [x] Measure refresh cost against protected archives and a finite 1,000-refresh
  disk-growth probe, with regressions preventing archive-wide writes.
- [x] Page retained queues and search results with native badges, incremental
  flag counts, complete own-body checks, and finite dual-runtime measurements.
- [ ] Establish acceptable metadata, saved-row, disk-growth, and native search
  latency limits over real long sessions. Finite cache checks do not bound these.

Native Ghostty review was blocked by the computer-use tool's app policy. Do not
replace that missing evidence with claims from a PTY or a different terminal.

## Reddit retirement boundary

Reddit RSS ends November 13, 2026; remaining public API access ends March 2027,
according to the [official October 8 changelog](https://support.reddithelp.com/hc/en-us/articles/54353370049684-Changelog-October-8-2026).
The current work keeps cached posts readable and isolates failures. It does not
provide new Reddit content after upstream retirement. Devvit would require a
moderator-installed community integration and any applicable permissions;
browser export remains an unimplemented experiment. RSS-Bridge's current Reddit
adapter uses `old.reddit.com/search.json`, not RSS. That is a possible disposable
experiment, not a verified or supported replacement after retirement; no JSON
adapter, access bypass, or always-running browser scraper has been added.

## Free expert X feed trial — October 13, 2026

- [x] Respect Hanwen's no-paid-X constraint. No paid API, approval, cookie,
  login, subscription or billing integration is required by this trial.
- [x] Add Boris (`bcherny`), Thariq (`trq212`), Pete (`steipete`) and Mollick
  (`emollick`) as ordinary FxEmbed RSS sources in Workflows & ideas, polling
  20 recent posts/reposts every 30 minutes. No new process or polling service.
- [x] Keep newsletters/blogs and the removed quiet Pete-blog identity separate.
  Existing private configs are preserved; README explains copying the four blocks.
- [x] Exercise each post's own complete text/date/link/image metadata, isolated
  cache round trips, read/save/hide preservation on 404/429/timeouts/bad XML,
  HTTP 304 reuse, and cached keyboard/mouse/neighbor refresh during a stalled
  X request. Generated fixtures only; no paid service or original cache.
- [x] Replace unrelated fixed source-count assertions with topic membership
  coverage or the specific provider assertion, so catalog additions are supported.
- [x] Add an opt-in live metadata check with per-source failures, one request
  each, two concurrent checks, in-memory cache validation and subset rechecks.
- [ ] Establish continued provider availability and useful coverage. Individual
  attempts returned 20 readable posts from each author, but a later batch and
  one subset recheck returned HTTP 404 for Thariq and Mollick. Pete also failed
  once before recovering. Do not equate a successful request with reliability.

The full Python 3.14 suite passed 858 tests with ResourceWarnings treated as
errors. The 48 expert/curation/group/audit checks also passed on both installed
Python 3.13 runtimes. Self-test and the read-only 34-source catalog audit passed.
This is not native Ghostty proof or complete X, model-release, financial-alert,
Reddit-quality or long-session performance verification. MP4 enclosures are not
automatically fetched or played; opening the original remains available. The
full goal remains active, and paid X authority is not a pending requirement.

## Lean shared HTTP transport — October 13, 2026

- [x] Measure the existing child startup path before changing it, including
  byte-identical generated direct/managed responses and real HTTP/PTY wheel/q.
- [x] Extract one shared `http_client.py` implementation for the dashboard and
  image child. Do not maintain a second transport or import the app in the child.
- [x] Preserve the dashboard facade's existing callable names, exception,
  user-agent override and late-bound initial/redirect validation test seams.
- [x] Keep verified TLS and platform CA selection, public-address and every-hop
  redirect validation, redirect precondition stripping, wire/decompression caps,
  304/error response closure and metadata publication after complete success.
- [x] Close the upstream redirect response immediately when target validation
  fails. A generated response showed both facades left it open before the fix;
  the shared-handler regression now requires explicit closure on rejection.
- [x] Preserve binary stdin/stdout bounds, process-group ownership, stale-image
  cancellation, worker backlog and cached-image reuse. Renderer/video code is unchanged.
- [x] Add 12 shared-client regressions, including an import guard that rejects
  dashboard/UI/database/feed modules in the image child. Keep all 28 real/binary
  image transport tests and their exact-owned-origin-only fixture admission.

Ten paired generated plaintext-loopback reads measured median managed fetch
time of 125.9 ms before and 85.6 ms after; median direct-to-child overhead was
117.1 ms and 79.6 ms. The isolated child-import probe no longer loaded the
application modules. One matched wheel sample reached its selected image
command in 208.1 ms before and 106.5 ms after; selected text took 4.7/2.4 ms.
One q sample completed in 2.4/2.0 ms. Stale clients disconnected without releasing
old bodies, no image errors occurred, and worker/process ownership closed.

These are finite local samples with potentially warm OS caches, not averages
over public-network conditions, native Ghostty input-to-paint, TLS handshakes,
video FPS, process RSS or a long-session memory-leak proof. Existing DNS checks
are still not connection-level DNS pinning. No persistent helper service,
accounts, private config/cache, external source requests or scheduled collection.
The full Python 3.14 suite passed 870 tests with ResourceWarnings treated as errors;
the 34-source audit and self-test passed. Full-goal coverage remains incomplete.

## Personal Reddit author mutes — October 13, 2026

- [x] Recheck current public Reddit metadata before choosing a noise control.
  All 25 live posts had authors, but categories contained only the subreddit;
  existing default rules matched zero. No authors were presumed unwanted.
- [x] Add an inline `a` Author filters panel: arrows/mouse select, Enter applies,
  Esc returns. Keep the existing terminal theme and three-pane layout. Clear
  stale reader media while the panel is open; do not launch image prefetch.
- [x] Persist up to 100 personal mutes per source ID and endpoint in the local
  SQLite cache. Apply to queue/search policy without changing post flags, source
  health, HTTP state or TOML. Saved exceptions and `f` visibility are preserved.
- [x] List personal rules for undo even when no posts by that author remain.
  Restore the opening post when undo makes it eligible. Mark TOML rules as
  read-only and keep failures actionable without echoing private database errors.
- [x] Cache panel metadata/counts so arrow navigation performs no SQL or body
  reads. Add 16 regressions for persistence, failed writes, source isolation,
  grouped ownership, saved exceptions, paging, keyboard/mouse and rendered states.
- [x] Confirm one-pane left/Shift-Tab exits and explicit error/read-only controls
  in generated 96/180-column screenshots. These are actual draw cells, emulated,
  not native Ghostty screenshots. The Impeccable review kept this interaction
  inline and corrected misleading failure/read-only labels in one bounded pass.

The full Python 3.14 suite passed 886 tests with ResourceWarnings treated as errors.
The 81 focused author/source-group/queue tests also passed on Homebrew Python
3.13.16 and login Python 3.13.5. Verification used disposable data, not the user's
private configuration, Gmail credentials or original cache.

Generated in-memory archives of 1,000/10,000 rows measured opening the panel at
0.538/7.981 ms and applying a mute plus queue counts/page at 7.274/90.587 ms.
One hundred warm navigations took 2.651/2.574 ms; body reads were forbidden and
mute/undo visibility passed. These finite samples are not native input-to-paint,
cold disk, process RSS, long-session or public-network evidence. Applying a rule
still invalidates full queue counts; source-targeted invalidation is a possible
later optimization if real archive latency warrants it.

The assumption is that precise, reversible author controls are preferable to
blanket image suppression or an AI quality score for the first quality pass.
They do not identify unlabeled memes automatically; effectiveness still needs
useful/unwanted examples. No new default author rules, paid X calls, tokens,
account login, recurring collection, commits or pushes. Free expert feed
continuity, major-event completeness and native/long-session behavior remain
unverified. The full goal remains active; paid X approval is not a requirement.

## OpenAI API changelog coverage — October 13, 2026

- [x] Classify the preceding author-control phase as progress; preserve the
  complete goal and recheck current code/catalog before selecting the next gap.
- [x] Use the OpenAI Docs skill's official-source-first route to inspect the
  current API changelog and its advertised Markdown export. The advertised
  developer RSS was a 138-entry documentation catalog, with no changelog links;
  it is not substituted for release coverage.
- [x] Add `openai-api` to AI labs & APIs in the shared defaults, using one bounded
  public text-export request every five open-app minutes. No account, key,
  inference, linked documentation, scripts, weights or media requests.
- [x] Validate explicit publisher month/year/day sections and each card's own
  metadata/text. Keep all supplied notes, not the existing 100-item index slice
  or a guessed model-name subset. Reject the whole snapshot on unsupported
  structure/limits: 2 MiB response, 1 MiB text, 500 updates.
- [x] Use complete content-version IDs: additions/reordering preserve unchanged
  notes, edits become new unread revisions, and old saved/read/hidden flags are
  untouched. Same-day cards remain distinct. No publisher IDs or anchors are
  invented; Open Original opens the changelog page. Long excerpts are labeled.
- [x] Reuse identical complete validated snapshots despite absent HTTP
  validators, avoiding worker cache-row preparation and owner-thread item writes.
  Changed/incomplete responses, missing cache/date metadata and manual full
  refresh cannot take this shortcut. Successful checks still update source health.
- [x] Add 16 regressions covering complete ingestion, dates, fences, per-card
  isolation, full-note revision identity, bounds, old flags, 304/failure semantics,
  duplicate-snapshot preparation/write avoidance and real curses/PTY navigation.
- [x] Inspect generated actual draw cells at 96/180 columns. Existing reader,
  input, image geometry and video player code remain unchanged; captures are
  emulated, not native Ghostty screenshots.
- [x] With Hanwen's explicit opt-in, append only this source to the private
  configuration. Verify the original bytes, settings, source order and 0600
  permissions remain unchanged. Verify only `openai-api` through that config
  with a disposable disk cache; 179 notes imported, no other source requested.

Current public defaults: 35 sources. Full Python 3.14 suite: 902 passed, with
ResourceWarnings treated as errors. Both Python 3.13 runtimes passed 130 focused
OpenAI/release/RSS/HTTP/source-group checks. The source audit, self-test and diff
whitespace check passed. Initial test-only mistakes (checking other titles in
the whole draw grid and calling a nonexistent helper) were corrected before
these successful final runs.

Finite production reads ingested all 179 exported date headings, newest October
8, 2026 and oldest October 6, 2023. Each response was 74,650 decoded bytes.
The final two-read check returned the same validated snapshot without HTTP 304;
its successful health commit performed zero item writes. The generated
in-memory initial cache round trip in that live check took 15.113 ms. This is
not a cold-disk/native-input or hours-long memory benchmark; it does not measure
wire bandwidth, and the network still fetches the export on normal checks.

The official text-export source contract and lack of per-entry IDs informed
the adapter and explicit revision semantics. Public tests/benchmarks do not use
private credentials or the original cache. The separately approved config
append and selected-source collector check do not authorize other source
requests, original-cache mutation, accounts, recurring jobs, commits or pushes.
The private config/cache and raw publisher HTML remain excluded from public
review artifacts. Other labs, complete financial coverage, continued free X
availability, closed-app collection/alerts and native/long-session verification
remain open; the complete goal is active, not achieved by the new source count.

## Incremental author-mute badges — October 13, 2026

- [x] Keep the full dashboard goal active; treat OpenAI API coverage as progress.
  Choose the full-archive recount after a personal author rule as the next
  performance issue. No additional source, paid X, account or private-config
  authorization is inferred from the previous opt-in.
- [x] Capture unsaved/unhidden posts by the selected source's author and the
  complete canonical-link duplicate closure across configured sources. Keep
  only aggregate counts and bounded policy parameters in the temporary snapshot,
  not bodies or an archive-wide Python story list. Reuse existing badge deltas.
- [x] Update physical, virtual and topic badges after the preference commits.
  Preserve saved exceptions, title/category rule priority, dates, media/mail
  membership and duplicate/read semantics. Invalidate pages/searches to prevent
  stale content or filter reasons. Original item JSON and flags are unchanged.
- [x] Retain a full recount for cold/stale snapshots, additional database writes,
  structural policy changes or author/duplicate scopes covering at least half
  the raw configured archive. Both mute and undo use targeted counts when safe.
  A pre-count failure cannot reject a valid preference; an after-count failure
  discards stale badges/pages without misreporting or reapplying the committed
  rule. The UI performs this sequence synchronously on its cache-owner thread.
- [x] Add one guarded partial source/author/story index for valid unsaved,
  unhidden projections. Share the projection version with the author panel;
  close its metadata cursor explicitly. Unknown reserved definitions abort
  initialization without replacing them or partially migrating data.
- [x] Add 17 regressions covering both delta directions, no-op/expired rules,
  normalized policy forms and virtual rank offsets, same/cross-source duplicate
  closures, saved/hidden/read state, topics, dates, no-body SQL authorization,
  indexed scope, fallback, migrations, finite snapshot release and actual
  controller recovery. Existing PTY author tests remain in the focused suite.
- [x] Run sequential generated-cache before/after probes with identical item
  and count hashes. For each of Python 3.14.8 and 3.13.5, three mute/undo pairs
  used 28-source disk caches with a fixed 100-post Reddit source. Complete action
  time includes snapshot capture, durable preference commit, badges, first page
  and panel refresh, not just the targeted SQL.
- [x] Check generated 96/180-column author-panel draw cells. The renderer, media
  and panel navigation remain unchanged. Screenshots are emulated Menlo/palette,
  not native Ghostty. No additional visual redesign was made.

Complete mute/undo medians fell from 41–42 to 8–9 ms at 5,000 records, 114–118
to 10–11 ms at 15,000, and 376–384 to 14–15 ms at 50,000. Original records,
summaries, order, flags and each badge matched; supplied-body reads were
forbidden. The new derived index used 3.10 MiB at 50,000 records on the SQLite
build with `dbstat`; older SQLite did not expose that measurement. Startup/index
maintenance has a cost and was not timed in these warm-action samples.
The separate dominant-author fixture deliberately keeps a full recount:
10,000 rows measured 51.212 ms after versus 48.037 ms in the fresh earlier
baseline sample. This is not a universal speedup or constant-time guarantee.

Twenty complete-action memory cycles per fixture released every consumed
snapshot, kept decoded pages within the existing 8-page/4-MiB limit and sampled
native SQLite allocations constant. Traced Python retention increased about
13–14 KiB, with peaks below 0.29 MiB; no flat baseline or zero all-day leak claim
is made. These finite generated results do not establish native input-to-paint,
cold-disk, process RSS, video performance or live-feed continuity.

The full Python 3.14 suite ran 919 tests: 910 passed and nine owned-loopback
image HTTP tests were skipped by sandbox socket restrictions. Those same nine
tests subsequently passed with local-network permission, no skips or failures.
ResourceWarnings were treated as errors. Both Python 3.13 runtimes passed the
98 focused author/count/group/migration/refresh checks with zero skips; the
self-test, 35-source public configuration audit and whitespace check passed.
Initial test-fixture expectations and two incorrect test selector names were
corrected before successful final runs; they were not dashboard defects.

Only public sources and generated evidence are packaged. No original cache,
Gmail account, credential, private configuration or network publisher was used
for this phase; no commit, push, recurring job or new default author rule was
added. Free expert-feed continuity, other labs, financial completeness,
closed-app collection/alerts and native/long-session verification remain open.
The complete goal remains active.

## Direct Mistral and DeepSeek API notes — October 13, 2026

- [x] Classify the author-mute performance phase as progress and keep the whole
  goal active. Revalidate current providers: Gemini was already connected;
  Mistral only had its news RSS and DeepSeek only repository metadata.
- [x] Inspect official publisher documentation and bounded production reads.
  Mistral advertises a dated Markdown changelog in its `llms.txt`; the export
  supplies explicit ISO dates. DeepSeek's live Docusaurus changelog had newer
  2026 releases than the search snapshot, so the live page is authoritative.
- [x] Add `mistral-api` and `deepseek-api` to shared AI labs/API defaults, polling
  every 15 minutes. Do not edit private configuration without the separate
  opt-in. Both sources are free public documents, not inference/model APIs.
- [x] Parse every supported date/card, not an arbitrary first 100. Mistral groups
  all changes for one supplied day; DeepSeek preserves heading-local dates and
  supplied anchors. Validate explicit publisher dates, complete sections and
  duplicate links. Bound responses at 2 MiB, text at 1 MiB and collections at
  500; failures remain visible and retain cached content. Label 8,000-character
  excerpts. No scripts, linked pages, images or model weights are fetched/run.
- [x] Hash complete content before shortening. Unchanged notes retain identity
  across additions/reordering; edits appear as unread revisions, while older
  read/save/hide records keep their flags. Do not invent Mistral section links.
  Source notes have their own selected body and existing API UPDATE controls.
- [x] Reuse complete-snapshot digests and HTTP validators. Identical snapshots
  skip preparation and item writes. Leave existing Gemini/Grok/OpenAI/Z.ai
  parser behavior and the terminal renderer/media/input code unchanged.
- [x] Add 17 regressions for collection completeness, nested/same-day content,
  date/anchor boundaries, fences, encoding/resources, revision IDs, saved/read/
  hidden preservation, 304/identical responses, failed-refresh isolation and
  actual PTY navigation. A failing incomplete-HTML case exposed parent-close
  recovery; DeepSeek now requires its article's explicit close, with a passing
  regression. A temporary-directory guard correctly rejected the initial live
  probe output path before any request; the verified retry used the actual
  system temporary directory without weakening that guard.
- [x] Inspect generated 96/180-column screenshots for both providers. These are
  actual reader draw cells with synthetic data and an emulated palette/font,
  not native Ghostty screenshots. No visual redesign was needed.

The finite production two-read check ingested 58 Mistral days (October 6, 2026
through January 11, 2024) and 22 DeepSeek cards across 21 dates (September 10,
2026 through May 17, 2024). An independent heading inventory matched each
collection and the supplied DeepSeek links. Decoded response sizes were 14,692
and 48,079 bytes. The compared Mistral HTML page was 1,521,864 decoded bytes;
normal polling uses only the small export. Wire bandwidth was not measured.
Mistral's second read returned HTTP 304. DeepSeek's second response was identical
HTML; both successful health commits performed zero item writes. Initial
in-memory cache round trips were 5.372/2.024 ms, not cold-disk or native latency.

The actual selected-source `--refresh-once` command attempted only these two
sources and imported 22/58 notes into a disposable disk cache. No failures,
timeouts or additional source requests occurred. Original private cache/config,
Gmail and credentials were not read or mutated in this phase.

The full Python 3.14 run covered 936 tests: 927 passed and nine owned-loopback
image tests were skipped by sandbox socket restrictions. Those same nine
subsequently passed with local-network permission. ResourceWarnings were treated
as errors. Both Python 3.13 runtimes passed 122 focused note/HTTP/group/audit
checks with zero skips; the self-test, 37-source public audit and whitespace
check passed. Exact isolated public-artifact verification is separate.

The publishers' official formats informed the ingestion contracts; these are
not complete-release APIs or a guarantee of future availability. This phase
does not cover every lab/product/financial event, replace retired Reddit access,
prove continued free X coverage, install a closed-app schedule/alerts, or verify
native video/input and hours-long memory behavior. No paid calls, accounts,
recurring jobs, commits or pushes were added. Full goal status remains active.

## Oracle investor news and additional primary filings — October 13, 2026

- [x] Treat the model-note phase as progress and keep the entire goal active.
  Inspect current financial sources before choosing gaps: Oracle/Broadcom were
  absent from the shared news catalog and optional filing preset.
- [x] Check publisher-advertised routes through the production reader. Broadcom's
  advertised Financial News RSS returned HTTP 403. Do not add a broken default
  or a challenge/cookie/login workaround; record the press-feed coverage gap.
- [x] Verify Oracle's public investor-news category against its page and linked
  Q4 widget, read only as text. Its unauthenticated metadata route returned 50
  notices. Reuse the existing bounded adapter with Oracle's own origin/detail
  prefix; do not use the public page key, run JavaScript or download articles.
- [x] Add Oracle Investor News to shared Business & finance defaults at 15-minute
  cadence. No title-keyword exclusions or AI-relevance inference. Publisher IDs
  retain read/save/hide state through title/link corrections; local clock dates
  remain day precision rather than guessed timezone instants.
- [x] Verify current SEC identities for Oracle (`0001341439`, ORCL) and Broadcom
  (`0001730168`, AVGO) from issuer/SEC sources and live submissions metadata.
  Extend the contact-free optional filing preset from seven to nine issuers,
  preserving original blocks/order/settings. New blocks select 10-K/10-Q/8-K
  families and amendments, limit 30, and poll hourly. No private opt-in is assumed.
- [x] Add three Oracle regressions for exact route/category/origin/prefix binding,
  retained read/save/hide state, and invalid sibling-link failure isolation.
  Extend existing investor/PTY/validator tests to all three metadata providers
  and issuer binding tests to all nine filing presets.
- [x] Add a finite opt-in production check with independent publisher inventory,
  exact CIK/ticker validation, cache round trips and revalidation. Use the contact
  previously approved for SEC only in request headers/environment; never print
  it or place it in the public preset, cached metadata or review artifact.
- [x] Verify actual selected-source collection into a disposable disk cache:
  three requests, 50 Oracle investor headlines and 30 matching filings each for
  Oracle/Broadcom, no failed/timed-out/deferred sources or other source requests.
- [x] Inspect generated 96/180-column news/filing reader cells. Headline-only
  notices do not borrow another item's body; filing metadata stays with its own
  report, and bottom link actions remain. These are emulated, not native Ghostty
  screenshots or reported financial results. No renderer/media/input changes.

The finite two-read production check used 54,584 decoded bytes for Oracle's
recent-50 investor window (September 12, 2026 through June 13, 2022). Revalidation
returned HTTP 304 and its unchanged health commit wrote zero item rows. Each
SEC full response was 158,606/159,933 decoded bytes, returning 30 selected reports
with correct issuer/ticker bindings and unchanged parsed metadata on the second
read. SEC supplied no reusable validators in these samples; the second reads
still downloaded their bodies. No financial reports, exhibits or media were
fetched. Initial in-memory cache round trips were 2.626/2.650/2.067 ms, not cold
disk, native latency, wire bandwidth or a sustained-use measurement.

The 939-test Python 3.14 full run had one existing mouse-wheel image-priority
shutdown-marker timeout and nine sandbox loopback skips. The timeout's specific
case passed on its isolated 1.100-second rerun; its cause is unconfirmed and the
full run is not reported as clean. Those same nine loopback image tests passed
with local-network permission. Both Python 3.13 runtimes passed 130 focused
investor/filing/HTTP/group/audit tests with zero skips. ResourceWarnings were
treated as errors; the self-test, 38-source public audit and whitespace check
passed. Isolated exact public-snapshot checks are recorded separately.

This is source coverage progress, not proof of every material AI financial event.
The routes/presets have rolling windows and selected report families; private
funding, other issuers, financial outcomes, unsupported omissions, durable alerts
and closed-app delivery remain open. Broadcom's direct press feed still fails
in this reader. Private configuration/cache and Gmail accounts were untouched;
the private-source opt-in questions are pending. No paid calls, accounts,
recurring jobs, commits or pushes were added. Native/long-session behavior and
the intermittent full-suite shutdown timeout still need evidence. Goal remains active.

## UI-session cleanup ownership — October 13, 2026

- [x] Treat the preceding verified source package as progress; keep the full
  performance/usability/noise/expert/release/financial objective active.
- [x] Retry the specific mouse-wheel shutdown case and inspect the current
  worker/process ownership. Thirty traced baseline runs did not reproduce its
  intermittent timeout. Do not extend the test deadline or claim a guessed cause.
- [x] Reproduce a separate lifetime bug with an owned poster helper: after a
  caught draw error, all three workers, the helper manager and its staging
  directory remained live, and the helper heartbeat continued. Interpreter
  shutdown was the cleanup boundary, not the UI invocation.
- [x] Scope resource callbacks to the UI call with ExitStack. Register owners as
  they are acquired, covering caught errors, interrupts and partial startup.
  A failing callback no longer skips the other owners. Keep image-directory
  deletion with the last worker; cancellation must not remove in-use files.
- [x] Apply the same failure-isolated restoration to mouse reporting, terminal
  graphics, content caches and the active body store. No new synchronous image
  reaping, source/comment cancellation, timeout changes or interaction redesign.
- [x] Stop previously started threads if a worker constructor cannot finish,
  including an error immediately after a thread has started. Keep the cleanup
  callback once-only for the observed starts, without synchronously joining.
- [x] Add six regressions for caught errors/interrupts, partial image-worker
  startup, cleanup failures and terminal-write failures. Real helper/PTY cases
  also check stopped heartbeats, closed owners, removed directories and weak
  release of the completed session actors before interpreter exit.

The final Python 3.14 full run executed 945 tests: 936 passed and nine owned-loopback
tests were sandbox-skipped, with no failures. Those same nine passed separately
with local-network permission. Both Python 3.13 runtimes passed 201 earlier focused
lifecycle/image/input/navigation/read/refresh/author/video tests with zero skips.
The 3.14 focused run passed 202 after the first startup guard; final startup
cases and all six lifecycle methods passed the subsequent full run. ResourceWarnings were
treated as errors. Self-test, the unchanged 38-source public audit and whitespace
checks passed. Exact isolated public-snapshot verification is separate.

Thirty traced post-fix scroll runs also completed with all workers closed and
no obsolete helpers finishing. Quit-key receipt through cleanup/join metrics
took 1.21–1.70 ms on the final runtime code, compared with 0.92–2.65 ms in the baseline fixture. These finite
owned-helper/sips/PTY timings are not native input/paint latency, public network,
audio/FPS, a universal speedup or hours-long memory evidence. The earlier timeout
remains unexplained; the confirmed cleanup gap is not claimed as its cause.

Source defaults, private configuration/cache, accounts, body contents, filters,
queue flags, rendering and input semantics are unchanged in this phase. No paid
calls, recurring jobs, commits or pushes were added. Native Ghostty/long-session
review and broader source continuity, alerts and complete model/financial
coverage remain unfinished; the full goal remains active.

## Mixed-session measurement — October 13, 2026

- [x] Add a disposable, paced controller workload with generated feed rows and
  eight noisy local PNGs. Exercise raw arrows/SGR wheels, complete-body search,
  read/save/hide changes, source commits, sips and existing queue/body/image caches.
  Use no private config/cache, accounts, public feeds or native app control.
- [x] Measure this process's current RSS via the installed macOS ps contract,
  native SQLite allocation when available, descriptors, threads and cache budgets.
  Keep timing samples bounded while preserving the entire session's maximum.
  Distinguish instrumented draw/key work from native input/paint latency.
- [x] Require successful imports, no source failures, own-body rendering,
  final incremental/full badge parity, closed workers and fixture cleanup.
- [x] Trace retained allocations before and after resource close. Early probe
  iterations falsely suggested Python memory growth because recording clock
  replacements retained call histories. Replace them with plain functions;
  add a guard against recording replacements in the measured controller.
- [x] Correct an initial refresh-stub signature mismatch. Earlier failed-refresh
  prototype runs are not successful-import or whole-session performance proof.
- [x] Add eight probe regressions for bounded timing/maxima, validation before
  fixture creation, temporary-only output, own-PID RSS units, unsupported-platform
  uncertainty, CLI module-shadowing and a real short controller run with imports.

The final traced run used 5,000 generated records/eight sources for 300.15 seconds,
with 2,678 scripted actions, 134 search entries, 75 source imports and 2,612 own-body
checks. All cache budgets and final badge parity passed. Sampled RSS ranged from
94.48 to 161.69 MiB; traced live Python allocations after the first minute were
3.87–5.10 MiB. After resource close and explicit collection, approximately 1.01 MB
of traced Python allocations remained, mostly the emulated window/observer, with
zero SQLite allocator bytes, four descriptors and one thread. RSS still retained
about 144 MiB; these are not total RAM caps or proof of zero leaks.

Tracing changes timings: the recorded key-to-draw work median was 14.17 ms,
p95 75.21 ms and maximum 368.10 ms. A separate untraced comparison is recorded
with the review evidence, not inferred from these instrumented timings. GridWindow
and silent image placement do not exercise native Ghostty graphics/GPU memory,
audio/video/FPS, public-network stalls or hours-long behavior. Those goal gaps
remain open. No production runtime/source defaults, private settings, accounts,
recurring jobs, paid calls, commits or pushes changed in this measurement phase.

## Warm filter-mode badges — October 13, 2026

- [x] Attribute slow controller work with generated data. A separate unprofiled
  probe confirmed repeated full badge recounts on already-viewed filter modes;
  the no-recount regression failed on the baseline before the fix.
- [x] Retain one inactive-mode aggregate count snapshot. Keep row/search
  invalidation unchanged; never retain extra archive metadata or supplied bodies.
- [x] Discard snapshots after source, flag, rule or unacknowledged database
  changes. Preserve health-only reuse. Check the saved cutoff when restoring
  Today because filtered-only crossings do not change the active clock token.
- [x] Add ten regressions for bounded/zero-recount warm toggles, source and
  virtual badge publication, own rows/bodies, mutations, author deltas, health,
  forward/backward date boundaries, failed Today retry and close cleanup.

The finite unprofiled probe used 28 sources, rich rules, partial flags and
duplicates with 14 warm, fixed-clock alternating toggles per generated archive.
At 5,000/15,000/50,000 records, median badge work fell from 27.04/74.87/267.62 ms
to 0.058/0.058/0.046 ms. Work through the emulated Today draw fell from
53.05/133.39/445.26 ms to 22.70/56.63/179.23 ms. Each mode's full-count structure
and the complete item archive hashes matched before/after. This removes one
measured cost, not large-queue drawing/selection, native input/paint latency,
moving-clock or cold-mode cost, network/video behavior or total memory bounds.

The Python 3.14.8 full run executed 963 tests: 954 passed and nine restricted
owned-loopback skips, with no failures. Those same nine passed separately with
local-network permission. Python 3.13.16 and the current bundled 3.12.14 each
passed 144 focused queue/filter/date/author/refresh/search/group tests. The
ten new cases passed in the full run. ResourceWarnings were errors; self-test,
38-source public-only audit and whitespace checks passed. An accidental check
with macOS's unsupported Python 3.9.6 failed at existing union annotations before
test collection; the documented minimum remains Python 3.11. Exact isolated
snapshot and cell comparisons are recorded with the review evidence.

Private configuration/cache, accounts, source defaults, original JSON, read/save/
hide semantics, layout and input controls are unchanged. No new dependencies,
paid calls, recurring jobs, commits or pushes. Native/long-session review and
the wider source continuity, noise quality, release/financial coverage and alert
gaps remain open. The full dashboard goal remains active.

## Indexed Today visible pages — October 13, 2026

- [x] Attribute the remaining first-page draw cost to SQLite eligibility
  materialization, not native pixels or Python being inherently too slow.
  Explore candidate SQL/index changes only on generated disposable databases.
- [x] Add a failing structural-cost regression: baseline evaluated title rules
  2,000 times for the first 64 keys of 1,000 distinct-date recent posts.
- [x] Extend the existing ordered-page strategy to combined Today. Keep a
  separate complete indexed story scope with repeated cutoff bindings; preserve
  full-key enumeration, deep OFFSET, source/raw views and targeted search paths.
- [x] Add a dashboard-owned timestamp-order expression index transactionally.
  Preserve original rows/flags/health/custom indexes; reject unknown reserved
  definitions without replacing them or leaving a partial schema upgrade.
- [x] Add ten Today regressions for independent full-window parity, both filter
  modes, forward/reverse/offset traversal, subsets/order/empty/local-only sources,
  ties/null/epoch/negative/fractional/day dates, bounded prefix evaluation, no
  body/summary key reads, mutations/current own bodies and safe schema handling.
- [x] Add a portable offline `benchmarks/today_pages.py` with statement deadlines,
  original-body/full-badge parity and temporary-only output. Compare exact prior
  and current runtime sequentially with the same generated fixtures.

Five unprofiled warm-file samples per mode on 28-source rich-rule archives
measured normal-mode page-and-emulated-draw medians of 23.59/61.16/182.52 ms
before and 10.62/13.45/11.59 ms after at 5,000/15,000/50,000 records. Showing
filtered posts at 50,000 fell from 172.63 to 16.45 ms. All first/forward/reverse/
deep-offset key signatures, rendered cells/styles, full count structures and
complete item archive hashes matched. Counts were warm and decoded pages were
reset before each draw sample; these are not native Ghostty event/paint timings.

Tradeoffs were measured separately: the incrementally populated 50,000-row
Today index used 1,683,456 bytes (about 1.61 MiB). Three warm-file startup builds
had 7.89/79.36 ms medians at 5,000/50,000 rows; original archive/flags were unchanged.
On separate 5,000-row archives, 120-record prepared commits rose from 6.97 to
8.14 ms and 1,287-record commits from 78.35 to 81.34 ms. Complete post-import
archive hashes matched across indexed/nonindexed fixtures. Deep offsets,
timestamp buckets, large duplicate groups, cold counts/imports and native media
remain costs, not covered by a universal latency or total-memory bound.

Python 3.14.8 full suite: 973 executed, 964 passed, nine sandbox loopback skips,
no failures. The same nine passed separately. Python 3.13.16 and bundled 3.12.14
each passed 179 focused page/count/clock/date/search/read/selection/group tests.
ResourceWarnings were errors; self-test, 38-source public-only audit, a small
benchmark smoke run and whitespace checks passed. Exact isolated public-byte
and before/after cell/style verification is recorded with the review evidence.

No layout/input/media, private config/cache/accounts, source defaults, supplied
bodies or queue-state semantics were changed. No dependencies, paid calls,
recurring jobs, commits or pushes. Native/long-session verification and broader
noise/expert/source continuity, model/financial coverage and alert requirements
remain incomplete; the full dashboard goal stays active.

## Complete supported Gemini, Grok and Z.ai archives — October 13, 2026

- [x] Keep the full goal active; treat indexed Today paging as progress. Verify
  the actual collection boundary before expanding release-source coverage.
- [x] Remove the generic 100-update slice from Gemini, Grok and Z.ai. Keep every
  supported section on the single fetched page; reject over-limit collections
  instead of claiming partial success. Keep the existing 2 MiB page bound and
  200-update Z.ai guard; apply an explicit 500-update guard to Gemini/Grok.
  These bounds fail visibly rather than silently slicing normal results.
- [x] Require explicit closure of Gemini/Grok article roots. An ancestor end tag
  that drops an unclosed root cannot certify a complete collection.
- [x] Hash complete parsed titles/text before clipping the displayed fields.
  Reuse identical validated snapshots without preparation or item-row writes.
  Affected-provider request keys invalidate old sliced-cache HTTP validators;
  RSS and other changelog request keys are unchanged.
- [x] Preserve existing note IDs and read/save/hide state. Add nine regressions
  for archives beyond 100, own-tail isolation, hard bounds, root closure,
  targeted request-key migration, edits beyond excerpts/title clipping,
  complete-snapshot reuse, forced/missing-cache refresh and last-good retention.
- [x] Verify official public pages twice with disposable in-memory caches. No
  private config/cache/accounts, model API calls, linked pages or media reads.

Live October 13 evidence retained 142 Gemini, 55 Grok and eight Z.ai updates,
matching independent heading inventories. The old Gemini slice omitted 42
older entries; it did not omit the newest release. Gemini's newest publisher
date was October 13, Grok's October 2 and Z.ai's August 26. The selected first
and last bodies round-tripped independently and identical second snapshots
made zero item-row writes. The three first responses totaled 749,067 decoded
bytes; no usable 304 responses or wire-transfer savings were demonstrated.
The roughly 17/16/0.55 ms warm parser medians were instrumented finite samples
while other tests ran, not isolated speed comparisons or native UI timings.

Python 3.14.8 full suite: 982 executed, 973 passed, nine restricted loopback
skips, no failures. The same nine passed separately. Python 3.13.16 and bundled
3.12.14 each passed 172 focused changelog/feed/cache/audit/health/refresh tests.
ResourceWarnings were errors; self-test, 38-source shared-config-only audit and
whitespace checks passed. Exact public snapshot and emulated reader evidence
are packaged separately; no user configuration or credentials are included.

These are current supplied-page archives, not complete global model coverage.
Already-read or hidden notes retain those flags when their content is edited;
this phase does not implement revision notifications. Source defaults, schema,
layout/input/media, private configuration and paid/service setup are unchanged.
Native/long-session verification, expert-feed continuity, broader financial
coverage and delivery while the dashboard is closed remain open. No commits,
pushes, accounts or recurring jobs; the full goal remains active.

## Change-aware release-note review — October 13, 2026

- [x] Classify the complete API archive phase as progress, not full-goal
  completion. Reproduce a separate miss: edits to fixed Gemini/Grok/Z.ai
  sections kept the old read flag, including a model added to an existing note.
- [x] Choose in-place, content-aware read state over duplicate revision rows
  or leaving edits invisible. This unattended choice keeps stable IDs, Save
  and Hide while reopening changed complete publisher titles/text as Unread.
  Ordinary feeds and existing content-version providers keep their policies.
- [x] Compute a validated review fingerprint during worker preparation, not by
  loading article bodies on the input loop. Current imports compare trusted,
  versioned compact metadata; legacy/invalid metadata falls back to originals.
- [x] Preserve unchanged legacy flags when first capturing a full fingerprint.
  Compare available old title/excerpt on that first refresh. Do not pretend
  earlier changes outside an old excerpt can be reconstructed.
- [x] Reject stale publisher-note read receipts against the cached fingerprint.
  Legacy receipts compare the displayed body/title without loading a stale
  BodyReference. Groups roll back atomically and Unread navigation does not
  remove/compact an item that was not actually marked read.
- [x] Keep read-state changes inside the original import transaction. Preserve
  Save/Hide, IDs, row counts, other protected rows and source provenance on a
  failed import. Repair corrupt original JSON on a full source refresh rather
  than failing while trying to inspect its previous fingerprint.
- [x] Add 20 offline regressions for unchanged/changed notes, all three
  providers, clipping, first legacy adoption, metadata-only edits, preparation
  ownership, failed commits, stale/grouped receipts, body-reference safety,
  navigation, warm count parity, actual own-body draw cells and protected
  archives. Update two old tests for the intentional new read-state contract.
- [x] Enforce a structural cost check: modern imports must not evaluate original
  article JSON in SQLite's fingerprint comparison. Only compact metadata is
  inspected. No extra per-note flag writes or archive-wide flag/body reads.
- [x] Add portable `benchmarks/release_review.py` with generated 8 KiB excerpts,
  disposable warm disk caches, complete-state checks and snapshot-release
  checks. Compare exact prior/current code sequentially on Python 3.14/3.13.

The final five-sample probe measured 112-note API import medians of 2.74/3.42 ms
before and 3.15/3.11 ms after on Python 3.14/3.13. The 500-note cache stress case
rose from 27.37/28.40 to 33.28/30.59 ms. Blocked stale API receipts took
0.034–0.050 ms after the fix. Ordinary RSS timings varied; no general speedup
is claimed. Every fixture kept its IDs, bodies, Save/Hide, schema and row count,
and each import still changed exactly incoming-count plus two rows. Consumed
prepared snapshots were released. These are finite warm-file synthetic samples,
not native latency, cold disk, total RSS or all-day memory-leak evidence.

Python 3.14.8 full suite: 1,002 executed, 993 passed, nine restricted loopback
skips, no failures. Those nine passed separately. Self-test and the 38-source
shared-config-only audit passed. The isolated public snapshot records final
three-runtime focused checks and generated reader-cell comparisons separately.
ResourceWarnings were errors. Private config/cache/accounts, source defaults,
request identity/HTTP polling, schema, layout and media/input decoding are unchanged.
No new dependencies, revision rows, paid calls, jobs, commits or pushes.

Limits remain explicit: hidden entries stay hidden, old edited notes keep their
publisher date rather than moving into Today, and preview-and-leave still marks
the current version read. The first fingerprint cannot prove pre-upgrade tail
changes. An existing older-writer trigger can discard an identical stale summary;
the queue-opening metadata repair preserves originals/flags and was exercised,
but its invalidation edge is a separate cache-hardening follow-up. Full source
continuity, financial/model completeness, closed-app delivery, native media/input
and hours-long verification remain open. The full dashboard goal stays active.

## Ready metadata after complete refreshes — October 13, 2026

- [x] Classify the release-review phase as progress and keep the whole objective
  active. Reproduce its discovered invalidation edge against current code:
  harmless body-key ordering erased fresh summaries/projections and removed
  cached posts from live queues. No restart or repair helper masks the repro.
- [x] Upgrade only the known dashboard-owned summary trigger transactionally.
  Valid JSON body reordering/whitespace no longer invalidates correct metadata;
  changed body types/values, other metadata and malformed JSON still do.
  Preserve raw-only/downgraded writer invalidation and refuse unknown definitions.
- [x] Finish complete imports with a bounded current-position-range check using
  the existing source/position index. Restore only invalid current rows from
  worker-prepared columns; no Python JSON/HTML parsing or original-body reads.
  Repeated identities use the last prepared row once. Protected history is
  untouched, healthy imports add no writes, and empty snapshots skip the check.
- [x] Recheck a repair before commit. Rejected metadata or a later state-write
  failure rolls back content, flags, pruning and source provenance together.
- [x] Add 17 regressions for warm Source/Unread/Today/Saved visibility, own
  bodies, fingerprint revisions, legacy versions, atomic failures, hidden/saved
  entries, duplicate identities, empty snapshots, bounded 2,048-row protected
  backlogs, type/null boundaries and transactional known/unknown schema handling.
- [x] Exercise a real disposable PTY source-worker refresh with keyboard input,
  cached-body visibility and ready metadata, without accounts or network access.
  Match the changed status suffix rather than a full contiguous line: curses
  preserves an unchanged prefix in incremental terminal output.
- [x] Add a portable generated warm-file metadata-import probe. Compare exact
  preceding/current sources sequentially on Python 3.14/3.13; verify raw worker
  bytes, flags, visible counts, write counts and released consumed snapshots.

Five samples per fixture/runtime restored 102/1,103 visible entries among
120/1,287 generated records; intentionally hidden entries stayed hidden. The
baseline body-order case showed zero visible entries despite cached bodies.
At 1,287, affected import medians fell from 71.82/71.29 to 53.74/53.90 ms, while
row changes fell from 3,863 to 1,289. Healthy imports were 47.70/46.04 ms before
and 48.52/49.30 ms after. At 120, affected imports were 3.68/2.99 before and
2.80/2.58 ms after. Healthy final-row hashes matched exactly; original serialized
worker records and read/save/hide flags matched in every fixture. Timing scope
is finite generated warm disk, not native input/paint, cold disk or total RSS.

Final Python 3.14.8 full suite: 1,019 executed, 1,010 passed, nine restricted
loopback skips, no failures. An earlier run hit an OS process-group permission
denial in the existing generated-image soak test. That isolated case passed
with owned-helper cleanup permission; the final full run also passed in the
default sandbox. Python 3.13.16 and bundled 3.12.14 each passed 300 focused
cache/queue/controller tests. ResourceWarnings were errors. The separate nine
loopback checks, self-test, public-source audit and exact artifact checks are
recorded in the review evidence. No native Ghostty proof is implied.

Only the known reserved trigger's definition changes; no tables/columns or new
indexes. Existing private configuration/cache/accounts, source defaults, polling,
body excerpts, read-state policy, layout, input decoding and media code are
unchanged. No dependencies, paid calls, schedules, commits or pushes. This
closes the discovered complete-import visibility edge; wider source continuity,
noise/expert/financial/model coverage, closed-app delivery and native/long-session
verification remain open. The full dashboard goal stays active.

## Incremental terminal input — October 13, 2026

- [x] Treat the expert-feed private opt-in as progress, not full-goal completion.
  Check the existing refresh scheduler and profile a disposable 5,000-record,
  38-source session rather than assuming an idle busy loop exists.
- [x] Reproduce a lost, split SGR wheel report in a real owned curses PTY. The
  preceding parser discarded the prefix after a 5 ms gap and returned its
  trailing `M` as a plain key.
- [x] Replace per-byte waits with a UI-owned incremental input reader. Preserve
  partial mouse/arrow packets across polls and wheel coalescing. Keep packet
  storage and per-call reads bounded to 64 bytes, plus one deferred plain key.
  Coalescing is nonblocking; only the first ordinary read can wait.
- [x] Use one 40 ms bare-Escape ambiguity wait and a 100 ms incomplete-packet
  deadline. Drain already-queued bytes before expiration so a busy cache commit
  cannot convert an arrow prefix into an Escape quit. Discard late/malformed
  mouse tails without running Read/Save/Author shortcuts; retain cancellation.
- [x] Preserve wheel caps, pointer-pane boundaries, direction changes, clicks,
  Shift, resize events, following keystrokes, source scheduling and UI cleanup.
  Move the same MouseEvent/SGR semantics into a small standard-library module.
- [x] Add 27 deterministic/real-PTY regressions and a portable input probe. Move
  the existing author-count controller tests to the new decoded-input seam.
  Document the packet policy and verification boundary beside the controls.
- [ ] Verify physical Ghostty interaction/media and longer sessions. Broader
  source continuity, noise curation, model/financial coverage and closed-app
  delivery are still incomplete; no full-goal completion is claimed.

The finite before/after probe preserved complete-packet semantics and recovered
the fragmented wheel plus its following key. On Python 3.14.8, three owned-PTY
Escape-to-exit samples had 100.81 ms before and 58.04 ms after medians, including
shutdown. Simulated ambiguity waits changed from 80 to 40 ms. Pure decoding
work rose from 2.75 to 5.54 microseconds per complete packet across 1,000 samples;
the state/deadline checks have a small cost, not a general rendering speedup.
These are generated packets and curses PTYs, not native mouse/key-to-paint or
video/FPS measurements. The initial instrumented 30-second session closed all
workers and retained own-body/count parity; it is not a zero-leak proof.

Final Python 3.14.8 full suite: 1,046 executed, 1,037 passed and nine sandbox
loopback skips. The same nine HTTP tests passed separately. Python 3.13.16
passed 93 focused input/navigation/lifecycle/video/admission/count tests;
bundled Python 3.12.14 passed 87 excluding the lifecycle suite. Three existing
bundled-runtime lifecycle cases failed because their image helper did not start;
the isolated draw-error case also failed against the preceding input code.
That bundled-runtime helper boundary remains unverified, not a confirmed new
decoder regression. ResourceWarnings were errors; self-test, shared-only source
audit and whitespace checks passed. Exact export and final session evidence are
recorded with the review artifact.

No dependencies, layout/theme, cache schema/state policy, provider requests,
source defaults, private config/cache contents, accounts, paid calls, recurring
jobs, commits or pushes were changed by this input phase. The full goal remains
active.


## Non-reaping image helpers on older macOS Python — October 13, 2026

- [x] Treat incremental input as progress. Diagnose the remaining bundled-3.12
  image-helper startup failure against current state and the preceding code.
- [x] Confirm Python 3.12 on macOS lacks `os.waitid`, which the manager required.
  Python added that API on macOS in 3.13. Reject a post-spawn kqueue fallback:
  registration can race a fast-exiting child and fail with ESRCH.
- [x] Preserve the documented older-Python support using a small 64-bit Darwin
  standard-library binding to libSystem's public waitid API. Prefer native
  Python waitid when present. Keep WEXITED/WNOHANG/WNOWAIT and stop-before-reap
  ownership; never substitute poll/waitpid reaping or monitor unrelated PIDs.
- [x] Verify the siginfo_t layout independently from installed SDK headers:
  104 bytes, alignment eight, PID/code/status offsets 12/8/20. Compile the
  reusable C probe for arm64 and validate its x86_64 static assertions. Actual
  Intel execution and a Python 3.11 runtime were not tested.
- [x] Add 15 unit/owned-process regressions for native preference, typed binding,
  zeroed pending status, repeated non-reaping checks, signal/exit codes, invalid
  or mismatched PIDs, unsupported platforms, library failure and bounded EINTR
  handling. Keep the existing group-before-reap test valid across runtimes.
- [x] Verify full Python 3.14.8 and bundled 3.12.14 suites: each ran 1,061 cases,
  1,052 passed with nine sandbox loopback skips; the nine passed separately on
  each runtime. Python 3.13.16 passed 95 focused cases with the same nine skips.
  ResourceWarnings were errors. All previously failing bundled lifecycle cases
  now pass, including helper startup, caught errors, interruption and cleanup.
- [x] Exercise 20 managed generated helpers and real managed sips conversion on
  each of Python 3.12/3.14. Output and nonzero exit codes matched, active jobs
  were released, and descriptor/thread counts stayed at four/one after close.
  Generated 2000x1500 PNGs became 1600x1200. The finite 259/239 ms conversion
  samples are not an isolated speed comparison, native pixels or a leak proof.
- [ ] Physical Ghostty images/video/input, hours-long behavior, source continuity,
  noise curation, complete model/financial coverage and closed-app delivery
  remain open. The full dashboard goal stays active.

No UI layout/controls, media selection, cache/state/schema, source defaults or
private config/cache contents changed. No required packages, extra helper/thread
or per-child descriptor, paid calls, accounts, jobs, commits or pushes. The
native library function is cached once; temporary siginfo buffers are local to
each check. Exact public export and remaining validation limits are recorded
with the review artifact.

## Bounded expert-feed format recovery — October 13, 2026

- [x] Confirm the approved Boris, Thariq, Pete and Mollick feeds are enabled in
  the private config under Workflows & ideas, polling every 30 minutes. Oracle
  remains disabled; the private file is mode 0600 and ignored by Git. No repeat
  configuration edit or private cache access was needed in this phase.
- [x] Observe intermittent public RSS 404s, including Thariq and Mollick.
  Thariq's documented same-origin Atom endpoint recovered 20 posts; Mollick's
  Atom endpoint also failed in that attempt. Do not infer continuous availability.
- [x] Add one Atom attempt after a 404 only for documented FxEmbed RSS paths
  on fxtwitter.com or fixupx.com. Keep the same host and query; reject rewriting
  credentials, ports, fragments and unknown paths/hosts. Keep at most two feed
  fetches, including existing 304 recovery, excluding HTTP redirects. Other
  HTTP/transport/parse failures do not cause format retries. Existing workers,
  transport limits and last-good-cache/backoff policy remain in use.
- [x] Keep RSS/Atom validators separate, reject unexpected alternate 304s and
  avoid reimporting identical recovered snapshots. Version the request binding
  only for eligible feeds; preserve item IDs and saved/read state. Healthy
  primary responses reacquire their own validators without using Atom headers.
- [x] Make the opt-in expert-feed probe exercise production refresh and atomic
  in-memory cache commit, rather than a primary-only parser path. Its reported
  two-fetch limit is a budget, not an observed request count. It never accesses
  private config/cache, credentials, article pages, media or paid APIs.
- [x] Add 15 generated-fixture regressions for path recognition, healthy/304
  requests, failures, budgets, validators, unchanged imports, identity/state
  preservation and both probe outcomes. Python 3.14.8 ran 1,076 cases: 1,067
  passed and nine restricted-loopback cases skipped; all nine passed separately
  against owned loopback fixtures. Python 3.12.14 and 3.13.16
  each passed 122 focused cases. ResourceWarnings were errors and none remained
  after fixing an error-response fixture that bypassed transport cleanup.
- [x] Verify the final live production probe loaded 20 readable posts per feed
  and retained each post's content, URL, date and publisher order through the
  disposable cache. An earlier probe recovered Boris's RSS 404 through Atom.
  These are finite provider/parser/cache checks, not native Ghostty evidence.
- [x] Audit one live Reddit snapshot: 25 posts had categories, but none matched
  the configured literal meme labels. Leave unlabeled/media posts visible;
  do not broaden hiding based on image presence or unrelated category guesses.
- [ ] Native Ghostty interaction/media, hours-long resources, source continuity,
  unlabeled-noise curation, complete model/financial coverage and closed-app
  delivery remain unverified. The full dashboard goal stays active.

Only the feed-refresh path, its diagnostic, tests and documentation changed.
No layout/theme/input, cache schema, source defaults, required dependencies,
accounts, paid calls, recurring jobs, commits or pushes were added or changed.
Atom is another representation on the same provider, not an independent backup.

## Cancellable source HTTP and agreed coverage — October 13, 2026

- [x] Classify the previous expert-feed recovery phase as progress. Audit the
  current private configuration: NVIDIA results, MiniMax research, DeepSeek API
  updates and Mistral API updates were absent. Oracle's omission is intentional.
- [x] Obtain approval for those four sources, then add their existing official
  metadata-only providers at 15-minute intervals. The private config now has
  46 sources, 37 of the 38 shared identities and nine custom sources; Oracle
  is the only missing shared source. All other settings match the pre-change
  semantic fingerprint. Mode 0600 and Git exclusion remain intact.
- [x] Record the user's delivery choice: sync while the dashboard is open.
  Do not install a background collector or notifications. The existing manual
  headless command remains available, but closed-app scheduling/delivery is
  outside the chosen workflow, not a pending approval to ask again.
- [x] Reproduce the socket-timeout gap with an owned trickling response. At a
  scaled 40 ms socket timeout, the existing source was still pending after
  200 ms; its worker remained alive after close plus a 100 ms grace. It ended
  when the fixture stopped. This is finite local evidence, not a lifetime leak.
- [x] Reuse the bounded process supervisor for worker-local public HTTP. Keep
  a 20-second fetch deadline, captured binary/status pipes, input/response caps,
  verified TLS/public-address/redirect checks and safe HTTP 304 validators.
  Source shutdown signals active groups without waiting on the UI. The child
  also has a kernel timer, tested without the supervisor; actual abrupt-parent
  termination and native terminal closure were not exercised.
- [x] Preserve synchronous library behavior, parser/cache identities, current
  worker admission and read/save/hide policy. Reject oversized raw fields before
  encoding, unknown protocol fields, malformed status, partial bodies and unsafe
  validators. Child errors never echo request URLs, contacts, headers or bodies.
  No new response cache, reader/timer thread, schema or required package.
- [x] Add 27 protocol/owned-process regressions, including real HTTP 304 through
  cache commit, source-slot recovery, cancellation and headless deadline/cache
  preservation. Update parent-local HTTP fixtures and lifecycle supervisor
  counts without weakening their content/state/resource assertions.
- [x] Final Python 3.14.8 suite: 1,103 cases, 1,087 passed, 16 loopback skips.
  All 17 owned source/image HTTP cases passed separately on both 3.14 and 3.12;
  that includes the 16 skipped cases. Python 3.12.14 and 3.13.16 each passed
  145 focused cases with seven loopback skips. ResourceWarnings were errors.
- [x] Verify eight live sources through actual background workers, HTTP helpers,
  prepared rows and an in-memory cache: the four experts returned 20 each,
  NVIDIA results four, MiniMax research 12, DeepSeek API 22 and Mistral API 58.
  Content/identity hashes matched after commit; workers and helpers closed.
  NVIDIA's listing supplies no announcement dates, so none were invented.
- [x] Measure 20 direct and 20 supervised owned-local requests per runtime.
  Direct/supervised medians were 6.41/84.72 ms on 3.14 and 5.93/60.92 on 3.12.
  Child peaks were 29.05/28.48 MB; concurrency can increase transient memory.
  Warm descriptor/thread counts stayed four/one. A first-run descriptor delta
  came from HTTP fixture construction before any fetch; three empty fixture
  lifecycles confirmed the one-time retained UNIX socket stayed constant.
- [ ] Physical Ghostty mouse/key-to-paint and media, hours-long resource behavior,
  source continuity/completeness and unlabeled Reddit noise remain unproven.
  Open-only capture can still miss events absent from a later provider window.
  The original dashboard objective remains active; no full completion claim.

This phase changes source transport/cleanup, its tests and benchmark, documentation,
and only the four approved private source blocks. Layout, controls, theme, source
defaults, accounts, media pipeline, cache schema and state policies stay unchanged.
No scheduled jobs, notifications, paid calls, commits or pushes were made.

## Release-note publication precision — October 13, 2026

- [x] Classify the preceding configuration-confirmation turn as no progress:
  it repeated already-established state/checks. Revalidate the current providers
  and take a safe independent action while the Reddit-curation choice is pending.
- [x] Reproduce a real date-policy gap: Gemini/Grok calendar headings became
  synthetic UTC-midnight instants, displaying `16h` and leaving Today while the
  publisher's day still overlapped the last 24 hours. Four new test methods
  produced eight failing provider/boundary assertions before the fix.
- [x] Preserve `YYYY-MM-DD` output and bump only these two request representations
  to v2. The next successful fetch reparses their former midnight snapshot;
  unchanged content keeps note IDs, fingerprints and read/save/hide flags.
  Other release adapters, queue policy, schema and private settings are unchanged.
- [x] Check parser precision, age labels, in-memory and SQL Today boundaries,
  warm queue counts (both delta and full-recount paths) and old-validator upgrades.
  All 71 focused tests pass on Python 3.14.8 and 3.12.14. The full 3.14 suite
  passes 1,092 of 1,108 cases;
  16 existing loopback cases skip. Self-test, byte-compilation and whitespace pass.
- [x] Read the two official public documents through the supervised HTTP path:
  142 Gemini notes (newest day October 13) and 55 Grok notes (newest day October 2).
  Every emitted date is day-only; complete contents/IDs/fingerprints survive a
  disposable-cache round trip. No private config/cache, accounts, articles or
  media are touched by that check. This is finite provider evidence, not full
  release coverage, continued availability, native paint/input or long-session proof.
- [ ] Reddit-curation policy is awaiting the existing user choice. No queue
  membership changes have been made, and the broader goal remains active.

Unavailable providers retain their prior cache; a failed refresh cannot repair
its old dates. No background service, notification, paid call, commit or push.

## Wheel motion conservation — October 14, 2026

- [x] Classify the preceding release-date pass as progress: it changed parser
  precision, upgraded cache representations and verified live provider output.
- [x] Measure rather than assume a slow decoder. A nine-event burst requested
  27 lines but delivered 18; 600 events delivered 1,206 of 1,800. New tests
  reproduced eight direction/burst failures plus two owned-terminal failures.
- [x] Stop consuming packets at the existing 18-line redraw cap. Excess events
  remain in the terminal input queue. Preserve directions, pane boundaries,
  clicks, following shortcuts and nonblocking reads; no layout/theme changes.
- [x] Add a disposable, owned curses probe with three controlled source jobs
  and 500 rows per source. Nine events now move 27 rows during both source stalls
  and commits; ninety events move 270. All workers exit after close.
- [x] Correct the new probe's sender after a long blocking PTY write stalled.
  Confirm the owned process was live, interrupt it, and observe its stack in
  TerminalHarness.write/os.write. Pump both PTY directions with nonblocking
  writes, a deadline and fd-mode restoration. The production app's I/O is not
  changed by this fixture repair; a sender-deadline regression covers cleanup.
- [x] Python 3.14.8: 1,111 cases, 1,095 passed and 16 existing loopback skips.
  All 45 focused input/refresh cases pass on Python 3.12.14; self-test,
  byte-compilation and whitespace checks pass. ResourceWarnings are errors.
- [x] Fixed owned-run gesture draw maxima were 0.59–0.77 ms; source commits
  peaked at 9.31 ms. Nine-event stalled/completing and ninety-event completing
  input-to-final-draw times were 4.77/158.37/82.36 ms. The completion metric waits
  for all three jobs, including existing result polling; it is not native input
  latency or FPS. Correct motion requires more redraws than dropping movement.
- [x] Inspect one batch of actual draw-cell captures at 96/180 columns: the
  selected story/body changes from 18 to 27, without unrelated body text or
  control changes. Captures use an illustrative palette/font, not native
  Ghostty values; fixture source warnings are not live provider errors.
- [ ] Native Ghostty paint/gestures/media and hours-long behavior remain
  unverified. Reddit-curation selection is still pending; queues are unchanged.

Impeccable's scoped optimization guidance drove before/after measurement and
preservation of the incumbent interface. Its web/mobile measurements do not
establish native terminal performance. No private config/cache, network, media,
background service, paid calls, commits or pushes are involved in these probes.

## Filing-only date precision — October 14, 2026

- [x] Classify the preceding wheel-motion pass as progress: production input
  batching changed and was verified under controlled source stalls/completions.
- [x] Check current Meta RSS and its official investor page without private
  config/cache or linked articles. The feed returns ten entries and includes
  the October 12 third-quarter-results scheduling announcement. Do not replace
  a feed merely because its October 11 snapshot had been quiet.
- [x] Review the financial readers and find the remaining manufactured-midnight
  fallback in SEC metadata. Filing-only records displayed 16h and left Today
  while their filing day still overlapped the last 24 hours. Five new test
  methods produced ten failing assertions before the fix.
- [x] Keep filing-only publication values as YYYY-MM-DD and bump only the SEC
  parser request representation from v2 to v3. Supplied timezone-aware acceptance
  instants, reporting periods, forms, body text, accession identity and local
  read/save/hide policy are unchanged. A successful refresh corrects returned
  records; a failed refresh retains its old cache rather than fabricating data.
- [x] Verify missing, invalid, timezone-less and absent acceptance fields; real
  midnight/offset acceptance times; Today boundaries; old-validator upgrades;
  warm queue counts; flag/identity preservation and unrelated-feed request keys.
  All 102 focused cases pass on Python 3.14.8 and 3.12.14. Full Python 3.14.8:
  1,116 cases, 1,100 passed, 16 existing loopback skips. Self-test,
  byte-compilation and whitespace pass; ResourceWarnings are errors.
- [x] Inspect actual draw-cell captures at 96/180 columns: filing-only age
  changes from filed 16h to filed now; reporting-period text and controls stay
  separate/intact. The synthetic capture clock is fixed for both ages and
  Today membership. Illustrative palette/font, not native Ghostty screenshots.
- [ ] Native Ghostty/media, hours-long resources and complete/continued
  financial/model coverage remain unverified. Reddit-curation choice is pending.

No live SEC filing query, report body, figure download, contact upload, private
settings change, source activation, paid call, background schedule, commit or push.

## Two-hour controller resource run — October 14, 2026

- [x] Classify the preceding turn as a verified wait: the same owned diagnostic
  handle was polled and returned new samples. Do not restart on observation loss.
- [x] Extend the existing diagnostic limit to 7,200 seconds; exclude closed
  directory-enumeration descriptors and add duration/fd-availability contracts.
  All 11 harness cases pass; byte-compilation and whitespace checks pass.
- [x] Run one untraced two-hour controller process: 5,000 generated records,
  eight sources, 100 ms paced raw input, real workers/search/imports/sips,
  GridWindow drawing and silent image placement. Publication clock is fixed.
  Retained report samples belong to the observer's measured memory, not the app.
- [x] Recover authoritative completion after the tool handle became unavailable:
  the final report records 7,200.11 seconds; the exact owned command no longer
  appears in the process inventory. Do not restart the completed job. Code
  fingerprints match those recorded at start.
- [x] Inspect all 716 recorded samples. Cache entries/bytes stay within their
  declared budgets. Warm RSS medians are 87.11/89.72/86.75/78.50 MiB across
  successive intervals; peak 174.59 MiB, without an upward trend. Active
  descriptors range 9–11 and threads stay at nine after startup.
- [x] Verify 66,823 actions, 3,342 searches, 1,840 imports and 51,004 own-body
  checks. Worker cleanup and final full-count parity succeed. After cleanup:
  three descriptors, one thread, zero SQLite allocator bytes; temporary
  fixture directory is removed. RSS is 78.33 MiB, including retained reporting.
- [x] Inspect instrumented timing: tail key-to-draw median/p95 6.33/37.87 ms,
  session maximum 225.24 ms; draw median/p95 2.69/9.95 ms, maximum 85.77 ms.
  Parent CPU is 941.26 seconds over 7,200.11 wall seconds. No native latency,
  network, video/audio, rendering-FPS or unconditional no-leak claim follows.
- [ ] Attribute rare long input turns and test actual Ghostty/media. Source
  continuity/completeness and the existing Reddit-curation choice remain open.

No measured application code, private config/cache, accounts, network, paid calls,
source membership, background schedule, commit or push changed during the run.

## Bounded controller operation attribution — October 14, 2026

- [x] Add opt-in `--attribute` to the generated session probe. Keep 4,096 tail
  timings per named operation, 32 slow-turn summaries and one session worst.
  Retain only generated scalar labels/counts/times, not frames or article bodies.
  Label nested timings inclusive; exclude post-run verification and cleanup.
- [x] Add six attribution contracts for success/failure propagation, nested
  timing, bounded retention, idle isolation, unrounded worst comparison and
  post-run exclusion. All 17 probe cases pass on Python 3.14 and 3.12.
  Byte-compilation and whitespace checks pass. No full suite rerun for these
  benchmark-only changes.
- [x] Run separate untraced 120-second baseline and attributed workloads using
  5,000 records, eight sources and 100 ms pacing. Both completed 1,151 actions,
  58 searches, 37 imports and 1,123 own-body checks with count parity and worker
  cleanup. Both finish with three descriptors, one thread and zero SQLite
  allocator bytes. Cache-budget assertions pass in both runs.
- [x] Identify source import/count work in the finite probe: 28 of the last 32
  turns over 50 ms included a source commit; four were dominated by recounts.
  Worst attributed turn 143.67 ms: source commit 82.72 ms, before/after badge
  work 56.03 ms, draw 2.27 ms. Image cancellation maximum 1.04 ms. Queue-page
  maximum includes work outside key turns, not just input-triggered rendering.
  Baseline maximum 136.86 ms. No speed improvement is claimed from noisy
  separate runs; the earlier two-hour maximum remains individually unattributed.
- [ ] Optimize measured import/count costs while preserving atomic source
  replacement, selection, flags and database durability. Native Ghostty/media,
  continued source coverage and the pending Reddit-curation choice remain open.

Impeccable's measure-first guidance kept this phase to diagnostic evidence;
no application behavior, theme, navigation, private settings, accounts, paid
calls, network, source membership, background service, commit or push changed.

## Guarded body-update badge reuse — October 14, 2026

- [x] Classify the preceding attribution turn as progress: bounded diagnostic
  code and measurements identified source import/count work as the next target.
- [x] Add a metadata-only same-source membership guard before/after a complete
  import. A short-lived scalar digest includes identities, count projection and
  read/save/hide flags, but excludes positions and summary/body digests. The
  pre-check requires complete incoming membership; duplicate IDs use last-write
  semantics. Body/search/page caches still invalidate. Failed/stale/post-changed
  guards leave counts invalid so normal recovery recounts from committed rows.
- [x] Preserve publisher-note scoped recounts instead of risking a full archive
  recount after automatic read reset. Changed release notes still reopen, with
  no changes to saved/hidden flags or database durability.
- [x] Observe eight assertions failing across the initial nine regression cases
  before implementation. Add 12 final metadata/flags/membership regressions,
  including hidden/saved/filter exceptions, cross-source duplicates, no JSON
  reads, changed canonical URLs/date/media/filter inputs, add/remove/empty,
  read/save/hide changes, publisher edits, reorder, duplicate inputs, stale
  generation/Today boundaries, and interrupted post-import checks.
- [x] Add a 96/180-column actual-controller test: five body-only source commits
  during input keep one initial badge count and render the new own-body text.
  Inspect four draw-cell captures before/after. Font/palette are illustrative;
  this is not native Ghostty evidence or a layout redesign.
- [x] Measure five samples in each filter mode on disposable 5,000/15,000-record
  archives with partial read/save/hide flags. Final badge medians fall from
  30.07–34.41 to 7.44–7.85 ms and from 93.57–95.80 to 22.80–23.79 ms. Archive
  signatures, order, flags and counts match. SQL writes remain about 35–39 /
  140–148 ms; not all refresh latency is eliminated. No private data or network.
- [x] Run a finite 120-second actual-controller diagnostic on the initial guard:
  37 imports, 58 searches and 1,125 own-body checks; worker/count/budget checks
  pass, cleanup leaves three descriptors, one thread and zero SQLite allocator
  bytes. It overlapped the full suite and predates the publisher-note exclusion;
  its 168.85 ms maximum is not a valid before/after latency comparison. Final
  metadata benchmark and focused note/controller tests cover the final code.
- [x] Final Python 3.14 suite: 1,138 cases, 1,122 pass and 16 environment skips.
  All 84 focused cases pass on Python 3.14/3.12 with ResourceWarning as errors;
  self-test, byte-compilation and whitespace checks pass. Final queue-store
  fingerprint matches the final benchmark report. The source has no new
  persistent cache, worker, schema/index or runtime dependency.
- [ ] Continue measured import/selection cost reduction, native media/input
  verification and sustained source coverage. The Reddit-curation choice is
  still pending; it does not block this performance work.

Impeccable's measure-first guidance kept the change to observed badge work.
No schema, cache durability, UI theme/controls, private config, accounts,
source membership, paid service, background collector, commit or push changed.

## Verified selection restoration — October 14, 2026

- [x] Classify the preceding turn as progress: guarded badge reuse shipped with
  before/after operation measurements, reader checks and a full passing suite.
- [x] Investigate the remaining measured selection rank cost. An initial hint
  probe loaded an unnecessary page on cold misses and worsened fallback work.
  Remove that cold probe; preserve its measurements as rejected-prototype data.
- [x] Add a short-lived selected-key/index/order ticket. Ordinary complete
  source-body updates preserve its order version only after metadata, flags and
  relative source order pass both guards. Pages/search/content still invalidate.
  Reordering, flags/filters, scopes, stores, Today boundaries and failed guards
  cannot accept an old ticket. It retains no row/body/store/connection. Generic
  warm hints verify fresh metadata; unverified cold hints use the exact old SQL.
- [x] Wire the actual controller's pre-refresh selection to the ticket, without
  changing gestures, controls, layout, theme or persistence. Search/list paths
  keep their existing lookup behavior. Inspect 96/180-column actual draw cells:
  five body refreshes avoid ordinal SQL and render the new own-body token.
  Captures use illustrative font/palette, not native Ghostty pixels.
- [x] Add 16 regression cases covering all scopes/raw/filter modes, wrong/invalid
  hints, raw duplicate URLs, identity-only nonrepresentatives, missing targets,
  representative changes, fresh bodies, cold no-probe fallback, reordering,
  ticket key/position/scope, Today boundaries, flags/filters, failed order guard,
  store isolation/no store retention, and actual-controller use at both widths.
- [x] Run clean separate ordinal-control/hint strategies on identical generated
  transformations with final code: 48 cases and 48 real body imports per archive,
  five samples, 5,000/15,000 records, eight sources. Current metadata/selection,
  complete archive and flag signatures match. Cold stable selection plus page
  medians fall from 17.56/44.18 to 5.68/6.79 ms; warm stable medians from
  10.44/33.86 to 0.052/0.054 ms. Wrong-hint page-query counts are unchanged.
  Setup/imports/eviction/priming are outside timings; no native latency claim.
  The earlier concurrent-suite ordinal run is correctness evidence only.
- [x] Check added order-guard cost separately: body-refresh badge medians now
  about 8.3–8.9 ms at 5,000 and 26.5–27.1 ms at 15,000 records. Writes remain
  a cost; there is no weaker durability, new index/schema, persistent cache,
  worker or runtime dependency.
- [x] Final full suite: 1,154 cases, 1,138 pass and 16 skips. All 93 focused
  cases pass on Python 3.12; Python 3.14 full suite includes them. ResourceWarning
  is promoted to errors; self-test, byte-compilation and whitespace pass.
- [x] Finish the isolated 120.08-second actual-controller mixed-workload check:
  37 imports, 58 searches, 1,149 actions and 1,121 own-body checks. Badge parity,
  worker shutdown and cache budgets pass; cleanup leaves three descriptors, one
  thread and zero SQLite allocator bytes. Selection restoration max 30.91 ms.
  Worst key turn 181.03 ms is a filter toggle: full recount 130.85 ms. This is
  instrumented controller evidence, not native latency or zero-leak proof.
- [ ] Reduce remaining full badge recount/write costs. Native input/media,
  sustained source coverage and Reddit curation remain open; goal stays active.

Impeccable's measured passes rejected the costly cold probe and retained the
incumbent layout. No private settings, accounts, network, paid API, background
service, source membership, commit or push changes.

## Preserve alternate filter badges across body updates — October 14, 2026

- [x] Classify the preceding selection-restoration turn as progress. Its final
  controller probe identified remaining filter-toggle full-recount work.
- [x] Find one unnecessary invalidation: a guarded body-only update retained
  active badges but discarded the alternate warmed mode, although both modes'
  count inputs were proven unchanged. Preserve that existing compact cache only
  after successful metadata/flag/order checks. Keep its original cutoff for
  alternate Today expiry. Membership/flag/rule changes and faults still discard
  it; the cache stays bounded to one inactive mode and clears on close.
- [x] Observe two new reuse/Today tests fail before the fix. Add five regressions
  for both warmed modes/new bodies, stale alternate cutoff with Today-only
  recheck, post-commit flag change, interrupted guard, and actual-controller
  filter toggles during five body imports at 96/180 columns. Only the two
  initial mode counts occur in that controller scenario.
- [x] Measure five generated 5,000/15,000-record samples with partial flags and
  warmed modes. Toggle-pair badge work falls from 23.24/70.44 ms to about
  0.016 ms; full recounts drop from one to zero. Complete archive and count
  signatures match; flags unchanged, no measured bodies or decoded rows.
  Imports/parity verification are outside timings; this is not complete filter
  transition time, native paint latency or a fix for every full recount.
- [x] Final full suite: 1,159 cases, 1,143 pass and 16 skips. All 85 focused cases
  pass on Python 3.12; self-test, byte-compilation and whitespace pass. Inspect
  two actual draw-cell captures; palette/font illustrative, not native pixels.
- [ ] First cold toggles, real data/flag changes, writes, native input/media and
  continued source coverage remain work. The 96-column filtered header has an
  existing truncation issue; keep it for a separate usability pass. Reddit
  curation choice is still pending, without blocking other progress.

Impeccable's measured approach limited this fix to demonstrated reuse; no schema,
new cache/worker/dependency, controls/theme, source filtering rules, private
settings, accounts, network, paid service, background collector, commit or push.

## Readable narrow list headers — October 14, 2026

- [x] Classify the preceding filter-cache turn as progress. Its actual-controller
  captures exposed the existing 96-column filtered header: "T · 24H + UNDATED
  · ALL PO" instead of a readable collection name and complete filter state.
- [x] Inspect current layout and preserve the incumbent pane widths/theme.
  Factor the header formatter to prioritize identity and filter/search state.
  Omit optional scope detail when it cannot fit; ellipsize long source/search
  text; compact extreme filter counts if needed. Keep source-health NEWEST
  alignment and full wide labels. No filtering/queue/navigation changes.
- [x] Add seven regression cases covering Today at 96/180, all virtual views,
  long topic names, filter counts/search marker, source-health alignment,
  reader/body isolation and focus styling at 96/104/120/180 columns. Before
  implementation, draw captures reproduced identity/suffix clipping; correcting
  an empty-body fixture isolated the intended header assertions.
- [x] Inspect batched before/after actual-controller cells at 96/180 columns:
  narrow now "TODAY · ALL POSTS"; wide still "TODAY · 24H + UNDATED · ALL POSTS".
  Selected row, new own-body token, controls and reader tabs stay intact. Palette
  and font are illustrative, not native Ghostty screenshots or glyph-width proof.
- [x] Full Python 3.14 suite: 1,166 cases, 1,150 pass and 16 skips. All 72 focused
  checks pass on Python 3.12; self-test, byte-compilation and whitespace pass.
- [ ] Native media/input/complex glyph metrics, remaining cold recount/write
  costs and sustained source coverage remain unverified. Reddit-curation
  choice stays pending; the full goal remains active.

Impeccable's adaptation guidance informed content priority only; its web-specific
breakpoints/layout patterns were not applied to curses. No private settings,
accounts, sources, network, paid API, background collector, commit or push changes.

## Native Cohere API release notes — October 14, 2026

- [x] Classify the preceding goal turn as progress: separate image-selection
  cancellation from helper launch ownership and add bounded quit diagnostics.
- [x] Inspect Cohere's current blog/release indexes. The Markdown export lacks
  dates and the HTML is paginated. Verify Fern's documented native RSS route
  rather than adding another HTML/embedded-data scraper.
- [x] Add the official free RSS as `cohere-api` in shared defaults, polling every
  15 minutes while open. Retain all supplied records within response/count/text
  limits, inert readable bodies, official permalinks and publisher-day precision.
  Stable IDs and full-content fingerprints preserve saved/hidden state and
  reopen edited notes. Identical repeated links use the newest supplied day;
  conflicting copies fail the refresh and preserve the cache.
- [x] Add 13 regressions covering own-body isolation, complete archives beyond
  the generic index limit, duplicate/conflict handling, zoned/overflow dates,
  malformed/foreign/ambiguous fields, byte/count/text limits, inert media/scripts,
  edited tails, stale receipts, flags, 304/identical snapshots and failed imports.
- [x] Verify live HTTP/parser/in-memory-cache behavior: 65 supplied records,
  64 distinct notices, February 22, 2022–September 30, 2026. First response
  335,394 decoded bytes; conditional follow-up HTTP 304, zero item writes.
- [x] Run an owned actual-curses check with generated notes: three selected
  bodies render only their own content after source/pane/arrow navigation,
  one metadata request, all workers close. This is not native Ghostty evidence.
- [x] Run 138 focused Python 3.14 checks; all pass. Final 13 Cohere cases pass
  on Python 3.12, including the added date-overflow case. Compile/self-test pass.
- [ ] Resolve the intermittent image-quit cleanup failure. The latest full
  suite ran 1,320 cases with one failure and no skips. New diagnostics show
  `q` received, process exit 1 and `PermissionError` from image-helper group
  signalling in close—not a missing quit key or established image timeout.
  The exact isolated rerun passed in 0.549 seconds; it does not erase the failure
  or prove the cause of the older uninstrumented timeout. Do not loosen the
  completion deadline or suppress a live-child signal denial.
- [ ] Private Cohere activation awaits the user's choice. Read-only source
  comparison confirms the source is absent; Oracle remains intentionally
  disabled, and Claude API activation remains unanswered. No private setting,
  normal cache, account, paid API, service installation, commit or push changed.

Native input/media, broader/sustained model and financial coverage, and Reddit
curation remain incomplete; the full continuous-improvement goal stays active.

## Helper cleanup isolation — October 14, 2026

- [x] Revalidate the preceding signal-denial evidence without assuming an exit
  race. Add test-only bounded observations of the owned child, non-reaping
  status, process group and cleanup caller. Keep argument/body/URL data out,
  preserve signal failures and the original completion deadline, and surface
  logged background denials even when the probe reaches its metrics marker.
- [x] Run finite actual-curses/loopback navigation/quit (20), fast-child exit
  (128) and generated native-sips startup/EOF (24) experiments. No denial
  reproduced; this does not invalidate the prior observed failure or prove its
  root cause. No alternative/fallback signalling or personal media was used.
- [x] Find and reproduce a separate close-loop defect: the first OS signal
  error skipped every later registered helper. Attempt all owned groups, then
  re-raise the first error. Retain worker ownership and non-reaping discipline;
  no signal error is swallowed, handle dropped, or PID prematurely released.
- [x] Add four cleanup regressions and four diagnostic contracts. A real owned
  second helper is stopped following a controlled first denial, while close
  still raises and does not reap. Late close retries and closed admission work.
- [x] Final checks: 74 focused cases pass on Python 3.14; 13 diagnostic/cleanup
  cases pass on Python 3.12. Full suite: 1,328 passed, zero skips, 71.544 seconds.
  Compilation, dashboard self-test and whitespace checks pass.
- [ ] Establish the original native denial's cause. Do not treat an all-green
  run as a resolution; persistent live-child permission failure remains an
  error. Native Ghostty/media and complete sustained coverage remain unproved.

No new production worker/process/cache/polling loop, media geometry, controls,
private sources/settings/cache, accounts, paid API, background service, commit,
push or agent-configuration change. The full goal remains active.

## Cached context for author filters — October 14, 2026

- [x] Inspect one current public r/accelerate RSS response: 25 posts, no flair,
  and no matches for the default title rules. One frequent author mixes news
  and reactions; this sample does not justify automatically excluding that
  author or classifying all image posts as noise. Existing queue membership,
  filters, read/save/hide policy and private settings stay unchanged.
- [x] Add up to three cached titles for the selected author in the existing
  Author filters pane. Preserve original case, exclude saved/hidden posts,
  bound each title to 240 characters and retain only the active selection.
  Use compact metadata, not article bodies, image work or another request.
  Examples yield to selected controls in short panes; existing theme, focus,
  arrows, mouse selection and Enter-to-apply behavior remain unchanged.
- [x] Add eight unit cases and an actual-curses input regression for title
  isolation, zero-query reuse, changed/empty selection, source/config isolation,
  damaged metadata, control characters, bounds, short layouts and unchanged
  preferences/item flags. Inspect the real curses window cells after arrow
  navigation: incremental output may retain a common suffix rather than emit
  a complete title. Keep the original three-second deadline.
- [x] Inspect one batched narrow/wide/empty-selection comparison rendered from
  actual draw cells and the public feed fixture. This is emulated rendering,
  not native Ghostty input, theme, font or media proof.
- [x] Run finite generated 1,000/10,000-record author benchmarks: panel opening
  0.262/0.888 ms; mute plus recount/page 7.059/49.552 ms; 100 warm navigation
  and render operations 4.750/4.684 ms. Body loads stay zero and undo parity
  passes. These single samples do not establish native or cold-disk latency.
- [x] Recheck the approved private sources without editing configuration:
  NVIDIA Financial Results, MiniMax Research, DeepSeek API Updates and Mistral
  API Updates are present at 15-minute intervals. Oracle remains absent.
  Collection stays owned by the open dashboard; no service was installed.
- [x] Final full regression run: 1,337 tests pass on Python 3.14 with resource
  warnings treated as errors (75.287 seconds, no skips). All 25 author cases
  pass on Python 3.12; compile/self-test/whitespace checks pass. The preceding
  full run's one failure was the byte-stream observation, not evidence of a
  stale selected-author preview.

No additional source, account, paid API, background service, private cache
mutation, automatic content policy, commit or push. Broader sustained coverage
and native behavior remain unproved; the full goal stays active.

## Financial filing identity integrity — October 14, 2026

- [x] Classify the preceding turn as progress: cached author examples and
  actual-curses cell assertions are implemented and verified. Keep the broader
  source/coverage goal intact rather than treating that UI refinement as done.
- [x] Check the four approved source adapters against current publisher pages
  and their actual public fetch/parser/in-memory import paths: 58 Mistral API
  notes, 22 DeepSeek API notes, 12 MiniMax research posts and four NVIDIA
  quarterly-results pointers. Mistral revalidates with HTTP 304; DeepSeek's
  identical full response causes zero item writes. The four cold payloads total
  215,327 decoded bytes. Initial sandbox DNS failures are not publisher outages.
  These finite checks do not prove continued availability or complete coverage.
- [x] Reproduce a separate SEC parser defect with two failing tests: duplicate
  selected accession numbers discard later records before comparing metadata,
  even past the display limit. Both record orders can silently choose different
  financial event details. No live SEC conflict or user data loss was observed.
- [x] Bind each selected accession to its supplied known-column values before
  coalescing identical copies. Conflicting metadata rejects the whole snapshot,
  preserves good cache/flags/validators, and allows corrected later snapshots.
  Ignore unconsumed columns and unselected forms as before. Bump only the SEC
  parser request binding to force old snapshots through the new check.
- [x] Add eight regressions: identical copies/order, seven conflicting field
  variants in both orders, malformed later copies, conflict beyond the output
  limit, ignored noise, rejection/recovery state, old validator invalidation,
  and actual-curses save/refresh/error/quit using disposable records and cache.
  Correct test assumptions about hidden-row retrieval and initial Today scope;
  do not change production visibility or relax the three-second input deadline.
- [x] Pass 100 focused Python 3.14 cases and all eight new cases on Python 3.12.
  Compile/self-test/whitespace checks pass. Finite 1,000–4,000-row generated
  samples take 16.963–50.379 ms and 1.98–5.90 MB peak traced Python allocations
  in the updated parser. No new fetch, helper, worker, persistent cache or UI work.
  These figures are not native latency, process RSS or a memory-leak guarantee.
- [x] Final full Python 3.14 run: 1,345 tests pass with resource warnings treated
  as errors, no skips (71.477 seconds). This verifies the scoped parser change,
  not live SEC fault behavior, native Ghostty pixels or complete coverage.

No private source/config/cache/contact change, live SEC request, service,
schedule, paid API, source activation, automatic Reddit policy, commit or push.
Native behavior and sustained complete coverage remain unproved; goal active.

## Shared-host source admission — October 14, 2026

- [x] Classify the preceding turn as progress: reject conflicting SEC filing
  identities and verify the four approved official source imports. Move to
  expert/workflow reliability without reopening the completed filing change.
- [x] Check all four configured free expert feeds through actual public HTTP,
  parsing and an isolated in-memory cache: each supplies 20 readable posts,
  with individual dates/text/images preserved. At most two feed fetches per
  source are allowed, excluding redirects; no linked page/media/account access.
  This verifies current imports, not a complete X timeline or lasting availability.
- [x] Reproduce two scheduler failures: a manual same-server feed batch fills
  all three source slots, and a due independent model source cannot start until
  a held job is released. Five generated real-worker baseline samples confirm
  the model starts after the 150 ms fixture hold (median 153.081 ms).
- [x] Limit the open reader to two pending HTTP jobs per configured hostname
  within its existing three-slot budget. Skip blocked hosts without losing due
  work, manual FIFO/force intent or fresh validator state. Count unconsumed
  results until their owner polls them. Derive admission from the existing
  pending set; add no worker, request, host inventory, cache or polling interval.
  Gmail/local paths and the separate one-shot collector remain unchanged.
- [x] Add 11 regressions for host equivalence, independent-host capacity,
  rejected submissions, pending-result ownership, manual coalescing/state,
  overdue work, non-HTTP jobs and actual workers/controller behavior. In the
  owned curses check, a manual model refresh, keyboard/wheel movement and clean
  quit work while two same-host jobs remain held; all worker threads terminate.
- [x] Correct older global-budget/wheel fixtures to represent independent
  hosts, preserving their exact three-slot load, motion, commit and timeout
  assertions. The first focused run exposed two fixture assumptions; the first
  full run exposed the three wheel cases. Exact reruns pass; do not weaken the
  tests or treat those earlier runs as green.
- [x] Run five updated admission samples: model starts before the hold is
  released (median 0.083 ms), all four jobs run once, global pending stays three,
  host pending stays two and final thread counts match. This is generated
  admission timing, not live request/content latency, native paint or leak proof.
  The separate cadence-priority benchmark still fills three independent slots.
- [x] All 14 host/wheel cases pass on Python 3.12. Byte compilation, dashboard
  self-test and whitespace checks pass. Document the same-host batch tradeoff,
  literal-host/redirect limits and unchanged one-shot collection path.
- [x] Final full Python 3.14 run: 1,356 tests pass with resource warnings as
  errors, no skips (71.865 seconds). The earlier three wheel-fixture failures
  remain recorded above; the final run includes all corrected stress cases.

No private config/cache/contact/source activation, automatic Reddit policy,
paid API, new service, commit, push or native-app control. Native input/media,
stronger Reddit curation and sustained coverage remain work; full goal active.

## Official Model Studio availability coverage — October 14, 2026

- [x] Classify the preceding turn as progress: shared-host admission now
  prevents a stalled feed server from using every source slot. Keep that change
  intact and investigate a distinct coverage gap in repository-only Qwen data.
- [x] Check official sources before implementing: the new Qwen blog HTML
  advertises no feed, and its legacy advertised RSS supplies 44 posts ending
  September 23, 2025. Do not add that stale feed as current release coverage.
  Find Alibaba's current public model-lifecycle/availability tables instead.
- [x] Add `modelstudio-models` to shared defaults as a complementary official
  source, preserving Qwen repository metadata. Read no scripts, linked articles,
  models, media or accounts. Explicitly label publisher dates as regional/API
  availability, not a model's original worldwide release. Partner models are
  included as supplied; no AI ranking or unsupported global-launch claim.
- [x] Parse all supported tables into one stable note per supplied day. Keep
  regions, service scopes, IDs/aliases and descriptions attached to their rows.
  Missing scopes stay missing. Normalize presentation order, coalesce identical
  copies, reject conflicts/partial layouts and bound bytes/rows/days/nesting/text.
  Fingerprint complete daily metadata before shortening previews; edits reopen
  read state without losing saved/hidden flags. Shared-document links do not
  collapse separate days; no fabricated day permalink or fetch-time date.
- [x] Add 17 regressions, including complete archives past the generic index
  limit, mixed publisher table widths, row/body isolation, inert/hidden content,
  limits, stale read receipts, HTTP fingerprint changes beyond excerpts, parser
  binding, paged queues, cache failure preservation, parser release and actual
  curses source/arrow navigation. All 53 focused Python 3.14 and 17 new Python
  3.12 cases pass; compilation/self-test/whitespace checks pass.
- [x] Verify real public HTTP/parser/in-memory cache against an independent
  publisher-row inventory: 762 rows across six regions, 208 availability days,
  July 12, 2024–October 9, 2026. Both requests receive 432,108 decoded bytes;
  no HTTP 304. Identical content causes zero item writes. Five parse samples
  median 72.822 ms; one traced allocation peak 1,495,226 bytes. These are finite
  provider/fixture checks, not total app memory, wire bytes or lifetime guarantees.
- [x] Run a saved-public-document probe through the real prepared worker,
  disk-backed disposable SQLite, paged queues and curses cells. All 208 days
  persist; the selected first/two bodies show their own dates. One commit takes
  5.456 ms; arrow-to-owned-frame acknowledgement 3.273 ms; payload availability
  to the first owned frame 170.426 ms. All workers close. Fix an escaped-newline
  defect in the initial probe and compile its bootstrap before future launches;
  preserve the original completion deadline. Not native Ghostty paint evidence.
- [x] Final complete Python 3.14 suite: 1,373 tests pass with resource warnings
  treated as errors, no skips (72.273 seconds). The later probe-only escaping/
  cleanup edits are separately compiled and exercised; app source is unchanged.
- [ ] Private activation awaits the user's choice. Explain the initial archive
  and measured cost: about 422 KiB decoded/poll, or 40 MiB for 24 hours open at
  15-minute intervals, excluding startup/manual refreshes. Do not treat the
  optional question as consent or infer wire-transfer savings.

No private config/cache/contact change, paid inference/X access, service,
scheduled collector, automatic Reddit policy, commit, push or native-app control.
Continued provider availability, complete release/financial coverage and native
behavior remain unproved; full goal active.

## Compact cold badge recounts — October 14, 2026

- [x] Profile generated 1,000/5,000/15,000-record archives before changing the
  query. Add an opt-in four-topic fixture and source-code hash to the existing
  finite count probe; preserve its original topic-free default and callers.
  Both filter modes include duplicates, partial flags and saved exceptions.
- [x] Keep the single metadata-only materialization fence and indexed targeted
  restrictions. Retain boolean filter/Today membership instead of reason strings
  and timestamps. Count physical-source distinct stories directly; compute one
  absent/read-only/any-unread state per combined story/view instead of repeating
  membership for two aggregates. Preserve rule priority, saved exceptions and
  legacy nonbinary flag semantics. No schema, index, cache or UI/input change.
- [x] Reject a distinct-counter-per-combined-view experiment: it is slower than
  the baseline. Retain only the measured compact/three-state query improvement.
- [x] Add six regressions covering topic/update badges, duplicate flag matrices,
  overlapping day-only dates, bound quoted/Unicode groups, flag/source deltas,
  two-read-member groups, compact fence columns and legacy saved values. The
  existing single-statement, once-per-member rule evaluation, denied original
  data/summary access, interruption/retry and indexed-scope tests remain green.
- [x] Compare identical grouped fixtures: all count/archive hashes and literal
  filter evaluation counts match. Rich-rule default-mode medians fall from
  6.20/27.82/84.98 ms to 4.53/22.56/69.35 ms at 1k/5k/15k records. The 15k
  include-filtered median falls from 81.18 to 71.70 ms. These are five-sample
  warm-file timings on Python 3.14.8/SQLite 3.53.4, not cold-disk/native latency.
- [x] At 15k with rich rules/default mode, temporary SQLite allocation falls
  from 6,898,224 to 4,987,488 bytes. Each tested recount is one statement,
  decodes no rows/bodies, changes no archive bytes and retains zero additional
  SQLite allocator bytes after completion. Three finite allocation cycles are
  not RSS, a global memory bound or absence-of-leaks proof.
- [x] Exercise real read mutations through generated queue-to-cell draws at
  15k records. Today/source keep zero page reloads; Unread rebuilds membership
  normally. Median read-to-owned-draw work is 4.02/1.74/12.15 ms for Today,
  source and Unread respectively; incremental/full badges match. The simpler
  fixture has no rich rules/topics, so its 32.65 ms cold recount is not directly
  comparable to the grouped rich-rule measurement above. Not native paint.
- [x] Full suite: 1,379 tests pass, no skips, with ResourceWarnings as errors
  (74.781 seconds). All 120 focused cases pass on Python 3.12. Compilation,
  dashboard self-test and whitespace checks pass.

Matched reports are in the temporary `signal-dash-queue-profile.g3KA2gkK9R`
directory (`topics-before.json`, `topics-final.json`, `read-draw-final.json`).
Full cold recounts still scale with archive history and remain synchronous.
No private data/settings, source activation, background service, paid call,
commit, push or native-app control. Native interactions/media, Reddit policy and
complete sustained release/financial coverage remain work; full goal active.

## Reuse active article bodies across header changes — October 14, 2026

- [x] Classify the preceding turn as progress: the cold-count query is faster
  with unchanged badges. Follow Impeccable's measure-first UI workflow for a
  separate foreground path, preserving the incumbent theme/layout/controls.
- [x] Recheck slow-image isolation before changing it. With two owned 2.5-second
  thumbnail helpers stalled, arrows/wheels reach the newly selected body in
  7.24/5.64 ms. Image commands follow in 434/437 ms; obsolete helpers never
  finish, pending jobs stay three, active jobs two, no image errors and workers
  close. This is controlled preparation/command evidence, not live/native media.
- [x] Find a distinct recurring reader stall: changing an age or other header
  field invalidates formatting of the entire unchanged body. Capture matched
  100k/500k plain/HTML baselines, including complete output and rendered cells.
- [x] Extract the existing header composition without changing its output.
  Recompose it with the current body's lines only when mode, complete body key,
  exact body reference and width agree. Store only its boundary and a reuse bit,
  not another body/history cache. New content, body references, width or comments
  use the full formatter. Validate resolved-body fingerprints before reuse so
  transient cache failures and substituted headline-only hints remain retryable.
- [x] Add 11 regressions for exact header/body output, varying media slots/errors,
  changed bodies/widths/modes, same/different cached references, cleared/disabled
  LRUs, failed loads, headline-only/empty content and clearing all active state.
  Actual 96/180-column curses checks combine raw SGR wheel movement with moving
  age labels, assert zero full formatting calls, inspect own-body cells, preserve
  archive/read flags and close workers. Keep original completion deadlines.
- [x] Correct two new fixture defects without changing app behavior: an image
  fixture was not actually headline-only; the instrumented formatter lost its
  cache-cleanup hooks. Bounded owned-PTY diagnostics identify the quit failure as
  missing `cache_clear`, not input loss. Use `functools.wraps`, then rerun the
  exact failed cases. These earlier failed runs are not reported as green.
- [x] In five-sample final comparisons, 500k plain/HTML header-update medians fall
  from 59.716/79.104 ms to 0.117/0.232 ms, with zero full-formatter misses instead
  of five. Complete output, cache bounds and active-layout release pass at both
  sizes. First layouts remain 62.338/132.182 ms: this is not an asynchronous
  first-open implementation or a fix for every potential input stall.
- [x] Raw-wheel/age-update probes on a 440k complete body measure 0.66–2.31 ms
  from decoded event to actual owned curses draw. Both directions preserve
  scroll positions 3/0, own-body cells, zero full formatting calls, original data
  and unread state. This is not native input-to-paint or a long-session claim.
- [x] Compare and inspect four rendered before/after pairs in one batch: age and
  preview-failure states at 96/180 columns. Every cell/style matches; no visual
  adjustment or second polish loop is needed. Images are illustrative emulated
  cells, not native terminal pixels/theme fidelity.
- [x] All 1,390 tests pass with ResourceWarnings as errors, no skips (73.604 s).
  All 85 focused cases pass on Python 3.12; compilation, self-test and whitespace
  checks pass. Final benchmark app-source hash matches the tested implementation.

Reports and comparison images are under temporary
`signal-dash-reader-headers.WE3cEJlmv9` (`before.json`, `final.json`, four
`*-comparison.png` files). No private sources/cache/settings, paid API calls,
background service, commit, push or native-app control. Very-large first opens,
native media/input, curation and sustained release/financial coverage remain
unverified or incomplete; the full goal stays active.

## Cancellable large-article preparation — October 14–15, 2026

- [x] Treat the preceding header-reuse pass as progress, not a solution for
  synchronous first opens. Follow Impeccable's measure-first workflow for this
  separate path and preserve the existing terminal theme, layout and controls.
- [x] Add one lazy body-formatting worker to the interactive reader. Classify
  large cached records by encoded size without decoding their JSON on the input
  thread. Use SQLite record metadata where supported, with a tested fallback
  for older builds. Raw body thresholds use characters, not encoded bytes.
  Disk-backed worker reads use a separate read-only connection, closed before
  parsing. Private in-memory caches still load the body on their owning thread.
- [x] Show the selected header and a preparation message before the full body
  is ready. Bound work to one active and one latest queued request, cancel on
  navigation/content/mode/width changes, reject stale results and release owned
  state on close. Do not add a history cache, dependency or content truncation.
  The worker never writes terminal output or global derived-content caches.
- [x] Keep pending and failed bodies unread on automatic departure; preserve
  normal read-on-leave once content appears. Retry failed preparation with `r`,
  including an unchanged source response. Final review found that clearing a
  loading layout for a too-small terminal could restore its readable default:
  make empty/cleared layouts unreadable and add unit plus real-input resize
  regressions. Manual read/save/hide actions remain unchanged.
- [x] Add 22 tests across `test_reader_work.py` and `test_reader_async_ui.py`.
  Cover 440 exact standard-wrapper comparisons, chunked HTML extraction,
  large/small/disk/in-memory bodies, connection ownership and close-before-parse,
  fingerprints, generic errors/retry, cancellation, header reuse, stale work,
  resize/mode/invalid widths and rapid-selection payload bounds. Real curses
  probes hold preparation while sending keys, then verify own-body cells,
  expected read flags, source-body preservation and closed workers.
- [x] Fix new retry-fixture mistakes explicitly: a full refresh legitimately
  replaced the body reference, and the first unchanged-response stub also
  suppressed startup loading. Restrict that stub to post-startup retries and
  retain the original deadlines. Earlier failed runs are not green evidence.
- [x] Final full suite: 1,412 tests pass, no skips, with ResourceWarnings as
  errors (75.187 seconds). All 99 focused cases pass on Python 3.12 (6.761 s).
  Later benchmark-label and first-pending telemetry corrections change only
  helpers; the exact retry test is rerun separately. Compilation, dashboard
  self-test and whitespace checks pass.
- [x] Compare the same current renderer synchronously and asynchronously on
  a generated 546,038-character structured article: three samples per strategy
  at 96 and 180 columns. Header medians fall from 88.195/86.769 ms to
  1.727/1.598 ms. Complete-body medians rise to 118.848/121.448 ms. This is an
  interaction/completion tradeoff, not faster body parsing or a universal
  responsiveness claim. Complete layout hashes and expected read flags match;
  selected source bodies remain unchanged and every worker closes.
- [x] Exercise nine held-worker scenarios: navigation, completion, quit and
  minimize/restore at both widths, plus retry at 96 columns. Leaving a pending
  body acknowledges its next owned frame in 0.433/0.590 ms; quit completes in
  roughly 13–16 ms. Pending departures stay unread; completed bodies follow
  normal read-on-leave. Holding a worker proves lifecycle isolation, not CPU-
  saturated or native-device input latency.
- [x] Inspect one batch of 12 rendered loading/complete/error states at
  96/180 columns and 20/40 rows. Full states match the independent synchronous
  renderer. Final report frames exactly match those inspected images, and
  production component hashes match the tested final source. No extra visual
  adjustment is needed. Blank media slots and emulated cell images are not
  native raster placement or Ghostty theme-fidelity evidence.
- [ ] Native Ghostty input-to-paint behavior and actual media remain unverified.
  Active-body memory still scales with document size. The standard tokenizer
  can spend significant time on a single very long paragraph/token; its
  interpreter/input effect needs a separate measured experiment. Comments,
  headers and other synchronous paths are outside this change, and the earlier
  small-body soak does not prove long-session behavior of this new worker.

Final report and inspected contact sheets are in temporary
`signal-dash-async-reader.yWHy5dvq1B` (`final-verified.json`,
`states-96x20.png`, `states-180x20.png`, `states-96x40.png`,
`states-180x40.png`). No private configuration/cache/source activation, account,
contact, paid API, service, scheduled collector, commit, push or native-app
control in this pass. Sync remains while-open only; the full goal stays active.

## Keep input responsive during CPU-bound reader tokenization — October 15, 2026

- [x] Classify the preceding large-reader pass as progress. Its held-worker
  cancellation tests do not prove responsiveness while Python is doing real
  formatting. Follow Impeccable's measure-first workflow, preserving the
  incumbent theme, layout, content and controls.
- [x] Add a finite owned-curses CPU probe with generated 128 KiB/1 MiB tokens,
  hyphenated tokens and paragraphs. Instrument the real wrapping call without a
  sleeping/held worker. Compare parent raw-input timestamps with the child work
  interval and next owned draw/exit; exclude missed intervals from summaries.
  Measure complete wrapping separately and retain component source hashes.
- [x] Find 1 MiB navigation stalls of roughly 79–110 ms with the previous
  tokenizer. Component measurements attribute most initial blocking time to its
  whole-paragraph regex. Bound standard tokenizer calls to 8,192 characters at
  safe whitespace boundaries; scan long space/dash/token runs with cancellation
  between bounded windows. Preserve default em-dash and Unicode single-hyphen
  boundaries with fixed-neighbor tests, not an unbounded token regex. No extra
  process/thread/cache/dependency, content truncation or UI geometry change.
- [x] Reduce the first candidate's avoidable hyphen overhead: a fixed-neighbor
  regex replaces several per-character classification calls while remaining
  bounded. Keep the remaining synthetic hyphen-heavy completion tradeoff visible
  rather than presenting responsiveness as universally faster formatting.
- [x] Add ten regressions: seven tokenizer cases include 15,625 exhaustive
  short forms forced across tiny windows, seeded mixed Unicode/whitespace,
  production-size boundaries, exact complete output, bounded standard-regex
  input and cancellation before output. Three probe tests cover finite arguments,
  full hashes and actual CPU-busy navigation/read-state/worker cleanup. No
  machine-specific timing threshold is imposed on CI.
- [x] Final full suite: 1,422 tests pass, no skips, ResourceWarnings as errors
  (76.294 seconds). An earlier restricted run had 16 skipped loopback fixtures
  and is not the complete result. All 79 focused Python 3.12 cases pass;
  compilation, self-test and whitespace checks pass. Later capture-option/helper
  edits are separately compiled and exercised; production source stays frozen.
- [x] Run final control/current probes serially after the suite. All 72 input
  injections fall inside real work; source bodies, expected read flags and
  worker closure pass. For 1 MiB token/hyphenated-token/paragraph cases, three-
  sample navigation medians fall from 79.372/110.095/98.133 ms to
  21.420/9.034/23.391 ms. Quit medians fall from 75.891/109.403/94.600 ms to
  9.908/10.639/11.207 ms. These are parent-input-to-owned-frame/exit timings,
  not native input-to-paint, sustained load or a wall-time guarantee.
- [x] Compare 36 complete wrapping samples with exact hashes: 1 MiB unbroken
  token medians improve from 182.447 to 115.840 ms; ordinary paragraph wrapping
  is 115.201/117.184 ms; synthetic hyphen-heavy tokens increase from 123.103 to
  142.980 ms. Preserve every line and record this cost rather than truncating
  difficult content or selecting only the favorable fixture.
- [x] Inspect a single batch of 12 loading/complete/error captures at 96/180
  columns and 20/40 rows. Complete cells match the independent synchronous
  renderer; actions and controls remain in place. The illustrative Menlo renderer
  lacks Japanese glyph fallback: its boxes are not proof of native glyph or
  terminal-cell width behavior. Empty media slots are not raster evidence.
- [ ] Native Ghostty input/media, new-worker long-session memory behavior and
  complete sustained release/financial coverage remain unverified. Complete
  active-body memory, long-word output copying and other normalization/decoding
  steps still scale with document size. Bounded regex scans do not establish a
  universal latency bound or prove the absence of memory leaks.

Reports and inspected contact sheets are under temporary
`signal-dash-reader-cpu.Zxto029ZgS`: `verified-control.json`, `verified.json` and
four `states-*.png` files. No private settings/cache/source changes, account
access, live-provider requests, paid API, scheduled/background service, commit,
push or native-app control. While-open syncing and the full goal remain intact.

## Measure while-open expert-feed catch-up windows — October 15, 2026

- [x] Classify the preceding CPU-input pass as progress. Inspect the existing
  release/financial readers without assuming a successful fetch proves catch-up:
  official API archives, recent-50 investor pointers and the quarterly recent-four
  catalogue retain their documented limits. Do not install closed-app collection
  or invent complete financial/release coverage from those limits.
- [x] Investigate the shorter expert RSS windows. Verify the provider's public
  RSS/Atom documentation permits 1–100 entries. Add an opt-in transient `--count`
  override to the existing public-only probe, preserving other query parameters
  and never editing shared/private configuration or the original cache.
- [x] Report oldest/newest supplied dates, dated counts, observed spans, attempts
  and successful decoded body bytes. Keep the production worker-local owned
  20-second transport, maximum two feed fetches and two concurrent checks. Restore
  the temporary instance meter on every exit so it retains no bound-method cycle.
  Exclude error bodies, headers, redirects and compression from byte claims;
  report invalid/missing publication dates as unknown, not fetch time.
- [x] Add six regressions: finite known-origin overrides, query parameter bytes,
  successful-byte accounting, closed-error RSS-to-Atom accounting, missing dates,
  meter/owner cleanup, and 20-to-100 snapshot flag/body/paged-queue preservation.
  One test includes multiple assertions for the 100 distinct supplied bodies.
  Fix the initial HTTP-mocking fixture, which disabled the very transport being
  measured, and explicitly close its synthetic HTTPError. Earlier failed/noisy
  checks are not reported as clean verification.
- [x] Make eight cold unauthenticated public feed requests across four experts,
  comparing 20 and 100 items per source. Every request succeeds in one feed
  attempt; every snapshot round-trips with original order/content/identity intact
  through disposable in-memory SQLite. No articles, media, private cache, account
  or X developer/paid access. This tests current transport/parser/cache, not
  timeline completeness, native rendering or continued service availability.
- [x] Record observed publication spans: Boris 8.092→61.920 days, Thariq
  7.019→33.205, Pete 4.772→15.517 and Mollick 1.882→13.423. A range does not
  establish that every intervening post was supplied. One of Pete's 100 entries
  lacks extracted body text; do not label all supplied entries readable text.
- [x] Record total decoded successful bodies: 73,374→357,475 bytes per four-feed
  full poll. At unchanged sizes and 16 half-hour polls over eight hours open,
  about 1.120→5.455 MiB. Startup/manual requests, headers, redirects, failures,
  media and wire compression are excluded; this is not measured ongoing network
  usage or total disk growth. Wider fetch observations are 3.1–4.7 seconds versus
  0.7–1.4 seconds, not terminal-input latency or a fixed service budget.
- [x] Full suite: 1,428 tests pass with ResourceWarnings as errors, no skips
  (78.362 seconds). All 30 focused cases pass on Python 3.12; compilation and
  whitespace checks pass. This pass changes a diagnostic and tests/docs, not
  runtime UI behavior or source-fetch defaults; no native visual claim is made.
- [ ] Ask whether to increase the four private expert feeds to 100 entries at
  their existing 30-minute interval. Preserve 20 until answered; the optional
  question is not consent and does not block other goal work. Larger initial
  Unread backlog and best-effort/closed-app limitations remain explicit.

Reports are under temporary `signal-dash-source-windows.j9cZn3MMxi`
(`count-20.json`, `count-100.json`, `others-20.json`, `others-100.json`).
Private/shared source counts and all other settings remain unchanged. No paid
call, schedule/service, commit, push or native-app control. Full financial/model
coverage, native input/media and new-worker long-session behavior remain work;
the complete goal stays active.

## Stress the large-reader worker in longer sessions — October 15, 2026

- [x] Classify the preceding feed-window diagnostic as progress. Keep the
  optional 100-post choice pending, without changing source limits. Inspect the
  existing session probe: its roughly 4 KB bodies never start the new large-body
  worker, so its earlier two-hour result cannot verify this worker's lifetime.
- [x] Extend that generated workload with opt-in `--large-body-chars`: zero
  preserves the previous fixture; 32,768–1,048,576 payload characters enlarge
  only three early rows per physical source. Validate a 16 Mi-character aggregate
  large-payload limit before creating fixtures. Mix normal, unbroken-token and
  structured HTML bodies, retaining complete unique prefix/end markers.
- [x] Track reader starts, completions, cancellations, unreadable outcomes,
  pending frames and verified complete large-body displays. Classify every
  settled job and check loading layouts remain unreadable. Use generated compact
  metadata to validate large bodies after drawing, without warming the UI body
  cache or allocating another joined whole article merely for the check. Keep
  worker/cache limits and the existing real import/final badge-parity checks.
- [x] Add three regressions for finite/aggregate fixture bounds, deterministic
  text shapes and a real short controller session with pending/completed large
  readers and complete end markers. All 20 probe cases pass. All 52 focused
  reader/probe cases pass on Python 3.12. Full suite: 1,431 tests pass, no skips,
  ResourceWarnings as errors (80.420 seconds); compilation/whitespace checks pass.
- [x] Run 300.02 seconds untraced with attribution: 5,000 records, eight physical
  sources, 24 large articles with 524,288-character payloads, 50 ms action pacing,
  generated images/search/imports/flags/raw keys and SGR input. Complete 5,158
  actions, 137 imports and 1,166 reader jobs: 704 completed, 462 cancelled, zero
  unreadable outcomes. Verify 3,838 own bodies, including 215 complete large-body
  displays; 1,515 pending draws remain unreadable. No recorded budget or final
  badge-parity failure. This is the generated controller, not native rendering.
- [x] Observe RSS, not merely peak counters: one-minute sampled medians are
  161.594/158.977/152.438/121.062/139.125 MiB. The sampled peak is 225.297 MiB,
  not a between-sample or universal process bound. Worker count settles at five,
  Python threads at ten; sampled reader pending count is at most one. Cleanup
  leaves one thread, three descriptors and zero reported SQLite allocation.
  RSS after cleanup is about 159.94 MiB; do not claim it returns to startup RSS.
- [x] Run a separate 120.22-second traced workload with the same fixture/pacing:
  458 reader jobs, 168 completed and 290 cancelled, zero unreadable outcomes;
  all workers close and final counts/resources pass. Tracing begins after seed
  and changes execution timing. Traced 30-second interval medians rise from about
  3.55 to 6.18 MiB; they are not a flat heap baseline. The active-exit snapshot
  retains about 9.51 MiB, falling to about 1.26 MiB after resource closure/forced
  GC, mostly diagnostic grid/timing/report allocations. This excludes pre-seed
  allocations and is not whole-process RSS or proof that no leak can exist.
- [x] Preserve an unresolved performance finding rather than calling the app
  lag-free. The untraced controller tail median/p95 is 2.819/54.411 ms and its
  worst key turn is 339.733 ms during refresh. Inclusive attribution includes
  202.766 ms across 44 `page()` calls, 71.617 ms before-source count work and
  58.325 ms commit work. Page calls include cache hits, not 44 proven SQL reads;
  nested work, scheduling/background contention and cold queries need a separate
  isolated comparison before choosing a fix. No causal diagnosis is asserted.
- [ ] Native Ghostty gestures/paint, video/audio/FPS, all-day large-reader memory
  behavior and complete sustained release/financial coverage remain unverified.
  This phase strengthens tests/diagnostics; it changes no runtime UI or source
  behavior and does not certify the entire objective as complete.

Reports are in temporary `signal-dash-large-reader-soak.9ASxzBT1gK`
(`short.json`, `five-minute.json`, `traced-two-minute.json`). All owned runs have
finished and cleaned their disposable fixture directories. No private data,
network, paid access, source/config change, service/schedule, commit, push or
native-app control. The full goal remains active; source-refresh latency is the
next measured performance concern.

## Bound SQLite write handoffs under CPU contention — October 15, 2026

- [x] Treat the preceding large-reader soak as progress, not completion. Isolate
  one 625-row source import in a generated 5,000-record/eight-source archive,
  measuring before-count checks, commit, after-count checks and drawing with
  zero/one continuously busy real source-preparation thread. Separate wall time
  from calling-thread CPU. No provider requests, private cache or delay gate.
- [x] Correct the diagnostic before choosing a fix. The initial SQL trace
  callback amplified contention by adding callbacks inside SQLite/trigger work;
  retain `before.json` as an invalid performance baseline. Count DB-API calls
  with a connection subclass instead, with a regression forbidding trace
  callbacks in the measured probe. API calls are not internal SQLite steps.
- [x] Reject two unsuccessful approaches: 1/0.1 ms global Python timeslices
  still left large commit stalls; periodic source-preparation yields did not
  materially improve commits. Remove the yield prototype, and leave the app's
  interpreter scheduling unchanged. Optional timeslice experiments exist only
  in the finite diagnostic and restore their prior value even on failure.
- [x] Replace per-row `executemany` handoffs with ordered VALUES batches, within
  64 rows, SQLite's actual variable limit and a conservative 2 MiB UTF-8 text
  estimate. Estimation does not encode/copy articles. Permit one oversized row
  on its own rather than truncating content. Keep the transaction, SQL conflict
  logic, flags, HTTP state, retention and prepared metadata repair unchanged.
  Group only consecutive identical note-review digests so duplicate IDs and a
  note changed/restored within the same snapshot keep their original semantics.
- [x] Add eleven tests: complete original-writer parity at high/999/minimum bind
  limits, bounded statement count, late-batch rollback, empty snapshots,
  payload-budget/oversized-original preservation, fresh-statement bind failure,
  finite diagnostic bounds, real CPU-pressure frame/archive/count/flag parity,
  original-writer/no-trace parity, timeslice restoration after an error and
  exactly seven reusable statement shapes across changing feed sizes.
  An initial too-low-limit fixture reused a previously compiled SQLite statement;
  disable statement caching in that fixture, not in the application.
- [x] Catch and fix cached binding retention before handoff. Arbitrary 1..64
  batch sizes retained 22,393,952 native SQLite bytes in a finite changing-size
  fixture. Restrict batches to 1/2/4/8/16/32/64 rows, still within byte/bind
  budgets; this retains 2,472,944 bytes with the exact same archive. A second
  cycle measures 2,486,624 bytes, and close returns SQLite allocation to zero.
  The original row writer measures 1,056,592 bytes, so batching adds about
  1.4 MB in this fixture; do not claim a memory reduction against that original.
  These are SQLite allocator measurements, not RSS or an all-day leak proof.
  [SQLite reset retains bindings](https://www.sqlite.org/c3ref/reset.html),
  and [CPython caches statements](https://github.com/python/cpython/blob/v3.14.0/Modules/_sqlite/cursor.c).
- [x] Run separate five-sample original-writer/current-writer comparisons on
  the final seven-shape code. Quiet commit medians: 11.549/12.891 ms (small
  overhead, not a quiet-path speedup). With one continuously busy preparer:
  998.964/155.716 ms wall and 60.407/19.623 ms calling-thread CPU. Whole measured
  workloads: 9.377/3.610 seconds, with 184/70 complete background preparations
  (about 19.6/19.4 per second). The faster commit did not
  come from stopping or suppressing the worker. Full archive signatures, all
  five complete frame hashes, flags and independent badge counts match.
- [x] Verify current component/probe hashes and inspect the four-panel rendered
  cell comparison. The final own-body marker, selected row, badges and controls
  match with/without pressure and across writers. Colors are illustrative;
  these are generated grid cells, not native Ghostty paint or raster placement.
- [x] All 65 focused writer/import/controller/lifecycle cases pass on Python
  3.12. Prior full-suite runs passed 1,440 and 1,441 tests on the row-only and
  payload-bounded intermediates. Do not use those as final seven-shape evidence.
- [x] Finish 60.03 seconds of the mixed workload on the final seven-shape
  writer: 5,000 records, eight sources, 24 large 524,288-character payloads
  and 50 ms pacing.
  Complete 1,014 actions, 33 imports, 748 own-body checks (45 large), and 235
  reader jobs: 153 completed, 82 cancelled, zero unreadable outcomes. Pending
  frames remain unreadable; full counts match and all workers close. Cleanup
  leaves one Python thread, three descriptors and zero SQLite allocation.
  This is finite generated controller/sips evidence, not an all-day leak proof.
  Key-to-owned-draw median/p95/max: 2.663/62.712/300.919 ms. The worst turn
  includes 200.666 ms across 44 page calls (including cache hits), 33.620 ms
  commit and 59.400 ms before-count work. Inclusive timings are not additive;
  do not claim improvement against a different-duration historical run.
- [x] Recheck compilation on Python 3.14/3.12 and whitespace after the final
  seven-shape source edit. Component/probe hashes match the final reports.
- [x] Final full suite: all 1,442 tests pass, no skips, with ResourceWarnings
  as errors (80.770 seconds). All owned probes/tests have terminated; no helper
  or pressure job is intentionally left running.
- [ ] Remaining contention: source membership checks still measure roughly
  246 ms before and 200 ms after import with one continuously busy preparer;
  drawing is about 70 ms. The targeted writer change does not solve these
  other foreground read/handoff costs or prove a native latency budget.

Final comparisons/cell review are in temporary
`signal-dash-refresh-contention.r37fsmYsfG` (`ship-row.json`,
`ship-values.json`, `ship-comparison.json`, `ship-refresh-parity.png`,
`ship-mixed-minute.json`, `binding-before.json`, `binding-after.json`,
`binding-original-row.json`). Earlier reports
are explicitly intermediate experiments, not the final-code comparison. No
schema, layout, controls, dependencies, services, source/private-config setting,
paid access, commit, push or native-app control changed. Full model/financial
coverage, native media/input and all-day memory behavior remain open; the full
goal stays active.

## Keep source preparation from monopolizing foreground reads — October 15, 2026

- [x] Classify the preceding bounded-writer turn as progress, not completion.
  Attribute one cold drawn page with coarse timers around member loading and
  cache-cost accounting. Under one continuously busy preparer, member loading
  grows from about 1.8 to 36 ms while cache accounting stays about 1.3 ms.
  Preserve the existing layout, controls, source preferences and network policy.
- [x] Test then remove compact per-row JSON transfer. It offers only a modest
  gain and leaves larger stalls; the first prototype also shadows a page-cache
  stamp with a timestamp. Existing tests catch repeated reads, bad cache keys
  and read-state errors. Fix that prototype before measuring it, then remove
  the entire approach rather than retaining an unnecessary representation
  change. Queue-store bytes return exactly to their preceding SHA-256
  `8b0f21fb16305d35e6cf7d7ac7949a5c6e19b75b28e898588293858b42bdddb8`.
- [x] Extend the finite contention probe with coarse page-part timings, actual
  page-query/decode guards, exception-safe reader/cache cleanup and separate
  fixed-work preparation costs. Rendered-cell equality alone must not certify
  bounded work: a deliberately broken cache is now rejected even if cells match.
- [x] Opt source workers into a 2 ms elapsed-work target, checked only between
  completed records, followed by a requested 1 ms pause when more records remain.
  Keep one active CPU cache-metadata preparer; waiting source workers block
  without spinning. Fetching remains outside that lock and concurrent. Direct
  synchronous cache callers take neither the lock nor the timer/pause path;
  unchanged/304 results bypass preparation. No new process, dependency or thread.
  Individual rows can exceed the target, and [sleep scheduling can exceed the
  request](https://docs.python.org/3.14/library/time.html#time.sleep): no hard
  input/preparation deadline is claimed. The underlying [CPython row conversion
  releases the GIL](https://github.com/python/cpython/blob/v3.14.8/Modules/_sqlite/cursor.c),
  making contention at many small SQLite calls relevant to these measurements.
- [x] Add thirteen tests for synchronous/no-op behavior, reset budgets,
  complete IDs/note fingerprints/bytes, no unnecessary final pause, validation
  before body-store access, refresh-state preservation, failure atomicity,
  actual worker pause/SQL ownership/cleanup, concurrent fetching with serialized
  preparation and completion of both requests, and diagnostic cache/cost guards.
- [x] Change the session workload to replace only provider loading, leaving the
  real `refresh_prepared_source` wrapper in place. Its integration test checks
  that generated source refreshes actually opt into this policy.
- [x] Run final-code three-sample comparisons on 5,000 records/eight sources,
  with zero/one/three requested preparation threads. One-thread before/commit/
  after/draw medians change from 302.998/119.337/233.161/75.359 ms to
  7.510/20.741/6.215/9.087 ms. Three unyielding CPU threads are severe synthetic
  saturation: medians 4,838.176/489.094/3,181.156/856.990 ms, compared with
  7.528/20.851/4.698/9.150 ms using one cooperative CPU slot. This does not
  represent ordinary provider cadence or native Ghostty input/paint latency.
- [x] Report the cost honestly: isolated 20-record preparation is about
  1.141/1.125 ms, while 625 records including three 524,288-character articles
  take 48.873/85.606 ms (thread CPU 48.731/52.555 ms). Full original/prepared
  byte signatures match. Background throughput is intentionally lower, not
  unchanged; in the short three-request run, completions are 2/1/1 by cleanup,
  with only the first requester having completed a full batch during drawing.
  The finite two-source gate test separately proves both queued requests finish.
- [x] All 127 focused cases pass on Python 3.12. All 56 initially focused cases
  and the subsequent 47 updated fairness/import/workload cases pass on 3.14.
- [x] Verify current component/probe hashes and inspect the four-panel cell
  comparison: zero/three requested background threads, before/current policies.
  All six cases have identical complete frame/archive signatures and preserve
  flags/counts/page-query budgets. These are illustrative generated grid cells,
  not native Ghostty paint, theme or media placement evidence.
- [x] Final full suite: 1,455 tests pass, no skips, with ResourceWarnings as
  errors (82.447 seconds). Compilation on Python 3.14/3.12 and whitespace checks
  pass. Queue-store source remains identical to the preceding stable version.
- [x] Finish 60.05 seconds of the final workload through the real preparation
  wrapper: 5,000 records, eight sources, 24 large 524,288-character payloads,
  50 ms action pacing. Complete 1,027 actions, 34 imports, 759 own-body checks
  (56 large) and 245 reader jobs: 161 completed, 84 cancelled, zero unreadable
  outcomes. Pending layouts remain unreadable, full badge counts match and all
  workers close. Cleanup leaves one thread, three descriptors and zero SQLite
  allocation. Sampled RSS ranges from about 95 to 193 MB; this short workload is
  not an all-day leak or peak-RSS guarantee.
- [x] Preserve the unresolved mixed-session finding: owned-controller
  key-to-draw median/p95/max is 2.510/65.811/205.949 ms. The worst wheel turn
  includes 124.133 ms before-count work, 53.108 ms commit and 15.354 ms across
  44 page calls (including cache hits). Timings are inclusive, not additive.
  Do not infer a matched whole-session speedup or a cause for every remaining
  spike from different short runs or from this source-preparation-only probe.
- [ ] Native Ghostty input/media and all-day memory remain unverified. Large
  individual records and source parsing before metadata preparation can still
  exceed a short UI budget. The complete goal remains active.

Generated reports are in temporary `signal-dash-page-reads.w79NWPgM1i`
(`ship-control.json`, `ship-cooperative.json`, `comparison.json`, `parity.png`,
`mixed-minute.json`; other reports are intermediate experiments). All owned
probes/tests have terminated. No private config/cache, provider request, source activation,
service/schedule, paid access, commit, push or native-app control changed.

## Audit approved sources and skip unchanged metadata imports — October 15, 2026

- [x] Verify the four approved sources are already present in the private
  configuration at 15-minute intervals. Keep dashboard-only syncing, Oracle's
  omission and unanswered optional-source choices unchanged. No private cache,
  Gmail content or credentials are read by the live diagnostics.
- [x] Check the approved public endpoints with production HTTP/parsing and
  disposable in-memory caches. API inventories match 22 DeepSeek notes and 58
  Mistral date sections. NVIDIA supplies four quarterly-results notices with
  no publication dates; MiniMax supplies 12 research cards. These finite
  checks establish transport/parser/cache behavior, not complete or continuous
  release/financial coverage.
- [x] Reproduce repeated imports for unchanged MiniMax research: both responses
  parse to the same 12 records, but the second result still requests a full
  import. A generated regression also fails for all 11 non-archive metadata
  index paths. Do not mislabel the diagnostic's repeated SQL trace callbacks
  as distinct item-row writes.
- [x] Extend existing parsed-content fingerprints to validated index selections.
  Compare complete selected records and order after parsing; do not hash raw
  page bytes, skip validation, enlarge an upstream window or infer missing
  publication dates. Matching results skip CPU preparation and row imports.
- [x] Add 14 regressions covering all 11 affected metadata-index paths, own
  changed content (including the 100th entry), flags/order, response formatting,
  cache trust/repair, legacy snapshots, force refresh, parser failures, 304s,
  stale-result rejection, fiscal/catalogue non-dates and skipped worker
  preparation. The first equality regression failed on all 11 paths before
  the runtime change; the repaired focused run passed 139 tests. After three
  additional edge cases, all 14 new tests pass; Python 3.12.14 also passes 124
  selected refresh/archive/fairness cases. ResourceWarnings are errors.
- [x] Repeat only the affected live MiniMax check. Both responses deliver
  134,698 decoded bytes and the same 12 records; the second now writes zero
  story rows. Both requests are full responses, not HTTP 304. The page-byte
  hash changes across checks because page markup is volatile; the validated
  reader selection is unchanged. No claim of network or parsing-CPU savings.
- [x] Compare five quiet generated samples with an actual preparation worker
  and disposable in-memory SQLite. The control disables only the fingerprint
  formerly absent on these metadata indexes. At 12/100 entries, foreground
  commit medians change from 0.183/1.247 ms to 0.010/0.030 ms; worker parse plus
  preparation medians change from 5.29/44.87 ms to 5.00/41.70 ms. Parsing still
  dominates. Each unchanged commit changes only one health row rather than
  13/101 total SQLite rows in these fixtures. These are finite generated counts
  including health, not a general item-write formula or native input latency.
  Complete original bytes, saved/read/hidden flags and relative order match
  across variants; a changed tail imports correctly and owned threads close.
- [x] Run the final Python 3.14.8 suite with ResourceWarnings as errors:
  **1,469 tests pass, no skips, 90.366 seconds**. Python 3.12.14 passes the
  selected 124 cases. Both runtimes compile the changed modules; `git diff
  --check` passes. The private config remains ignored and mode 0600; source
  comparison shows no endpoint/provider/identity overrides. The four approved
  sources are already enabled; Oracle and the three unanswered optional
  shared-source activations are unchanged.
- [ ] Native Ghostty input/media, all-day resources and complete sustained
  release/financial coverage remain unverified. DeepSeek, Mistral and MiniMax's
  newest supplied dates in these checks are September 10, October 6 and
  August 13 respectively. Their quietness is not a transport failure or proof
  that all product changes appear in these publication channels. NVIDIA's
  finite four-quarter results window is not all company financial news.
  Catch-up still depends on what each publisher retains while this dashboard
  is closed. No closed-app collector or delivery is installed or requested.

Finite reports and the isolated diagnostic scripts are in temporary
`signal-dash-coverage.bbPtdIqi`: `api.json`, `indexes.json` (control),
`indexes-final.json` (affected MiniMax path only) and `fixed-work.json`.
The first temporary diagnostic assumed that all indexes already fingerprinted
their output; that assertion failed before inventory validation and was fixed
before the control measurements. The fixed-work probe also explicitly counts
raw rows, including hidden ones, rather than treating a visible-only list as
the full archive. Neither diagnostic-fixture mistake was a provider/app failure.
All owned diagnostics and tests have terminated. Runtime changes are confined
to parsed index snapshot reuse; no layout/theme/controls, source membership or
limits, private config/cache, schema, worker count, schedule, credentials, paid
API, commit, push or native-app control changed in this phase. The goal stays
active.

## Direct MiniMax model catalogue — October 15, 2026

- [x] Classify the preceding turn as progress: redundant metadata imports were
  removed, finite provider checks passed, and the full 1,469-test suite passed.
  Keep that work and the full goal intact; inspect a distinct release-coverage
  gap rather than declaring the reader complete.
- [x] Inspect the publisher's advertised documentation index and compare one
  current response from the existing news and research sources. They supply
  nine/12 records respectively. The separate model catalogue supplies 22 cards,
  including Speech 2.8 absent from those two current responses. This is not a
  private-cache/history or semantic-deduplication audit; different publication
  channels can describe the same release with different dates/links.
- [x] Add a text-only `minimax-models` provider and shared default at 15 minutes.
  Validate complete date/Card boundaries and publisher links before returning
  the catalogue; preserve supplied days, month-only uncertainty and publisher
  order. Hash complete notices before shortening. Reused guide links remain
  independent notices; no model-name filter, inferred timestamp or fake anchor.
- [x] Keep the incumbent terminal layout/theme/controls. Scope the model-update
  header to these records and clarify health copy for month-only notices. The
  Impeccable clarify/polish pass exposed a below-fold precision explanation at
  96 columns; place it beside the date it qualifies without changing layout.
- [x] Verify live production HTTP/parser/disposable-cache behavior: all 22
  independent card/link records match; 19 have supplied days and three have
  only months. Two full responses deliver 6,027 decoded bytes each; unchanged
  parsed content skips item writes. No HTTP 304 in that check. This adds about
  24 KiB/hour of decoded metadata at four ordinary polls, not measured wire
  bytes and excluding startup/manual checks and headers.
- [x] Add 26 generated regressions for own content, precise/imprecise dates,
  same-day/reused-guide identities, complete-text revision hashing, fenced
  examples, markup/controls/links, malformed tails, limits, source defaults,
  cache round trips, queue membership, flags, unchanged worker/commit behavior,
  diagnostic inventory, scoped copy and actual curses/PTY launch/save/failure/
  quit. Initial fixture mistakes were a missing/wrong helper call and assertions
  ignoring existing whitespace normalization/wrapping; fix those expectations,
  not the working parser/layout, before final checks.
- [x] Inspect supplied-day, month-only and source-health frames at 96/180
  columns in a batched review. Confirm one scoped copy correction in one final
  batch, including full 22-notice list context. These are actual draw() cells
  with illustrative colors, not native Ghostty fonts/theme/media or device proof.
- [x] Final Python 3.14.8 suite: **1,495 tests pass, no skips, 83.231 seconds**
  with ResourceWarnings as errors. Python 3.12.14 passes 138 focused cases.
  Both runtimes compile changed modules; `git diff --check` passes.
- [x] Measure 30 quiet warm parses of the captured 6,027-byte/22-notice export:
  median 1.05 ms on Python 3.14.8 and 1.13 ms on 3.12.14. Separate single-parse
  traced peaks are 55,034/54,802 bytes; retained after collection is 60/64 bytes.
  These finite Python observations do not prove RSS, native latency or all-day
  leak freedom. Timings run after test/diagnostic workers have terminated.
- [ ] Private activation awaits the user's new, specific choice, asked once
  after the successful live check. Do not infer approval from the broad goal
  or unanswered prior optional-source questions. Read-only source comparison
  still shows 46 private sources, 37 shared identities and no identity overrides;
  this source, Claude/Cohere platform notes and Model Studio remain optional.
  Oracle remains intentionally disabled. No private config/cache was changed.
- [ ] Complete sustained model/financial coverage, native input/media and
  remaining Reddit curation still need evidence/work. The model catalogue's
  newest supplied day is July 31, 2026; the separate API notes last show October
  2025, so do not add that API page as current coverage. Neither source is a
  guarantee of every launch or an alert while the app is closed. Goal stays active.

Reports/cell renders and isolated helper scripts are in temporary
`signal-dash-minimax-notes.2XCMDPYA` (`comparison.json`, `live.json`,
`parser-3.14.json`, `parser-3.12.json`, `frames.json`, `day-*`, `month-*`,
`health-*`). All owned diagnostics/tests have terminated. Only the optional
public provider/default, its scoped labels, tests/diagnostic and documentation
changed; no dependencies, schema, private settings, worker count, image/video
path, automatic noise policy, paid access, background schedule, account,
commit, push or native-app control changed in this phase.

## Keep large-reader CPU work from starving foreground counts — October 15, 2026

- [x] Treat the preceding catalogue implementation and its verification as
  progress, leaving private source activations unanswered and the full goal
  active. Return to the measured interaction stalls without adding more feeds.
- [x] Extend the finite contention diagnostic to exercise real RSS parse,
  fingerprint and preparation rather than only already-parsed records. Under
  continuous generated feed pressure, three-sample draw medians are about
  15 ms with one source worker and 10 ms with three. This does not justify
  changing RSS parsing yet; keep the runtime parser unchanged.
- [x] Reproduce a different stall with one continuously preparing 1 MiB reader:
  foreground count snapshot median 1,184.5 ms while its calling-thread CPU is
  only 12.2 ms; draw median 96.3 ms. This is deliberate formatter saturation,
  not normal user cadence or native Ghostty latency.
- [x] Add a real-worker regression that fails because the old formatter never
  yields. Give only off-thread extraction/wrapping a shared cooperative CPU
  budget. Check cancellation again after each pause.
  Leave synchronous small layouts, parsing semantics, complete output, worker
  count, interpreter switch interval and database state policy unchanged.
- [x] Do not keep the initial 2 ms burst / 1 ms pause without measuring its
  cost: the generated 60-second mixed run improves its 95th percentile from
  60.3 to 42.9 ms but completes only 26 reader jobs versus 169 before, and its
  worst turn remains about 260 ms. These are time-paced runs, not identical
  action traces. This is not a blanket responsiveness/completion win.
- [x] Compare three less aggressive budgets serially against both the draft
  and unyielding control. Keep a 2 ms burst target / 0.25 ms pause. In this
  three-sample saturation comparison, foreground snapshot/draw medians are
  22.3/15.5 ms versus 624.9/107.7 ms unyielding. All complete archive and cell
  hashes, flag/count invariants, page budgets and worker cleanup agree.
  Shorter foreground traces intentionally do less background work; these are
  not equal-throughput or normal-user-cadence measurements.
- [x] Check complete-work costs separately: for the generated 1 MiB hyphen
  article the two-sample wall median is 257.9 ms versus 168.6 ms unyielding,
  compared with the initial draft's 422.4 ms. Token/paragraph cases are about
  150–155 ms with the chosen policy, versus 121–129 ms in their paired
  controls. All complete-output hashes agree. The pause trades throughput for
  foreground opportunity, is subject to OS scheduling and is not a deadline.
- [x] Confirm final cold-page/archive/frame parity against the pre-change
  unyielding reader and a quiet current control. Final saturation snapshot/draw
  medians are 24.5/15.8 ms; the pressure worker completes one whole article
  before cleanup. The actual final source hashes are recorded separately from
  the budget-selection run's temporarily patched constants. Old benchmark
  whole-file hashes differ only because diagnostic documentation was clarified
  after the first captures; do not describe them as the final benchmark hash.
- [x] Exercise 24 owned-curses input cases using actual 32 KiB/1 MiB formatter
  work, not a held worker: 23 inputs demonstrably arrive during formatting;
  one 32 KiB token finishes before input is sent and is excluded from latency
  summaries, not presented as concurrent evidence. Proven navigation/quit
  samples range up to 26.1 ms. Whole-output hashes agree for all six input
  shapes/sizes, full bodies/read flags survive and all workers close. Review
  one batched rendered comparison plus narrow/wide loading/complete/error
  cells; no material layout difference is introduced. Colors are illustrative,
  glyph fallback is the diagnostic font's and media is a reserved cell area,
  not native Ghostty/media rendering evidence.
- [x] Confirm the chosen policy in a final 60-second mixed controller run:
  1,042 actions, 720 own-body checks, 25 complete large-body checks, 62 completed
  and 203 cancelled reader jobs, zero unreadable jobs. The median/p95/max turn
  is 2.64/55.46/359.12 ms. The first draft completed 26 jobs and the unyielding
  run 169, so improved foreground opportunity still costs completion throughput.
  These paced traces differ in completed work; do not claim a blanket speedup.
  Full counts agree; cleanup leaves SQLite allocation zero, three descriptors
  and one Python thread. The worst retained turn is inclusive draw time
  (358.94 ms), not reader layout (0.011 ms); existing attribution does not
  identify the rest of that draw or separate host scheduling. Source/count
  commits also retain slower tails. A finite run is not proof of no leaks.
- [x] Run the final Python 3.14 suite with ResourceWarning treated as an error:
  1,508 tests pass in 91.78 seconds, including owned loopback cases, with no
  skips. The 64 focused reader/source-fairness/lifecycle checks also pass on
  Python 3.12. Compilation and whitespace checks pass. Thirteen new tests cover
  the reader budget and real pressure diagnostics; latency values stay
  diagnostic, not machine-specific CI gates.
- [ ] Investigate remaining inclusive draw/source-count/commit tails as a
  separate measured phase. Native Ghostty input/graphics/media, sustained
  provider completeness and the remaining Reddit policy still need evidence
  or decisions. The broad goal remains active, not complete or blocked.

Final reports and generated-cell renders are in temporary
`signal-dash-source-parse.v1ciGxka`: `budget-comparison.json`,
`mixed-final.json`, `reader-final.json`, `reader-final-contention.json`,
`final-verification.json`, `reader-parity.png` and `reader-states.png`. The
earlier `before*`, `reader-before/after*`, `mixed-before/after*` and
`reader-cpu.json` retain the rejected draft/control evidence. Owned checks have
terminated. This phase changes only reader-worker CPU fairness, its regression
tests, diagnostic coverage and documentation. No source activation, private
setting, dependency, schema, worker count, interpreter switch interval,
filter/read-state policy, image/video path, theme/layout, background service,
account, commit, push or native-app control changes.

## Attribute the remaining slow frames — October 15, 2026

- [x] Classify the preceding reader-budget phase as progress: runtime fairness
  changed, complete-output/cell parity held and final full/focused suites passed.
  Keep the entire goal active and retain its remaining coverage/native limits.
- [x] Inspect the current tree and retained slow-turn evidence rather than
  treating the approximately 360 ms inclusive draw as a diagnosed renderer bug.
  Its measured reader layout is only 0.011 ms; the rest is not yet attributed.
- [x] Run bounded temporary wall/owner-thread CPU/GC tracing around the actual
  mixed workload's draw sections. Keep test-grid work explicitly separate from
  app logic and native Ghostty paint. Do not change runtime/source policies
  merely to make a benchmark look faster.
- [x] In that generated 60-second trace, the slowest draw is 41.14 ms elapsed
  versus 2.04 ms calling-thread CPU, including test-grid erase at 40.10/1.02 ms.
  A generation-zero GC interval overlaps 37.68 ms elapsed but only 0.19 ms
  calling-thread CPU. This is not evidence of 38 ms of GC computation, and the
  earlier 360 ms draw does not reproduce. Do not change rendering or global GC
  settings on that evidence. That run's worst controller turn is instead
  525 ms during a filter toggle, dominated by count/selection work.
- [x] Compare temporary metadata-signature encoding variants on identical full
  archives/frames. `repr` reduces quiet before/after snapshot medians from
  3.70/3.01 to 2.93/2.34 ms, but the complete pressure trace is 0.497 versus
  0.480 seconds. This does not justify a runtime change. Keep the existing
  streaming signatures, schema, records and flag/count policies unchanged.
- [x] Add calling-thread CPU measurement to the opt-in reusable `--attribute`
  diagnostic, alongside the existing wall timings. Keep the same bounded
  windows, one session worst and 32 slow turns, scalar-only event payloads,
  nested-inclusive semantics and stopped-timer boundary. Four regressions first
  fail on missing CPU fields, then pass; real-controller integration checks
  matching operation names/sample counts and serialized report fields.
- [x] Exercise that shipped diagnostic for 60 seconds with 5,000 generated
  records and sparse 512 Ki-character bodies: 1,044 actions, 727 own-body checks,
  24 complete large-body checks, 64 completed/200 cancelled reader jobs and zero
  unreadable jobs. Counts agree and all workers close. The worst 283.65 ms turn
  has count/selection timings of 129.10/115.16 ms elapsed but only 22.64/15.92 ms
  calling-thread CPU; draw is 1.62 ms. Waiting/scheduling/GIL contention needs
  further attribution, not an unsupported claim that SQLite or drawing uses
  that much CPU. Cleanup reports zero SQLite allocation and one Python thread;
  four descriptors include the deliberately still-open diagnostic log file.
- [x] Complete final checks without calling the suite green: the 1,512-test
  Python 3.14 run has one failure in the unrelated owned-loopback raw-wheel
  image-cleanup case. It passes once when rerun alone; only that failed case
  is rerun. Its retained diagnostics show a SIGKILL process-group PermissionError
  from close, followed immediately by a non-reaping exit status of zero and
  no group. An exit-observation race is plausible, not yet fully established;
  do not suppress a live-owner denial or retry a denied signal to hide it.
  The 73 targeted checks pass before final integration assertions, and all 24
  final probe tests (including actual-controller cases) pass on Python 3.12.
  Whitespace/compilation checks pass. Runtime hashes match the preceding pass;
  no visual edit or fresh native/media verification is claimed.
- [x] Prioritize the observed helper-cleanup failure before more CPU tuning.
  Review `PreviewProcesses._stop`/close/worker ownership and non-reaping child
  status, then add deterministic terminal-transition regressions before the
  runtime fix in the next section. Retain one denied signal, owned-PID
  protection, other-helper cleanup, a bounded confirmation opportunity and
  visibility of genuine live-owner denials. The isolated passing retry above
  remains historical evidence, not the fix or a full-suite success.
- [ ] Test the remaining contention hypothesis with actual large source rows:
  source preparation currently yields between complete records, so an
  individual HTML-heavy row may exceed that target before it can yield. Source
  loading also enriches media before preparation. Identify the real stage and
  measure complete-work/foreground costs before changing it; do not silently
  drop content, assume a hard deadline or add worker/process/dependency scope.

Temporary generated reports/scripts are in `signal-dash-draw-parts.DeR5MQJW`:
`draw-detail.json`, `signature-comparison.json`, `cpu-soak.json` and the owned
sample log. This phase changes diagnostic timing, its tests and documentation,
not app behavior, source activations, private settings, UI/layout/theme,
database schema/content/flags, worker count, native controls or services. The
broader goal remains active; this is evidence for the next fix, not a claim
that the dashboard's performance/coverage requirements are complete.

## Confirm an exiting image helper before failing close — October 15, 2026

- [x] Classify the preceding phase as progress: CPU-aware attribution and its
  tests changed authoritative state, rejected a non-helpful optimization and
  surfaced an intermittent owned-helper cleanup failure. Keep the full goal
  active; do not treat the isolated passing retry as a fix or full-suite pass.
- [x] Revalidate `_stop`, close/worker locking, non-reaping status and existing
  denial/other-owner tests. The current code accepts a known terminal owner but
  immediately raises if the first post-denial status is still pending.
- [x] Add deterministic regressions for pending-to-terminal observation, real
  live denial, fixed iteration bounds even with a frozen clock, remaining-time
  clamping, no reaping, no delay on known-terminal/success/missing-group paths,
  lost ownership, and cleanup of other helpers. Three cases fail under the
  old behavior before implementation. A real unreaped child verifies ownership
  with an injected denial/delayed observation, not a forced real OS denial or
  machine-specific 25 ms performance assertion.
- [x] Add confirmation only to that exceptional denial path: first check
  without waiting, then target at most 25 ms with at most 25 short positive
  pauses, clamping the final one to the remaining monotonic-clock budget.
  Scheduling can exceed this target; this is not a hard timing guarantee.
  Keep one signal attempt, the PID reserved and ownership failures visible.
  Set the stopped flag only on successful/missing-group signal or verified
  owner exit. A still-live owner's original PermissionError still propagates;
  close continues to attempt its other owned helpers before reporting failure.
- [x] Finish checks with ResourceWarning treated as an error: all 1,521 Python
  3.14 tests pass in 83.38 seconds, including owned loopback cases, with no
  skips. All 60 focused image/cleanup/child-status checks pass on both Python
  3.14 and 3.12. The separate 15 owned HTTP-image/UI lifecycle cases pass,
  including the previously failing raw-wheel test. Nine new regressions cover
  the confirmation boundary; compilation and whitespace checks pass.
- [x] Record limits: the transition is deterministically reproduced with
  controlled denial/status observations, including real non-reaping child
  ownership. Passing finite owned-helper/loopback/PTY tests is not proof that
  every OS permission error is benign, native Ghostty paint/media works or
  long sessions cannot leak. Genuine live-owner denial remains an error, and
  scheduler stalls can exceed the grace target. All owned checks have ended.
- [ ] Return to remaining source-row CPU contention, native media/usability,
  curation and sustained coverage work. The broad goal remains active.

This phase changes only the image-helper exit-confirmation error path, its
regressions and documentation. No source/config/credential, worker count,
dependency, schema/content/flag policy, layout/theme, video output, services,
account, native-app control, commit or push changes.

## Avoid prose work while discovering source media — October 15, 2026

- [x] Classify the preceding helper-exit phase as progress: a runtime guard and
  nine regressions changed authoritative state and all 1,521 full tests passed.
  Keep the entire goal active, including the remaining curation, coverage,
  interaction and native-media requirements.
- [x] Inspect actual source loading/preparation. `enrich_media` and canonical
  link discovery were requesting complete extracted prose/tables just to use
  their image/link fields. Benchmark the complete load-and-prepare path on
  generated ordinary, text-heavy and markup-heavy feeds before changing it.
- [x] Add a media-only parser using the same image/link rules as the complete
  text parser. Keep full text extraction as the default and preserve its table,
  entity, hidden-content and closing-tag behavior. No source-specific rules,
  clipping, article scraping, image requests or worker changes are introduced.
- [x] Keep one existing 128-entry/4 MiB HTML cache. Add a lock-protected lookup
  which does not compute on misses and distinguishes cached None. Hits refresh
  the LRU and hit counter without changing charged bytes. Media helpers reuse
  an already-cached complete parse; otherwise both use the same media variant.
  A later full-text request can have its own entry inside that shared budget.
- [x] Three regressions fail under the old code before implementation. Thirteen
  tests now cover no prose/row construction during media discovery, golden
  media/URL order and entities, malformed/partial markup, cache lookup/eviction,
  unchanged budgets and complete source bodies, reuse of an existing text
  parse, and uncached cooperative cancellation without partial publication.
- [x] Measure the installed path separately from the prototype. The reusable
  probe's control requests complete text for metadata through the current full
  parser; the new path requests media. In three-sample generated 25-item feed
  runs, owner-thread CPU medians are 22.58 to 18.89 ms (ordinary), 19.17 to
  10.84 ms (three large prose bodies), and 494.37 to 400.27 ms (three large
  markup/table bodies). This is about 16–43% less CPU for this fixed work.
  HTML cache retained-size estimates are 192,110 to 125,980 bytes, 3,346,487 to
  1,686,556 bytes, and 2,131,314 to 1,686,556 bytes. These estimates are not
  process RSS, temporary allocation peaks or long-session leak measurements.
- [x] Complete prepared-row hashes agree both between current policies and
  independently with the pre-change prototype's original parser. All 12
  narrow/wide loading/complete/error reader cell hashes agree, along with
  pressure archive/frame hashes, counts, flags and worker cleanup. Review one
  batched generated-cell render; no layout defect is introduced. Colors are
  illustrative and image areas reserved, not native Ghostty/media evidence.
- [x] Do not hide the remaining contention: the continuous markup-heavy source
  trace completes two background passes per policy, but foreground draw medians
  vary from 9.37 ms in the control to 40.04 ms in the new path and commits remain
  about 121 ms. Other operations vary in the opposite direction. Fixed-work
  CPU/cache improvement is proven here; a universal UI latency improvement is
  not. Large markup parsing can still compete with foreground work.
- [x] Finish checks with ResourceWarning treated as an error: all 1,534 Python
  3.14 tests pass in 82.82 seconds, including owned loopback cases with no
  skips. The 142 targeted parser/cache/source/reader checks pass on Python 3.14
  and 79 focused checks pass on Python 3.12. Compilation/whitespace checks and
  current-source report-hash validation pass. All owned checks have terminated.
- [ ] Address the remaining source-row contention with an explicit worker-only
  parsing budget or another measured approach. Media-only extraction still
  parses large markup in one call; the existing preparation budget yields
  between complete rows, not during source loading. Preserve cache keys/budgets,
  synchronous-call semantics and complete content when testing alternatives.
  Native media/usability, curation and sustained coverage remain unproven or
  unfinished. Keep the whole goal active, not narrowed to this CPU/cache win.

Temporary prototype/current reports and rendered cells are in
`signal-dash-media-only.wSmR7PLQ`: `comparison.json`, `final-media.json`,
`verification.json` and `reader-review.png`. The reusable command is
`python3 benchmarks/media_extraction.py --repetitions 3 --pressure --capture`.
Only parser/cache behavior, its tests/diagnostic and documentation change in
this phase. No source activation, private settings, schema/content/flag policy,
worker count, dependencies, image/video transport, theme/layout, background
services, account, native control, commit or push changes.

## Cancel large source-media parsing on close — October 15, 2026

- [x] Classify the preceding media-only extraction phase as progress, not
  completion of the broad goal. Complete fixed-work CPU/cache improvements
  did not establish an overall foreground-latency improvement.
- [x] Test temporary worker-only parse budgets before adding another runtime
  policy. Two 2 ms burst/0.25 ms pause variants, one serialized, did not
  consistently improve foreground work. Under three busy sources, snapshot,
  commit and draw medians worsened in those samples. Reject both variants:
  no new sleeps, serialization gate, source-work module or ContextVar ships.
- [x] Address a separate concrete lifecycle gap: source-worker close previously
  left a large cold media parse running until the full parser call returned.
  Expose the existing transport owner's cancellation check and bind it only
  inside media-only cache computation for inputs of at least 32 KiB. Cached
  results retain neither that owner nor a context-specific key.
- [x] Check every 64 HTML events, including comments/declarations/processing
  instructions, and before/after the media parse. Feed its complete input once:
  fixed 16 KiB chunks repeatedly buffer and rescan a large unfinished tag.
  Preserve the full-text reader's existing chunk/check behavior and output.
  No partial parse reaches cache admission or a source result.
- [x] Three regressions fail under the old behavior. Nine final tests cover
  already-closed ownership, mid-parse cancellation, no synchronous clocks or
  pauses, one-feed large tags, non-tag event streams, cache-key reuse and
  owner collection, real worker closure with archived read/save/hide flags
  intact, no HTTP spawn from a check, and finite diagnostic input validation.
  The deterministic unit gate is not used as input-latency evidence.
- [x] Run the final generated owned-curses diagnostic with two samples each
  at 512 KiB and 1 MiB, comparing current cancellation against the same parser
  with media checks disabled. Mark actual work after the tenth parsed start
  tag; all eight inputs fall within that parse's observed busy interval.
  Median quit-to-UI-return times are 29.02 to 11.59 ms at 512 KiB and 62.07
  to 13.17 ms at 1 MiB. Median quit-to-worker-settlement times are 79.89 to
  11.65 ms and 321.73 to 13.21 ms. All workers close, all previous complete
  archive bodies remain, and unfinished imports publish no archive rows.
  Current cases raise cancellation and retain zero HTML entries after close.
- [x] Separate cancellation savings from complete-work throughput. A three-run
  generated 25-item ingestion comparison completes identical prepared-row
  hashes for ordinary, large prose, large markup and 256 KiB single-tag
  inputs. Control/current calling-thread CPU medians are 22.94/19.63,
  13.96/11.34, 424.42/423.17 and 35.85/35.73 ms. These finite samples show
  no added complete-work slowdown, not a speed guarantee; the control disables
  only cancellation on the current parser. Reduced CPU in the quit probe
  means less unfinished work, not faster completion of equal work.
- [x] Finish checks with ResourceWarning treated as an error: all 1,543 Python
  3.14 tests pass in 86.97 seconds, including owned-loopback cases with no
  skips. All 95 focused parser/cache/source/transport checks pass on the app's
  bundled Python 3.12.14. Compilation and whitespace checks pass. All owned
  diagnostics and test commands have terminated; no collector is left running.
- [x] Keep limits explicit: a single parser/regex call, XML parsing, JSON
  serialization and complete-source preparation can still compete with the
  foreground. Event cancellation is not a hard wall-clock deadline or a
  solution to all source-row contention. Owned curses does not establish
  native Ghostty paint/media, public-network performance or all-day leak
  freedom. No native control is retried.
- [ ] Continue the broader performance/usability, low-noise curation and
  sustained model/financial coverage work. Keep the whole goal active.

Temporary rejected-budget, quit and complete-work reports are in
`signal-dash-source-budget.oQBV3fhi`: `comparison.json`, `source-cpu-final.json`
and `completion-cost.json`. Runtime/probe hashes match the final quit report;
complete-work runtime hashes also match. The reusable finite quit command is
`python3 -m benchmarks.source_parse_cpu --samples 2`.
Only source-media cancellation, its tests/diagnostic and documentation change
in this phase. No private source activation, credentials, schema/content/flag
policy, cache budget, worker count, dependencies, image/video transport,
theme/layout, background service, account, commit or push changes.

## Preserve structured Atom post bodies — October 15, 2026

- [x] Classify the preceding source-cancellation turn as progress: the runtime
  now stops owned large media parsing on close and its lifecycle checks pass.
  Keep the full goal intact. Reinspect existing catch-up audits: publisher
  windows still limit while-open collection, and unanswered feed-expansion
  choices are not consent. No private source/settings change is made.
- [x] Find a concrete silent content-loss path during that inspection: the
  parser reads only an Atom content/summary element's `.text`, so a valid
  `type="xhtml"` div with paragraphs becomes an empty body. Reproduce this
  locally and verify the structured-content rule against RFC 4287 sections
  3.1.1.3 and 4.1.3.3. The initial 12-test regression run fails before the
  implementation on missing content, validation and parser-binding recovery.
- [x] Read the one required XHTML div from the owned parsed tree. Preserve
  text/tails/entities, paragraphs, tables, link/image references and entry
  boundaries without treating the outer wrapper as article content. Normalize
  only XHTML tags, keep foreign tags from becoming HTML images/links, and avoid
  process-global namespace registration. Other body formats retain their
  existing bytes/path; external content articles are not fetched.
- [x] Reject malformed structured bodies or serializer nesting failures as
  whole-source errors. A short summary must not mask an invalid full body.
  Existing good archive content, flags and HTTP content state survive failure.
  Bump only the RSS parser identity from 2 to 3 so an old empty body cannot
  survive indefinitely behind an old validator or unchanged-content shortcut.
  A valid refresh recovers body content with read/save/hide flags preserved,
  then identical later responses reuse the normal validated snapshot.
- [x] Add 17 regressions covering both namespace styles, wrapper text/tails,
  Unicode/entities, tables, media and literal-markup/script isolation, summary
  fallback/content priority, 120 distinct bodies, no external article request,
  old plain/HTML bytes, invalid wrapper forms, foreign tags/attributes, deep
  rejection, no global registration, wrapper framing and one writer call for
  ordinary multi-paragraph XHTML. Include real in-memory cache/controller
  recovery and failure isolation, not only a parser-unit comparison.
- [x] Measure fixed complete work separately from the former empty-body bug.
  Three-run generated 25-item feed comparisons preserve identical complete
  prepared-row hashes between XHTML and equivalent escaped HTML. Current
  HTML/XHTML calling-thread CPU medians are 20.18/23.94 ms for ordinary posts,
  10.96/11.48 ms for three large prose bodies, and 439.41/588.04 ms for three
  large table bodies. Correct structured parsing adds cost; this is not a
  general speed win, native input latency or a hard execution bound.
  One serialization for ordinary namespace-free HTML avoids a writer per
  paragraph; namespace-bearing foreign content retains the separate-child
  serializer. Before/after complete rows and all 12 reader frames match.
- [x] Use the existing owned-cell reader capture at 96/180 columns, 20/40 rows,
  loading/complete/error states. XHTML and its equivalent HTML produce all
  the same cells. Inspect one rendered batch: expected article context/table
  rows and bottom actions remain visible. Image areas are reserved, colors
  illustrative, repeated metric rows intentional generated content. This is
  not a native Ghostty screenshot or evidence of rendered images/video.
- [x] Make one finite unauthenticated production-transport request to the
  existing shared Simon workflow feed. It supplies 179,647 decoded bytes and
  30 HTML-format Atom entries; all 30 parse to nonempty reader bodies. No live
  affected XHTML entry is observed there. This verifies common-path
  compatibility, not the new format against a live affected publisher, feed
  completeness or sustained availability. No articles/media/private cache,
  credentials, account or paid API are accessed.
- [x] Finish checks with ResourceWarning treated as an error: all 1,560 Python
  3.14 tests pass in 87.69 seconds, including owned-loopback cases with no
  skips. All 122 focused Atom/feed/media/parser/cache checks pass on bundled
  Python 3.12.14. Both runtimes compile the changed modules; whitespace and
  final runtime-hash checks pass. All owned probes/test commands have ended.
- [x] Follow up on structured Atom titles separately: the same `.text` shortcut
  can lose them, but changing a title changes this app's current item identity.
  The identity-safe headline pass below resolves this with a compatibility key,
  avoiding a database migration and preserving flags/selection.
- [ ] Atom base-URL handling and while-closed publisher gaps remain outside
  this body-only repair.
- [ ] Continue remaining input/media performance, low-noise curation and
  sustained model/financial coverage work. Keep the broad goal active.

Temporary fixed-work reports and owned-cell renders are in
`signal-dash-atom.djOG3pIdp5`: `verified.json`, `verified-final.json` and
`reader-cells.png`. Report runtime hashes match the final source. The first
temporary capture used a small body with a helper that expects an asynchronous
worker, so that diagnostic ended with an AttributeError after its cost work;
the corrected diagnostic uses a large body and finishes. It was a fixture
assumption, not an observed dashboard crash, and the failed run is not counted
as passing verification.
Only the RSS/Atom body parser, its tests and documentation change in this
phase. No title/identity/schema change, new cache/budget/worker/dependency,
source activation, private setting, UI control/theme/layout, image/video
transport, scheduled/background service, commit or push is introduced.

## Recover Atom headlines without resetting flags — October 15, 2026

- [x] Classify the preceding body-format turn as progress, not completion of
  the broad goal. Reinspect the related headline bug: rich HTML titles are
  shown as raw markup, XHTML titles often become Untitled, and the current
  item ID hashes the title even when a URL exists. Directly replacing that
  field would introduce new IDs and detach previous flags/selection.
- [x] Use a smaller compatible approach than a database migration. Decode rich
  Atom titles into the one normal `title` field; preserve the old parsed title
  only in `_feed_title_key` when the visible value actually changes. Feed item
  hashing honors that string key; other kinds and explicit announcement/note
  IDs keep their old rules. Plain RSS/Atom rows keep their old fields/bytes.
  New and existing affected rows use the same pre-upgrade IDs, not aliases
  stored in another table or a second display-title model.
- [x] Reuse the tested XHTML wrapper/serialization path. Extract visible title
  text with block spacing, entity/Unicode handling and no invented inline word
  boundaries. Script/style contents and attributes never become headline text
  or image requests. Malformed XHTML titles reject the complete source rather
  than certifying a partial title. Bump the RSS parser binding from 3 to 4 so
  old snapshots get a full response before being reused.
- [x] Add 18 tests covering HTML/XHTML/plain titles, namespace equivalence,
  literal markup, empty/image-only constructs, hidden text isolation, whitespace,
  invalid structure, RSS priority, 120 distinct title/body pairs, search and
  real paged filters, feed-only identity keys, and parser object collection.
  Test an actual cache upgrade with identical item IDs, read/save/hide flags,
  original bodies and row count, restored selection without body loading, and
  reuse of the next complete unchanged response. Invalid refreshes preserve
  last-good story rows, flags and HTTP content bindings.
- [x] Exercise a real owned-curses manual refresh while the second post is
  selected. Automatic startup admission is deferred only in the fixture so
  both old/new headers can be observed. Normal input/manual scheduling,
  preparation, SQLite commit and selection restoration run; the corrected
  headline and own body remain visible, selection/focus stay put, saved/read
  state and an unrelated hidden row survive, exactly three rows remain, and
  all owned workers close. This is not native Ghostty or latency proof.
- [x] Measure three samples of fixed complete 120-item work with ordinary
  bodies and three 512 KiB prose bodies. The diagnostic control disables only
  title normalization on the current parser. Every input body and every
  pre-upgrade identity agrees across policies. Ordinary HTML/XHTML owner CPU
  medians are 9.89/10.68 and 9.77/11.99 ms (legacy/current); large-body CPU
  samples vary rather than establishing a speed win. Plain row JSON remains
  520,600 bytes. Each rich-title ordinary fixture grows by 5,650 serialized
  bytes over 120 rows, about 47 bytes/item here. This is row JSON, not SQLite
  disk usage, retained RSS or a general memory bound. No new cache/worker exists.
- [x] Compare all 12 narrow/wide, short/tall, loading/complete/error reader
  states against the same expected human headline without the internal key.
  Cells match; inspect one rendered batch showing readable headers and expected
  own-body context. The key never appears in the reader. Colors are illustrative
  and captures are generated cells, not native terminal/media screenshots.
- [x] Finish checks with ResourceWarning treated as an error: all 1,578 Python
  3.14 tests pass in 84.42 seconds, including owned-loopback cases with no
  skips. All 140 focused headline/body/feed/parser/cache cases pass on bundled
  Python 3.12.14, including the owned-terminal refresh. Both runtimes compile
  the changed modules; whitespace and final runtime-hash checks pass. All
  owned diagnostics/test commands have terminated.
- [ ] Keep existing identity limitations explicit: this is not an Atom GUID
  migration. Distinct linkless rich-title posts can share an old identity, and
  publisher edits that change the old title key can still create another item.
  These pre-existing cases need a separate archive/flag-safe policy. Complete
  sustained release/financial coverage, while-closed publisher gaps, native
  input/media and other resource/curation work remain; keep the full goal active.

Temporary fixed-work data and generated reader renders are in
`signal-dash-atom-titles.BzsYozmivA`: `verified-final.json` and `reader-cells.png`.
Runtime hashes match the report. Initial test fixtures omitted the existing
empty video field and used the wrong normalized filter field/value shape;
the owned bootstrap also needed escaped newlines and deferred automatic startup
admission. Those setup failures were corrected and rerun as affected cases;
they are not reported as product regressions or native-app crashes.
This phase changes only Atom headline parsing, the feed identity compatibility
hook, its tests and documentation. No schema/ID migration, private source or
settings changes, account, additional fetch, cache budget, worker/dependency,
UI controls/theme/layout, media transport, closed-app collection, commit or push.

## Approved cross-feed Finance updates — October 15, 2026

User approved adding labeled funding, earnings and acquisition headline matches
from AI-lab feeds to Finance updates. Keep original topic collections and
read/save/hide semantics intact. Fixed English-headline rules can miss news or
match a discussion/denial; they do not establish an event's truth or importance.
Impeccable's Operate/hardening guidance keeps this an existing-queue refinement
with explicit provenance and limits, not a new navigation or visual system.

- [x] Use the existing casefolded SQLite headline projection and native GLOB
  rules. Keep equivalent fixed Python patterns for the in-memory fallback.
  No body scans, SQL Python callbacks, stored classification, schema migration,
  extra cache/worker, network request or paid API.
- [x] Retain every unread Business & finance item; admit only matching AI labs
  & APIs items across feeds. Existing source filters, saved exceptions,
  duplicate eligibility and original item identities still apply. Show the
  match reason only in this queue, not the source feed or other collections.
- [x] Share one compact metadata count pass and existing targeted flag/source
  deltas. Finance appears with either group configured; manual r refreshes
  both groups through existing scheduling limits. Normal polling is unchanged.
- [x] Complete regression coverage for classifier parity/false positives,
  metadata-only counts, labels, independent duplicate scopes, filters/flags,
  same-ID headline changes, search, empty states and owned-curses navigation.
  Fifteen new tests include native/Python parity over generated cases and
  malformed NUL-containing custom titles. The owned-curses case verifies
  distinct funding/earnings labels and their own bodies, auto-read, untouched
  excluded technical posts and closure of all fixture workers.
- [x] Measure finite generated 5,000/15,000-row counts, warm badges, targeted
  flag updates, paging/body isolation and bounded cache reuse. Report actual
  costs; do not infer native input performance or all-day leak freedom.
  Final Python 3.14.8 fixed-work owner CPU medians, rules-disabled/current:
  cold full counts 19.85/23.10 ms at 5,000 rows and 56.19/67.79 ms at 15,000.
  This control disables rules in the current build; it is not an old binary.
  First-page CPU medians are 13.52/33.39 ms; targeted read deltas 0.45/0.55 ms.
  Warm badge checks issue zero SQL. Matching, counts and metadata navigation
  load no original bodies; a separate complete-body audit matches each sampled
  row's own ID and full supplied prose. Full membership agrees with the list
  oracle (884/2,649 rows); strict topics/other views agree with the control.
  Two complete traversals retain eight pages, about 1.01/1.06 MB estimated,
  inside the existing 4 MiB metadata budget. These estimates are not RSS.
  A simultaneous full test run affected 5,000-row wall times; do not call this
  a native input-latency measurement or a general speedup. No extra cache exists.
- [x] Inspect one batch of narrow/wide reader cells including matched,
  deduplicated and empty states; make at most one material confirmation pass.
  These are emulated cells, not native Ghostty/image rendering evidence.
  All twelve 96/180-column, 20/40-row states preserve the current controls and
  geometry. The match reason comes first on the existing metadata line so long
  combined source names cannot hide it; media/body row offsets are unchanged.
- [x] Run focused and complete checks: 1,593 tests pass on Python 3.14.8 with
  ResourceWarning as an error in the parent runner, no skips, including owned
  loopback cases outside the restricted sandbox. All 140 focused cases also
  pass on bundled Python 3.12.14, and both runtimes compile changed modules.
  Tracked/untracked whitespace and final runtime-hash checks are recorded with
  the diagnostic outputs. All owned commands have ended.
- [x] Separate follow-up, resolved for these cases by the next image-lifetime
  phase: propagating ResourceWarning-as-error into subprocess
  interpreters exposes image-staging TemporaryDirectory finalization on exit.
  Three cases reproduce in the 54-case image/video subset: thumbnail quit,
  cached local-path update, and direct v playback. Their reports point to
  materialize_image/materialize_video_thumbnail staging, not Finance matching.
  The first restricted full run also skipped 16 loopback cases; the standard
  outside-sandbox run above covers them. Do not hide the stronger warning-mode
  failures or claim staging ownership, native media or long-session leaks are
  fixed. Investigate lifecycle separately; this phase does not change media.

Evidence: temporary `signal-dash-finance.ILq5c0yv` contains
`verified-final.json`, `reader-cells.png`, `standard-suite.json`,
`child-warning-check.json` and final runtime hashes. `benchmarks/finance_updates.py`
reproduces the finite offline cost/membership/body/reader-cell checks. Initial
fixtures needed correct retained-history setup and reader-only wrapped-text
assertions; native GLOB's NUL behavior and clipping of the reason after long
source names were fixed and rerun as affected cases before the full checks.

No private sources/configuration, closed-app syncing, service installation,
commit or push is authorized in this phase. Keep the broader goal active.

## Image worker lifetime at interpreter exit — October 15, 2026

The preceding Finance pass is verified progress. Its stronger subprocess
warning checks exposed image staging being finalized before daemon workers had
finished unwinding. This phase targets that concrete lifecycle issue; source
curation, complete release/financial coverage, sustained resource work and
native Ghostty validation still keep the full goal active.

- [x] Inspect current BackgroundWorker, UI ExitStack ordering, PreviewProcesses
  cancellation/ownership, staging contexts and Python 3.14 shutdown code.
  Worker close signals cancellation without joining; image helpers are stopped,
  but interpreter weakref finalizers can overtake a still-unwinding daemon.
- [x] Compare three previously failing owned-PTY cases, inherited
  ResourceWarning-as-error, before any production change. Current daemon
  ownership reproduces two warning failures this time; image-only non-daemon
  ownership passes all three. This is a finite subprocess experiment, not
  native Ghostty rendering or an all-day resource guarantee.
- [x] Add deterministic staging-at-exit regressions that hold context cleanup
  past main's return and verify removal before atexit without test-side joins.
  Both quit and caught-error cases fail on the original runtime with resource
  warnings, then pass with the lifetime change. Three additional tests cover
  default daemon behavior, nonblocking close/discarded queued work/deferred
  cleanup and partial non-daemon startup with exactly-once owner cleanup.
- [x] Preserve nonblocking close/default worker behavior; opt the two image
  threads into a complete interpreter lifetime. Keep cancellations,
  byte/time limits, helper ownership, worker counts and selection unchanged.
  BackgroundWorker gains an explicit keyword-only daemon option, default true;
  only the UI's image worker passes false. No sleep, input-loop join, global
  thread-lifetime change or new worker/cache/dependency is introduced.
- [x] Verify partial startup, quit, caught UI errors, actual local playback,
  stalled HTTP/helper cancellation, navigation and exit latency with fixtures.
  All 83 focused image/video/lifecycle cases pass on Python 3.14.8 and 3.12.14
  with ResourceWarning-as-error inherited by subprocesses. Twelve independent
  owned exit probes (no post-main worker joins) show normal q/error-to-process
  exit medians of 13.88/15.38 ms. A deliberate 75 ms worker-cleanup hold gives
  91.15/90.85 ms medians, with staged contexts unwound, the directory root
  removed, helpers stopped and image threads finished before atexit. Times
  include harness scheduling/polling, not native pixels or an OS deadline.
  Nine owned-loopback stalled-body probes keep pending/active budgets at most
  3/2, report no image errors/warnings and disconnect old clients without
  releasing their stalled bodies. Arrow/wheel-to-selected-image-command
  medians are 226.21/208.41 ms; quit-to-settlement is 3.32 ms in that existing
  metrics probe, which explicitly joins workers after UI return. The separate
  exit probes above are the evidence without those test-side joins.
- [x] Repeat 100 complete image-owner/staging cycles without worker joins:
  all 400 weak-referenced worker/directory/transport/process owners are
  collected, no staging directory remains, and active threads return from
  one to one. This does not measure native handles, process RSS or all-day
  leak freedom. The helper signal/timeout/byte policies remain unchanged.
- [x] Run full strict-child-warning checks: all 1,598 tests pass in 85.18 s on
  Python 3.14.8, no failures/errors/skips, including owned loopback tests outside
  the restricted sandbox. The initial full run exposed four worker test doubles
  with old constructor signatures; add the keyword-only daemon option to those
  no-thread fakes. All 28 affected controller cases pass on 3.14.8 and 3.12.14,
  preserving navigation, read-on-leave, refresh and count assertions. A
  secondary nonempty-cache assertion after those aborted cases also passes
  in isolation, after the controller rerun and in the final complete suite;
  no source-parser behavior was changed to mask it.
- [x] Compile both runtimes, check tracked/untracked whitespace and bind the
  successful suite to unchanged phase source hashes. Final checks/owned
  commands have ended. No commit, push, source activation, service installation
  or native-policy retry is part of this pass.

Evidence is in temporary `signal-dash-image-exit.Ivi2CzUR`:
`lifetime-probe.json`, `staging-before.json`, `focused.json`,
`focused-python312.json`, `exit-timings.json`, `http-checks.json`,
`ownership-cycles.json`, `controller-rerun.json`, `controllers-python312.json`
and `full-strict-final.json`. Keep the failed initial full report for traceable
fixture-integration evidence. `benchmarks/image_shutdown.py` reproduces the
finite exit probes; `test_image_shutdown.py` enforces the deterministic
regressions. No rendering, keyboard/mouse controls, config/source selection,
collector schedule, media download policy, cache budget or worker count changes.
The broader goal remains active: native input/media, sustained resource use,
curation and complete release/financial coverage are not established here.

## Recover intermittent Hacker News feed failures — October 15, 2026

The preceding image-lifetime pass is verified progress. A read-only inspection
of default-cache public-source health now finds seven Hacker News timeouts and
about nine hours since its last successful fetch. The private configuration
comparison remains 46 sources/37 shared IDs, no endpoint overrides; Oracle and
the four unanswered optional activations remain unchanged. No Gmail/item-body,
credential or private-endpoint data is used by the audit.

- [x] Inspect HNRSS's actual public implementation: front_page tag, inclusive
  points/comments thresholds, descending creation order, a seven-day guard and
  at most 100 items. Do not substitute unfiltered top/newest stories.
- [x] Read the two public metadata endpoints once through owned 20-second
  transports. Both are healthy in this finite live check: HNRSS 8,222 decoded
  bytes/0.49 s, Algolia 14,340 bytes/0.40 s, ten identical ordered title/URL pairs.
  The prior failures appear intermittent, not proof of a continuing outage.
- [x] Reproduce missing timeout recovery with a generated failing regression.
  Keep HNRSS primary, recover only recognized canonical frontpage options on
  typed timeouts or HTTP 500/502/503/504, and cap the whole refresh at two
  requests, including existing 304 retry work. Never recover auth/rate-limit,
  TLS, parse, cancellation or unknown custom-scope failures.
- [x] Use the existing owned transport and source/queue pipeline; validate the
  complete requested API window and share normal feed enrichment. Preserve
  source IDs, thresholds, original article links, publication dates, ordinary
  RSS identity/read/save/hide semantics and all other providers' request keys.
  Clear validators across origins; no account, paid API, article/media fetch,
  new worker/cache, schema or private-config change. Reserve both known hosts
  under the existing two-job-per-host admission budget.
- [x] Cover malformed scope/date/JSON/window handling, threshold boundaries,
  cache/flags/selection, validators, request/cancellation limits, managed timeout
  typing, host budgets and actual controller navigation during a held request.
- [x] Verify the live API selection against saved primary RSS and a disposable
  cache, record request/byte/time cost, and exercise a real owned-helper timeout.
  Distinguish injected failure triggers from live outage proof.
- [x] Run focused/cross-runtime and full strict-warning tests, compile,
  inspect source/whitespace/hashes and finish owned jobs. Keep native policy,
  private sources, closed-app syncing, Reddit-curation choices and the full
  unfinished goal unchanged; no commit or push.

Focused evidence: 119 HTTP/recovery/scheduling/cache/fallback checks pass on
Python 3.12.14 with inherited `PYTHONWARNINGS=error::ResourceWarning`, including
owned loopback servers and a real curses/PTY controller. The controller holds
an owned primary helper until its 0.5-second test deadline, accepts item
navigation during that hold, then shows that selected item's own recovered
body. Selection identity, read/save/hide flags and final worker closure are
asserted. Its first fixture failed to drain the PTY while awaiting the helper,
blocking its own terminal output; draining the owned PTY fixes the fixture.
The cancellation fixture also now exercises the real closed-owner guard rather
than mocking it away. Neither test repair changes production behavior.

The saved live RSS/API pair produces the same ten ordered titles, URLs, item
IDs and publication instants through the production parsers. An injected
primary timeout runs production recovery/preparation/commit against a disposable
cache: two requests, ten rows, unchanged schema and flags, including switching
back to primary RSS. This is saved live provider data plus an injected failure,
not an observed live outage. Parsing the 14,340-byte API response has a 1.00 ms
median/1.22 ms p95 over 100 finite samples; 1,000 parses leave about 4.5 KiB of
traced Python allocations with an 86.8 KiB peak. These are not process RSS,
native handles or a sustained-session leak claim. Healthy primary requests
still take one GET; recovery can take two 20-second background deadlines.

Evidence artifacts: `/private/tmp/signal-dash-hn-recovery.pyVcMnYd/` contains
`provider-probe.json`, public response payloads, `response-verification.json`,
`controller-final.json`, `focused-python312.json` and the bounded hash-binding
suite runner. No original cache/config, credentials, private source bodies,
external state, source activation or polling cadence is changed.

Final full suite: **1,620 tests pass**, no failures/errors/skips, Python 3.14.8,
92.36 seconds with inherited `PYTHONWARNINGS=error::ResourceWarning` in all
children. Runtime/test SHA-256 hashes are identical to the successful 119-case
Python 3.12.14 run and are rechecked after verification. Both interpreters
compile the changed Python files; tracked and untracked whitespace checks are
clean. The full report is `full-strict-final.json`. Owned checks completed;
the broader improvement goal remains active. Native Ghostty pixels/input/FPS,
continuous provider availability, all-day resource use and exhaustive coverage
are not proved. No commit, push, private source activation or background service.

## Expose stale running sessions — October 15, 2026

The preceding HN pass is verified progress. Revalidate approved source coverage
before changing another provider. The default cache currently refreshes public
feeds successfully, but lacks several approved shared sources and still reflects
older Meta/Gemini parsing. A read-only `lsof` check identifies Python PID 41334
holding the actual cache; `ps` reports it started October 12 at 10:12:21 local.
No arguments, environment, credentials or private bodies were inspected, and
the process was not interrupted. This is evidence of an older running session,
not a claim that every earlier UI bug had the same cause.

- [x] Compare current configuration without changing it: 46 configured sources,
  37 shared IDs, nine custom, no shared identity overrides. Oracle remains
  declined; the four unanswered optional sources remain disabled.
- [x] Run one finite public collection through the production UI admission
  scheduler, owned HTTP workers and prepared commits into a disposable cache.
  All 37 approved shared-public feeds succeed, including the four free expert
  feeds, OpenAI API notes, NVIDIA results, MiniMax research and DeepSeek/Mistral
  API notes. No mail/SEC contact, account, article/media/weights, paid API,
  private config/cache mutation or closed-app service. A reporting-only SQL
  column mistake stopped the first probe after DeepMind committed; close its
  workers, fix the query and resume that successful source without fetching it
  again. The two initially in-flight reads were cancelled, not treated as
  successful observations. The resumed run takes 8.44 seconds; saved successful
  decoded responses total 5,586,243 bytes, not total wire/aborted-request bytes.
  This finite check does not prove continuous or exhaustive topic coverage.
- [x] Add a passive metadata-only restart notice. Watch loaded project Python,
  the active source config and shared grouping catalogue on a 30-second
  cadence; stop checking once changed. No content reads, directory scans,
  worker, schema/cache or process control. Preserve current configuration and
  all input/read/save/hide/selection behavior; `r` does not hot reload files.
- [x] Keep the incumbent terminal layout/theme. Show a persistent bold prefix
  in the existing status row, leaving ordinary status/errors, position, reader
  actions and controls intact. Impeccable hardening guidance informs the
  scoped warning/recovery copy; its web checks are not native curses proof.
  Inspect baseline/after actual draw-cell renders at 96/180 columns, 12/24 rows,
  with source warnings and cache errors. Only the status row changes; no native
  control/policy retry, visual redesign or automatic restart.
- [x] Finish regressions for metadata cadence/selection, file aliases/removal,
  privacy, no hot reload, idle notice, arrow actions, refresh, quit and non-UI
  command isolation; measure the finite metadata cost/retention.
- [x] Run focused cross-runtime and full strict-child-warning checks, compile,
  whitespace and hash binding. Keep the full goal active, no commit or push.

Evidence is in `/private/tmp/signal-dash-coverage.qtR1vDtw/`: `health.json`,
`collection.json`, public response payloads, `before-cells.json`/`after-cells.json`
and `before-notice.png`/`after-notice.png`. Cell images use an illustrative
palette/font, not the user's native Ghostty pixels or actual contrast setting.
The existing October 12 process cannot receive the new warning retroactively:
the user needs to exit it with `q` and relaunch once to load approved sources
and recent fixes. Do not terminate it without authorization or infer that all
coverage/native-media/sustained-resource requirements are now complete.

Final verification: **1,633 tests pass**, zero failures/errors/skips, Python
3.14.8, 95.25 seconds with inherited `PYTHONWARNINGS=error::ResourceWarning`.
The same current source passes 90 focused notice/startup/lifecycle/health/HN/
navigation/header/reader/update cases on Python 3.12.14. The snapshot binds all
top-level Python modules/tests and shared source configuration; final hashes,
both-runtime compilation and tracked/untracked whitespace checks are rechecked
after the run. No additional runtime UI changes follow the rendered comparison.

The new checks cover arrow-selected Copy link, both SGR wheel directions,
preserved selected identity and saved/read/hidden state, manual refresh of only
loaded sources after config edits/removal, idle display and worker closure.
Initial fixture failures used an unsupported `json` TOML source and assumed
curses always emits complete unchanged status strings; use a supported RSS
fixture and inspect the actual draw status instead. The metadata tests exposed
a real macOS `/var` versus `/private/var` parent-alias issue; normalize parent
identity when selecting loaded project modules while retaining the actual
watched path. No JSON-config feature or terminal-output workaround was added.

Finite local metadata costs: 39 watched files, 7.96 ms initial path/snapshot
setup, 0.105 ms median/0.112 ms p95 per due stat pass. Ten thousand not-due
polls perform zero stat calls; one thousand due passes leave 32 traced Python
bytes, peak 2,056 bytes, no extra threads, and release the watcher on return.
These measurements do not bound slow-filesystem/native input latency or prove
total RSS/all-day leak freedom. The Impeccable web detector returns no findings
for these Python targets; actual cell/owned-PTY assertions, not that web-only
check, support the UI claims. Owned checks have ended; full goal stays active.

## Keep remote image metadata out of local files — October 15, 2026

The preceding restart-notice pass is verified progress. Use its saved public
responses rather than repeat a network sweep. An audit of the 20 saved RSS/Atom
sources finds no relative entry/image URLs or `xml:base`, so defer that separate
compatibility work. Do not substitute a synthetic base-URL feature for a
current issue. Inspecting media admission reveals a concrete inconsistency:
attachment URLs were validated, but body images and cached derived fields could
reach the same local-file-capable materializer without that boundary.

- [x] Reproduce a remote RSS `<img src="file://...">` entering automatic
  prefetch and reaching the local-file read branch. Use an owned fake image and
  intercept `Path.open` before bytes are read; no private/user file, network,
  renderer or original cache/config is used. Add a failing regression before
  changing runtime behavior. No remote exfiltration claim is made.
- [x] Apply one pure absolute HTTP(S) media validator to feed attachments, body
  images and existing network/unknown-kind image/gallery metadata. Reject local/relative,
  data/script/FTP, malformed, credential-bearing, oversized and control-bearing
  values before prefetch. Only matching safe synthetic video posters are
  accepted; body markup cannot invent extractor jobs. Preserve explicit local
  and locally supplied JSON media behavior, full article text and safe gallery
  order. Do not add DNS work, a worker, new cache, schema or source activation.
- [x] Sanitize removed media fields in regenerated metadata rather than retaining
  the old copies. Bump only the RSS parser binding for one fresh response;
  preserve normal item identities and flags. Existing old summaries are filtered
  at access without reading their bodies. Old invalid media-queue projections
  can remain until a normal source/metadata refresh; this does not grant them
  file access and is not a global cache migration.
- [x] Reproduce and fix two related materializer routing errors: HTTP(S) URLs
  must not probe/open a similarly named local filename, and `file://other-host`
  must not ignore its authority and read the matching local path. Owned fixtures
  fail before these fixes. Keep existing preview supervisors, decode budgets,
  HTTPS/public-address checks and cancellation ownership.
- [x] Verify malformed body/Atom variants, safe attachment fallback, synthetic
  posters, owned local-file rendering, legacy paged summaries, no preview-job
  submission, navigation and flag/identity preservation. Compare all saved
  public RSS/Atom entries and measure the validation cost without fresh fetches.
- [x] Run focused cross-runtime and full strict-child-warning tests, compile,
  whitespace and hash binding. No native-app/policy retry, private-config/cache
  mutation, closed-app service, commit or push; full goal remains active.

Temporary evidence: `/private/tmp/signal-dash-feed-context.QrI9BdEe/` contains
`audit.json`, the intercepted owned-file reproducer and `before-boundary.json`.
The shared validator follows Python's explicit URL-check guidance; parsing is
not itself validation or DNS/TLS enforcement. This backend admission repair does
not redesign terminal controls/layout/theme or prove native graphics, all-day
memory, arbitrary JSON trust, continuous availability or complete topic coverage.

All 1,774 entries across the 20 saved live RSS/Atom responses keep exactly the
same prepared item IDs, titles, complete bodies, dates, article links, videos
and 318 images: no metadata differences. The first diagnostic paired `mollick`
with a prefix-matching `mollick-x` response, correctly failing the identity
check. Require an exact numeric request suffix, then verify the newsletter
separately. Its 14 fragment-only footnote links are not relative media; the
earlier blanket no-relative-body-link statement was too broad. No runtime
parser behavior was changed to mask that diagnostic selector error.

Fifteen new regressions include an owned real curses/PTY navigation pass over
poisoned legacy summaries: zero image-job submissions or materializer calls,
working keyboard/SGR wheel navigation and orderly worker closure. Paged metadata
checks forbid body loads and keep flags unchanged. Fresh imports preserve safe
identities and saved/read/hidden state while removing obsolete media fields.
Positive local-file and mock-HTTP materialization checks confirm both authorized
routes still work. Only untyped/local/JSON item kinds grant local-file behavior;
unknown or malformed item kinds default to network-only rather than becoming a
new implicit local permission. Explicit locally supplied JSON remains a trusted
local input, not a general untrusted-import sandbox.

Full suite: **1,648 tests pass**, no failures/errors/skips, Python 3.14.8,
96.19 seconds, `PYTHONWARNINGS=error::ResourceWarning` inherited by children.
All 219 focused media/RSS/Atom/image HTTP/preview/video/restart cases pass on
Python 3.12.14 with the same policy and no skips, including owned loopback tests
outside the socket-restricted sandbox. The preliminary 77-case sandbox run's
nine loopback skips are not counted as proof; the later permitted runs cover
them. Final source hashes, both-runtime compilation and whitespace are checked
against these reports. Original user config/cache and running processes remain
untouched; broad goal stays active.

The standalone metadata getter check (after the full suite ended) uses 194
saved public items with previews. A complete pass measures 0.754 ms with only
admission disabled versus 3.807 ms with checks, about 3.9 versus 19.6 microseconds
per getter. The control is not an old whole-app build, and this is not native
frame timing; validation has a measurable cost. One thousand getter calls leave
61,306 traced Python bytes with a 116,307-byte peak. These are live traced
allocations during the sample, not net heap growth, total RSS or all-day leak
freedom. No additional cache or thread was introduced. The earlier concurrent
cost report is retained separately and not used as an isolated timing claim.

Final artifacts include `public-comparison.json`, `after-boundary.json`,
`getter-cost-isolated.json`, `focused-python312.json`, `full-strict-final.json`
and the final verifier. Native Ghostty behavior, exhaustive source coverage,
long mixed-media sessions and the pending Reddit/source-policy choices remain
outside the evidence; keep the complete improvement goal active.

## Extract local video posters without a web extractor — October 15, 2026

The remote media-admission pass is complete. The next scoped reliability check
is the explicit local-media poster path: it currently invokes `yt-dlp`, just
like a web video. Use a generated owned clip, never the user's Downloads or
running cache, to reproduce and repair this independently of native playback.

- [x] Reproduce local poster failure with a generated subsecond MP4, preserving
  its original bytes and recording helper/staging cleanup before runtime edits.
- [x] Extract a single local frame through the existing cancellable image
  supervisor. Restrict decoder protocols to local files, bound dimensions and
  helper work, preserve display aspect ratio and existing preview/cache limits.
  Keep HTTP(S) poster metadata/fetching and playback controls unchanged.
- [x] Add regressions for local paths and file URIs, malformed/missing files,
  short/anamorphic/rotated clips, cancellation and cleanup. Exercise the actual
  helpers and asynchronous owned dashboard path without native-app automation.
- [x] Run focused checks on both supported runtimes, full strict-child-warning
  tests, compilation, whitespace and final hash checks. No private config/cache
  write, service, paid API, commit or push; keep the full goal active.

Temporary evidence is under `/private/tmp/signal-dash-local-poster.KuMlq0lC/`.

The owned 0.1-second MP4 reproduced `yt-dlp` rejecting the local path as not a
valid URL. It now produces a 160×90 PNG with the same input SHA-256 and no staged
files/helpers left over. Local extraction uses the existing owner/token/cache
path, not another worker or a synchronous UI call. HTTP(S) still takes only the
existing web-metadata and bounded poster-HTTP path; missing or failed ffmpeg
never falls back to a web lookup. Plain/relative local paths and percent-encoded
file URIs work; nonlocal file authorities and unsupported protocols fail before
helper launch. Local JSON remains a trusted input, not a general media sandbox.

Sixteen new tests cover local routing, dependency errors, failed/partial output,
stale-result cancellation, real generated landscape/portrait/anamorphic/rotated
clips, pixel-limit rejection, corrupt/audio-only inputs, an owned HLS-to-HTTP
denial, real owned helper supersession and actual curses/PTY navigation. The
PTY check prepares one local poster, selects another post, reuses the cached
poster, scrolls with an SGR wheel and verifies all workers/previews are released.
It observes the Kitty file command and controller state, not native pixels.

Fixture corrections are kept explicit: ffmpeg requires `0.1` rather than `.1`
for duration; an anamorphic fraction must not become a directory separator in
a generated filename. On the installed ffmpeg 9.0.2, the old `rotate` metadata
tag did not create a display matrix. `rotation.json` confirms that
`-display_rotation 90` does, so the rotation test now uses an actually rotated
input instead of changing runtime geometry to satisfy a false fixture. Older
web-thumbnail tests used bare `video` as a placeholder; use an explicit owned
fixture HTTP(S) URL so they still exercise metadata/network guards rather than
the newly distinct missing-local-file branch. Their safety assertions remain.

An owned 24-cycle local-poster/cache probe retains at most three files/38,037
encoded bytes under its deliberate three-file/64 KiB budget, with all job weak
references and helper handles released and no added Python threads. It invokes
24 ffmpeg and 24 sips helpers. These finite small-clip ownership results do not
prove all-day memory behavior, total decoder RSS, native image quality or smooth
video playback. First-frame posters can be black; this does not scan a video for
a more representative frame, change player controls or download remote video.

Final verification: **1,664 full tests pass** on Python 3.14.8 (96.60 seconds)
and **193 focused media/controller cases pass** on Python 3.12.14 (24.70 seconds),
with no failures, errors or skips and `PYTHONWARNINGS=error::ResourceWarning`
inherited by children. The five corrected web fixtures pass independently too.
The permitted runs include the owned loopback protocol-denial case that the
initial restricted runner explicitly skipped. Both-runtime compilation and all
top-level Python/test/shared-config hashes match the final successful reports.
Tracked and phase-added whitespace checks pass. A whole-file check also finds
one existing blank EOF line in the already-untracked `image_previews.py`;
removing only the new helper reproduces that file's prior successful-report
hash exactly. Preserve this unrelated old byte rather than claim a globally
clean baseline or rewrite already-tested source for formatting.

`before.json`, `after.json`, `rotation.json`, `repeated.json`, the final strict
reports and `final-verification.json` retain the evidence and its limits.
Viewing the generated PNG confirms the fixture's first-frame test pattern, not
native terminal placement or playback. No user media, original cache/private
config, service, account, paid call, commit or push was touched. The complete
improvement goal remains active; native Ghostty/FPS and all-day resource behavior
are not verified by this pass.

## Recognize funding amounts in publisher currency formats — October 15, 2026

The local-poster pass made verified progress. A read-only headline audit of the
saved public collection now finds a concrete Finance omission: Mistral's
`raises €3B` and `raises 1.7B€` announcements are not labeled because the approved
funding matcher only recognizes leading-dollar amounts without another funding
word. This is a format repair within the already-approved funding category,
not a new source, topic, private filter or importance classifier.

- [x] Audit saved public metadata without a fresh fetch or user-cache read;
  record the two omitted headlines alongside existing matches.
- [x] Add failing regressions for the two publisher formats and shared native
  SQL/Python behavior, including technical/pricing false positives and NULs.
- [x] Implement currency-position handling with no body reads, Python SQL
  callbacks, persisted classification, source regrouping or flag/ID changes.
  Measure actual Finance query costs before keeping the implementation.
- [x] Verify saved-public classification deltas, indexed/list queues, warm
  badges, flag deltas and owned controller behavior. Run full strict-child
  warning/cross-runtime checks, compile, whitespace and source hash verification.

Evidence directory: `/private/tmp/signal-dash-update-coverage.SHz6lwkK/`.
The first audit inspects 2,167 saved AI-group metadata rows and finds 21 current
headline matches. Candidate selection deliberately overmatches words like
`learnings`/`grounding`; those are audit candidates, not additional Finance items.

The failed regression and an owned two-item queue establish the before state:
neither Mistral format was labeled and the Finance queue was empty. The repair
extends leading symbols consistently to dollar/euro/pound/yen and recognizes
trailing-symbol numeric amounts immediately after raises/raised/secures. It
does not match a technical number followed later by an unrelated price. Numeric
shapes are headline hints, not parsed financial values or event verification.
Funding/earnings/acquisition labels and eligible source groups stay unchanged.

Common word/leading-symbol matches retain the cheap fixed-GLOB path. Only a
plausible trailing-symbol phrase enters the native suffix matcher. A quoted,
statement-local currency-segment document handles repeated symbols and later
events without Python callbacks or stored classification. Materializing its
length once prevents repeated JSON-length scans; see SQLite's
[materialization guidance](https://www.sqlite.org/lang_with.html#materialization_hints).
The first word-pair prototype was rejected after isolated long-headline cost
grew to about 0.72 seconds. Currency-segment handling took about 0.065 seconds
for that same deliberately long input. Those standalone helper measurements
bypass production admission guards and are not whole-app/native frame timings.

On the owned clone of 2,561 saved public entries, exactly the two Mistral items
join Finance. All 21 existing headline matches/labels, physical-source counts,
other combined views, complete stored bodies, stable IDs and read/save/hide
flags are unchanged. Native and Python classifications agree on every one of
the 2,167 saved AI-group headlines: 21 matches become 23. No fresh fetch or user
cache/config write is involved, and no migration/metadata reimport is needed.

An isolated, randomized 64-sample native badge scan comparison measures median
15.86 ms before versus 16.15 ms after, p95 26.26 versus 24.07 ms. The old matcher
also has a 174.21 ms wall-clock outlier; do not attribute machine/scheduling
tails or improvements to this repair. The first 18-sample exploratory report
is retained separately; use `measurement-isolated.json` and its raw samples for
the final timing evidence. One hundred warm badge/row-count repeats execute
zero SQL statements, and the body cache has zero loads. These checks do not
prove zero native latency, all-day memory bounds or complete event coverage.

Eight new tests include currency positions/units, technical-number negatives,
generated Unicode/quoted/NUL parity cases, indexed/list membership, body-free
counts, flag deltas and an owned curses/PTY run. That run shows each complete
owned body with the funding label, saves the first item, navigates to the next,
verifies expected local auto-read state, and closes all workers. It checks
actual curses cells/controller behavior, not physical Ghostty pixels.

Final checks: **1,672 tests pass** on Python 3.14.8 (105.29 seconds), and **211
focused tests pass** on Python 3.12.14 (11.35 seconds). Both inherit strict
`ResourceWarning` handling; there are no failures, errors or skips. Both-runtime
compilation, tracked/phase-untracked whitespace and all top-level source/test/
shared-config hashes agree with the successful reports and timing evidence.
The broader improvement goal remains active. No source activation, regrouping,
private filter change, service, paid call, account change, commit or push was
performed; native interaction, future provider continuity and complete sustained
AI-release/financial coverage remain unverified.

## Reduce badge-query result handoffs under source parsing — October 15, 2026

The Finance currency-format phase made verified progress. Return to the observed
cold-count/selection stalls rather than assume that a wall-clock outlier proves
slow rendering or SQLite CPU. The current full badge query shares one metadata
projection but returns one row per source and combined view to Python. Test one
aggregate result against that exact query before changing the controller.

- [x] Compare the current row result with a temporary aggregate-result prototype
  on saved public data, both quiet and with actual cold markup source parsing.
  Measure calling-thread CPU and wall time separately; preserve every count,
  group and item flag, and close all owned pressure threads.
- [x] Keep a runtime change only if the complete comparison supports it. Do not
  change global GIL/GC settings, worker counts, schema, filtering, content,
  badge policies, visible layout or control semantics to win a benchmark.
- [x] Add deterministic regressions for one-result consumption, exact mixed/
  empty/delta semantics, body-free reads, errors and cursor closure. Run an
  owned-controller interaction comparison with the same archive and frames.
- [x] Finish full/cross-runtime strict-warning tests, source hashes, compilation
  and whitespace checks. Keep native Ghostty and all-day resource limits clear,
  and leave the full improvement goal active.

Temporary evidence: `/private/tmp/signal-dash-count-handoffs.gvr39ZIR/`.

The actual installed change preserves the existing shared metadata/count query
and its arguments, then packs only source/view IDs and integer totals into one
JSON aggregate result. Python consumes it once and returns the same dictionaries.
It does not change membership, query restrictions, dates, flags, row order,
schema, workers, global GIL/GC settings or persistent cache budgets. CPython's
[SQLite cursor implementation](https://github.com/python/cpython/blob/3.14/Modules/_sqlite/cursor.c)
releases/reacquires the GIL during row/column return; reducing those boundaries
is consistent with the measured contention improvement, not proof of every
waiting/scheduling cause.

The initial prototype preserves every count and original field on 2,561 saved
public records. Its source is retained before runtime edits. `before-method.json`
records the exact old method and hashes: replacing only the installed method
with that original reproduces the complete pre-change module hash. Comparisons
therefore use that actual old method, not a slower invented oracle or omitted
work. No private config/cache or new public request is used.

The final isolated comparison uses 24 samples per policy/case on that archive.
Quiet medians are 17.24 to 16.84 ms elapsed and 15.79 to 15.85 ms calling-thread
CPU. Under three continuous owned source parsers, elapsed medians are 75.09 to
33.08 ms, with CPU 15.81 to 15.57 ms. All three workers complete 26 full passes;
counts and original bodies/IDs/read/save/hide remain identical, and workers
close. This is forced continuous parsing pressure, not ordinary refresh cadence
or native input latency. The early `installed.json` overlaps a short admission
test; use `installed-isolated.json`, not that exploratory timing, for final
claims. Do not infer a universal speedup from the prototype's varied quiet run.

Forty separate recounters per policy retain zero additional SQLite allocation
after warming. Native temporary peaks are 1,828,304 versus 1,830,448 bytes;
Python traced peaks are 83,572 versus 86,574 bytes, live traced bytes 1,384 versus
3,712. The small packet has a transient allocation cost. These finite allocator
observations are not total RSS, a zero-leak claim or all-day behavior.

Verification also finds and repairs a diagnostic coverage regression: the soak
was marking its own local image paths as remote `feed` data. The new admission
guard correctly rejected them. Generated dictionaries now stay untyped/trusted,
as local JSON fixtures do; actual remote RSS still rejects the identical paths.
A deterministic admission regression first fails, then passes with that guard
still in force. Requiring image completion in its two-second rapidly changing
selection run proved timing-dependent, so do not use that as a machine latency
gate. A separate three-second diagnostic records 25 placements and no image
errors, and both longer runs below explicitly require actual placements.

Two sequential 30-second controller runs use 5,000 generated records, sparse
512 Ki-character readers, real source/search/image workers and actual sips.
The old/current runs complete 527/539 actions, 21/21 imports, 365/372 own-body
checks, 13/11 complete large-body checks and 113/119 image placements, with no
unreadable reader jobs. Count-operation p95 is 37.73 to 23.64 ms; overall
key-to-draw p95 is only 63.07 to 61.15 ms. Worst observed turns remain 365.83
and 208.62 ms. These paced asynchronous runs do not execute identical numbers
of actions and do not establish elimination of interaction lag. Counts agree
with the full oracle, every worker closes, and cleanup reports one Python
thread and zero SQLite allocation; four descriptors include the intentionally
open diagnostic log. RSS stays explicitly unmeasured because this runner denies
ps; no denied command is retried. An initial probe-output argument outside its
configured temporary-directory guard was refused before starting; the valid
run returns its report and the wrapper saves it in this owned evidence folder.

Twelve fixed-frame cases per policy (96/180 columns, both filter modes and
three focus states) have identical complete cell hashes, badges and original
archive/flags. These are generated cells and silent image placements, not
native screenshots. Five new count tests cover one fetch, UTF-8/quoted/NUL
identifiers, large integer precision, empty archives/results, scoped counts,
body-read denial and fetch/JSON-error cursor closure. Existing mixed/delta/date/
topic/Finance semantics remain covered; no caller contract is replaced by a
weaker count oracle.

Final checks: **1,678 tests pass** on Python 3.14.8 (103.81 seconds), plus **199
focused cases** on Python 3.12.14 (17.42 seconds), with strict ResourceWarnings
inherited by children and no failures/errors/skips. Runtime/test/shared-config
hashes match both reports; the benchmark hash matches both measured comparisons.
Both-runtime compilation and tracked/phase-untracked whitespace pass.
`final-verification.json` binds those checks to the artifacts above. The broad
goal stays active: native Ghostty/media, remaining long turns, all-day resources,
curation and complete sustained release/financial coverage are not finished.
No source activation, private policy, account, paid API, service, commit or push
was changed.

## Attribute remaining cold queue-page stalls — October 15, 2026

The prior badge-result pass leaves occasional long controller turns. Separate
bounded page-key retrieval from metadata/member decoding before choosing a
repair. Duplicate groups can have more members than the 64-key page limit, so
do not aggregate their complete metadata without a separate memory bound.

- [x] Measure key execute/fetch, metadata loading, retained-cost accounting and
  complete cold pages separately, quiet and under owned source-parser pressure.
  Use saved public data only; verify complete identities/flags and body-free
  navigation, and close all pressure workers.
- [x] Prototype only a measured improvement. Preserve exact ordering/cursor
  anchors, full duplicate membership, error/cursor cleanup and existing cache
  budgets. Reject an approach whose precision or memory tradeoff is unjustified.
- [x] If a runtime change is kept, add deterministic regressions and compare
  exact old/current controller behavior, with real owned media exercised.
- [x] Finish strict-warning/full/cross-runtime checks and evidence hashes.
  Distinguish owned-controller results from native Ghostty and all-day usage.

Temporary evidence: `/private/tmp/signal-dash-key-packets.3cTrLCBn/`.

Attribution uses the same 2,561 saved public records, with no private cache,
configuration or fresh fetch. Twelve cold-page samples per queue/case separately
measure key execution/fetch, metadata loading and retained-cost accounting.
Today takes 3.42 ms elapsed while quiet and 42.66 ms under three continuous owned
markup parsers; key execution/fetch alone have 7.83/13.15 ms elapsed medians under
that pressure, but 1.09/1.19 ms calling-thread CPU. This supports testing fewer
result handoffs, not assuming the underlying SQL or drawing takes that CPU.
All complete page fields, item flags and original bodies remain unchanged;
navigation loads zero article bodies and every pressure thread closes. The first
attribution runner completed its work but used an incorrect diagnostic counter
name before saving. The corrected report uses BodyStore's actual `misses` field.

The installed change packs only the existing native ORDER/LIMIT-selected keys,
not the potentially much larger duplicate-member metadata. A native guard caps
the result at 64 keys and a conservative 64 KiB encoded bound; oversized keys
fall back to the unchanged complete row query. All cursors close before decoding
or propagating errors. SQLite's default JSON REAL representation can round a
microsecond cursor; explicit [26-digit REAL formatting](https://www.sqlite.org/printf.html)
and exact integer anchors preserve the native values. Python reconstructs the
bounded total order, including reverse pages, rather than assuming aggregate
input order. No schema, membership, layout, controls, flags, worker count, global
GIL/GC setting or cache budget changes. Replacing the page method and removing
only the new helper/constant reproduces the exact pre-change module hash.

The initial prototype and actual installed-code comparison each use 24 shuffled
samples per queue/policy/case. The results are deliberately not a universal
speedup: installed quiet CPU medians add about 0.7–0.9 ms per cold page. Under
continuous parsers, Today improves from 35.91 to 21.90 ms elapsed, but Unread
varies from 29.47 to 34.02 ms, physical-source pages are about equal, and deep
jumps do not improve. The earlier prototype favors different queues. Keep these
mixed observations alongside the controller evidence; do not select only the
best microbenchmark or attribute all machine/scheduling tails to the change.

Two sequential 30-second controller runs use 5,000 records, sparse complete
512 Ki-character readers, actual source/search/image workers and sips. The
old/current runs execute 545/548 actions, 22/22 imports, 377/375 own-body checks,
12/17 complete large-body checks and 120/115 image placements, with no unreadable
jobs and all workers closed. Key-to-draw p95 is 58.51 versus 48.66 ms; the largest
observed turn is 203.19 versus 153.82 ms. The largest inclusive queue-page call
falls from 139.62 to 52.57 ms. Most page calls are warm, so their sub-millisecond
median/p95 does not describe cold-page latency. These asynchronous workloads
execute different action counts and do not prove elimination of lag or native
input/paint performance. Cleanup reports one Python thread and zero SQLite
allocation; four descriptors include the intentionally open diagnostic log.
Process RSS stays unmeasured; the denied ps command is not retried.

Separate, untimed tracing after warming compares 80 complete cold pages per
policy. Native retained allocation increases by zero for both policies; native
temporary peaks are 1,097,552 versus 1,167,808 bytes. Python traced peaks are
565,455 versus 564,119 bytes and live bytes 12,344 versus 11,060. The packet has
a small native transient cost, not a new persistent cache. These are finite
allocator observations, not total process RSS or all-day leak proof.

All 114 nonempty pages across configured sources and the six checked combined
views in the public archive preserve every native key and exact cursor anchor;
none requires fallback on that dataset. Eight new regressions cover the guarded
fallback separately, including long, escaped, Unicode and NUL-containing keys,
IEEE/date precision, integers above 2^53, empty/errors/cursor cleanup, reverse
paging, full duplicate membership/flags and complete own bodies. The one-result
test fails before the implementation, then all 117 focused cases pass. Twelve
fixed generated frames per policy at 96/180 columns, both filter modes and three
pane focus states have identical cells/counts/original flags; no native visual
or media-rendering claim is made.

Final checks: **1,686 tests pass** on Python 3.14.8 (102.56 seconds), plus **228
affected tests** on Python 3.12.14 (22.30 seconds). Both inherit strict
ResourceWarnings, with no failures, errors or skips. Both-runtime compilation,
tracked/phase-untracked whitespace checks and final source/test/shared-config
hash verification pass; `final-verification.json` binds the successful test and
measurement reports to the installed code. All owned commands have ended.
The broad goal remains active. Native Ghostty/media behavior, remaining long
turns, all-day resources and complete sustained release/financial coverage are
not finished. No private config/cache, source activation, account, paid API,
background service, commit or push was changed.

## Audit current official release and financial coverage — October 15, 2026

The preceding queue-page pass made verified progress. Shift to release/financial
coverage: compare fresh public inputs with the actual adapters, rather than
treat a successful request or old fixture as proof that no announcements vanish.
Pending optional source choices and Oracle remain untouched.

- [x] Collect currently approved public sources through the production scheduler
  into an owned disposable cache. No private cache/config, mail, SEC contact,
  media, accounts, paid API, service or source activation.
- [x] Independently inventory relevant publication records/date headings and
  compare identities, dates, links and complete note fingerprints. Inspect any
  omission against current official source bytes before changing code.
- [x] Fix a demonstrated coverage problem, with a failing regression first,
  bounded parsing and preserved existing identities/state/HTTP validation.
  If no repair is justified, retain the evidence and choose the next real gap.
- [x] Verify affected behavior, resource bounds and full/cross-runtime checks
  for any retained change. Keep native/sustained coverage limits explicit.

Temporary evidence: `/private/tmp/signal-dash-official-audit.F1AAP1iT/`.

One finite production-scheduler collection completes all 37 previously approved
public sources at 2026-10-15 18:59 UTC, in 7.57 seconds and 5,615,788 decoded
bytes. Every owned worker closes. The cache is disposable; private configuration,
Gmail, SEC contact, Oracle and the four unanswered optional source activations
are untouched. No media, model weights, accounts, paid APIs or service are used.

The offline inventory separately checks the actual input bytes for 31 sources:
raw RSS/Atom entry counts/links/dates, the two configured repository windows,
all supplied Alphabet/Amazon announcement IDs and NVIDIA results notices, and
all six current API dated-note/card-heading collections. The API inventory
retains all 179 OpenAI, 142 Gemini, 57 Grok, 58 Mistral, 22 DeepSeek and eight
Z.ai entries, including notes beyond a 100-item page. Complete API adapter
fields survive the production commit, with only the configured source title
added. The six publication indexes (Anthropic, Meta, Kimi, Cohere and MiniMax's
two indexes) have successful collection evidence, not a new independent
completeness proof. Supplied windows/recognized sections do not establish every
publisher's announcements, unknown layouts or future continuity.

The independent diagnostic initially made three incorrect assumptions, corrected
against the observed inputs without changing runtime parsing: committed API rows
also have their configured source title; Reddit deliberately removes RSS body
wrappers; and Gemini has both comma and comma-free day headings. The audit
does not claim independent Reddit body-normalization coverage. No public
collection was restarted for these offline checker errors.

The financial-headline audit finds a real omission: OpenAI's
[October 3, 2024 credit-facility notice](https://openai.com/index/new-credit-facility-enhances-financial-flexibility/)
is in the current official feed but not Finance updates. The notice describes
financing, not API usage credits; this is a historical coverage defect, not a
new October 2026 announcement. Add only the general singular/plural
`credit facility` phrases to the existing funding rule and its native substring
guard. Do not broaden this into generic credit, investing, finance-workflow,
personnel or customer-case-study matches. These remain English-headline hints,
not verified events, amounts or importance; discussion/negation can still match.

The new positive regression first fails. Six new tests then cover native/Python
parity, punctuation/case/Unicode/NUL boundaries, API-credit negatives, eligible
duplicate members, filters and saved exceptions, read/save/hide deltas,
same-identity refreshes, body-free counts and an owned curses/PTY interaction.
The terminal case shows both original and synthetic plural-phrase examples with
their distinct complete own bodies and the existing funding label, saves the
first, advances with arrow/j navigation, verifies local auto-read flags, and
closes all fixture workers. It is real curses/controller evidence, not native
Ghostty pixels or proof about the user's running process.

An exact old/current matcher comparison on all 2,168 saved AI-group headlines
finds 23 versus 24 matches: only the identified credit-facility record is added.
Every previous label, physical-source count, other-view count, original item
body/identity and read/save/hide flag remains unchanged. Native/list membership
agree, navigation/counts load zero article bodies, and no migration/reimport or
new stored classification is required. The trusted original module is captured
before editing; replacing only the changed rule reproduces its complete hash.

An isolated, shuffled 32-sample count comparison measures quiet median elapsed
15.44 versus 15.75 ms and calling-thread CPU 15.28 versus 15.67 ms. This is a
small cold-query cost, not an input-latency measurement. Warm-count regressions
still issue zero SQL. Forty separate untimed recounters per policy retain zero
additional SQLite allocation; native temporary peaks are 1,830,448 versus
1,832,864 bytes, Python traced peaks 86,950 versus 88,838, live bytes 4,224 versus
4,576. The two additional compiled fixed patterns and native predicates are not
free, but no persistent cache/worker/storage/network work is added. These finite
allocator observations are not process RSS or all-day leak proof.

Final checks: **1,692 tests pass** on Python 3.14.8 (104.77 seconds), plus **234
affected cases** on Python 3.12.14 (23.41 seconds). Both inherit strict
ResourceWarnings and have no failures, errors or skips. Both-runtime compilation,
tracked/phase-untracked whitespace and final runtime/test/shared-config hashes
pass. `final-verification.json` ties the current rule/test bytes to the complete
test reports, public payload hashes, independent inventory and isolated
comparison. Every owned command has ended. The full improvement goal remains
active: six publication indexes lack new independent completeness evidence,
future provider continuity and all major-event coverage are unproven, and native
Ghostty/all-day resources remain unverified. No private config/cache, source
activation, account, paid API, background service, commit or push was changed.

## Publication inventories and Cohere product coverage — October 15, 2026

The preceding Finance pass made verified progress. Independently check the six
remaining publication-index snapshots. A Cohere carousel contains five unexpanded
legacy references; no titles or dates are present for them in the root page.
Prefer one companion official Product Launch index over guessed placeholders or
article fetches. Keep the existing general feed and all old publisher identities.

- [x] Inventory the six saved public inputs independently, with explicit limits.
- [x] Verify the companion index and exact original-item preservation before
  implementation; bound its transfer, records and parsed memory.
- [x] Implement/test an atomic two-index merge, isolated HTTP semantics and
  unchanged read/save/hide state. No private source activation or new service.
- [x] Run current-public replay, failure/cancellation, strict/full/cross-runtime
  checks and final hashes. Keep native and future-coverage limitations explicit.

Evidence: `/private/tmp/signal-dash-publication-inventory.Y3RC4EEH/`.

The separate JSON/DOM inventory uses the six prior public snapshots, not the
production Flight decoder. It checks supplied title/date/link/ID fields with the
current 100-notice window: Anthropic 279 recognized records/100 selected, Meta
16, Kimi 19, MiniMax news nine and MiniMax Research 12. Boundary ties are admitted.
This is concrete snapshot evidence, not arbitrary Flight, every publisher page
or future completeness. It also finds three Anthropic model landing cards whose
calendar days are promoted to midnight timestamps. That separate, unfixed defect
can shorten Today membership; do not call all publication date handling correct.

Cohere's main index supplies 22 complete notices plus five legacy link-only
Product Launch references. The official companion index supplies 16 complete
notices, including all five. Seven overlap exactly; nine are additional, so the
merged result is 31. All original 22 records are byte-for-byte equal as parsed,
including publisher IDs, titles, dates, excerpts and categories. No guessed
slug headlines, fetch-clock dates, article/media downloads or new private source
activation is involved. Both windows are validated, conflicts fail atomically,
and the merged output retains the existing 100-notice bound.

Only Cohere now makes two fixed 2 MiB-bounded metadata requests. Its request
identity includes the composite version/companion URL. Root validators cannot
certify the pair: neither page receives conditional headers and neither ETag is
stored as a composite validator. The full merged digest still skips unchanged
imports. Errors or unsolicited 304s keep the last complete cache without a
third request. Other providers' validation and polling remain unchanged; the
same source worker, cancellation owner, host limits and 15-minute cadence apply.

The first regression fails with the old single-request loader. Twelve new tests
cover exact overlap, duplicate conflicts, malformed/oversized tails before
display limits, both HTTP pages, conditional-header isolation, manual refresh,
unsolicited 304s, atomic cache/flag preservation and companion cancellation.
Existing integration fixtures now explicitly model Cohere's two-index contract.
An owned curses run renders the new companion's distinct own excerpt, saves it,
navigates to the root-page notice, verifies auto-read state and closes workers.
This is not native Ghostty/image evidence. All 95 initial affected cases and
the added companion-body interaction pass on Python 3.14.8.

Two real HTTPS production polls in an owned cache seeded with the old 22 notices
return 31 records, preserve the initial read/save/hide flags, and make exactly
two index requests each. Their elapsed times are 1.57/1.43 seconds; the second
poll skips row import despite changed page bytes. The first diagnostic attempt
stopped before any request because its logger assumed headers could not be
None; the seed was resumed only after verifying no completed request artifacts.
No completed public requests were repeated. Contexts/helpers close after both
polls. No private configuration/cache, optional Cohere API source, SEC contact,
credentials, account, paid API, media, service, commit or push is involved.

The added index is 680,930 decoded bytes in the saved sample; at four polls/hour
that is about 21 MiB extra decoded HTML over eight hours open, not measured wire
bandwidth. Cohere's total per-refresh input cap is 4 MiB. Sixteen shuffled warm
parser samples per policy compare exact old source bytes with the installed
two-index implementation: medians are 22.37/38.98 ms elapsed and 22.29/38.89 ms
calling-thread CPU. The current path intentionally does more coverage work.
Forty separate untimed parses per policy have traced Python peaks
9,017,947/9,029,653 bytes and live bytes 28,131/39,889 after cleanup. Fixtures
preexist tracing; these are parser allocations, not total RSS, native input
latency or all-day leak proof. No persistent cache or worker is added.

The first focused Python 3.12 run finds one test-order failure: a cancellation
test assumes an empty shared HTML cache, but earlier valid work leaves two
entries. An explicit two-entry seed reproduces the same failure on Python 3.14,
so it is not a 3.12 product regression. Give that test class an explicit clean
setup and add a separate seeded-cache case proving cancelled new work neither
admits metadata nor removes/reparses existing entries. Both focused cases pass;
no production cache behavior changes for this correction. Initial reports are
retained as `full-strict-initial.json` and `focused-python312-initial.json`.

Final verification: **1,705 tests pass** on Python 3.14.8 (95.90 seconds), and
**246 affected cases pass** on Python 3.12.14 (8.53 seconds), with inherited
strict ResourceWarnings and zero failures/errors/skips. Both runtimes compile
the changed modules/tests. Tracked/phase-untracked whitespace and final source,
test, shared-config, input and evidence hashes pass. The final verification
records the exact phase diff and ties both successful reports to the current
bytes; no unrelated runtime/config file changes. Every owned command has ended.
The goal stays active: the three Anthropic day-precision defects are not fixed,
the indexes still have finite supplied windows, future major-event coverage is
unproven, and native Ghostty/all-day resources remain unverified. Private
configuration/cache, pending optional sources, accounts, paid APIs, services,
commits and pushes remain untouched.

## Anthropic publication-day precision — October 15, 2026

Fix the three independently identified model landing cards without changing
their identities, title/body metadata, or read/save/hide state. Finance updates
already implements the approved labeled cross-feed headline rules; include its
tests in this pass, without activating another source or touching private data.

- [x] Reproduce calendar-day loss and record exact current public-snapshot output.
- [x] Keep calendar dates as days in visible cards and CMS records; retain supplied
  timestamps and reuse the same date policy already used by Meta.
- [x] Revalidate only affected Anthropic index adapters, not other sources. Prove
  refresh retains item IDs/flags and updates warm Today pages and counts.
- [x] Run strict full/cross-runtime checks, snapshot parity and final source hashes.
- [x] Record results, resource scope and remaining verification limits.

Evidence: `/private/tmp/signal-dash-publication-days.Atpqo39Z/`.

Eight new regression tests first produce 16 failing subcases with the prior
parser and then pass with the repair. They cover visible attributes, human
calendar labels, CMS records, explicit offsets/real midnight, unknown/invalid
dates, card isolation, the exact overlapping-day cutoff, preserved flags/IDs,
and already-open Today/count updates through both delta and full recount paths.
The shared date method is the previous Meta policy; its output does not change.
Sorting still normalizes dates to instants only for comparison. There is no new
identity override, schema migration, persistent cache, worker or polling loop.

The six previously inventoried October 15 public snapshots replay 187 records.
Exactly the three identified Anthropic landing-card date fields change to their
supplied calendar days. Every item ID, order and other field matches the recorded
before state, and all five other providers' output is exactly unchanged. No new
public request or linked article/media fetch is made for this repair. This uses
the saved publisher inputs, not a new live collection or native Ghostty proof.

Both Anthropic index adapters bind their precision version into HTTP identity,
so old validators cannot preserve synthetic midnights. Other adapters are not
invalidated. The actual shared configuration has Engineering as RSS, not an
index: only Anthropic News's configured request key changes. The first snapshot
diagnostic incorrectly expected two configured index keys; its assertion was
corrected to respect actual source types. Neither source configuration changes.
The unit tests separately exercise both supported Anthropic index adapters.

Strict verification passes **1,713 tests** on Python 3.14.8 (103.05 seconds) and
**238 affected tests** on Python 3.12.14 (5.56 seconds), with inherited
ResourceWarnings treated as errors and zero failures/errors/skips. The affected
set includes Finance's approved local headline rules, source scopes, labels,
deduplication, flag persistence and owned curses interaction. Both runtimes
compile the changed parser/test. Final hashes bind every top-level Python file
and shared config to these successful runs; only the parser and the new test
file differ from the preceding phase. Whitespace checks pass. All owned checks
finish; no private config/cache, account, paid API, pending source activation,
closed-app collector, service, commit or push changes.

This is date/state correctness evidence, not a native pixel/FPS, total process
RSS, all-day leak or complete/future announcement-coverage guarantee. No such
resource improvement is claimed. The broader improvement goal remains active.

## Explicit AI investment headline coverage — October 15, 2026

The prior date repair made verified progress. Audit the saved current public
headlines for Finance coverage rather than assuming healthy source fetching
proves the queue catches financial events. Three explicit investment headlines
are excluded by the existing funding/earnings/acquisition rules. Add a narrow
investment hint without treating investment advice or token counts as deals.

- [x] Preserve exact prior code and reproduce the three supplied omissions.
- [x] Add publisher-independent cash/stake rules, native/Python parity and
  unchanged priority for the three established labels.
- [x] Prove source scopes, duplicate membership, saved/read/hide state, body-free
  counts, warm badges, own reader content and owned keyboard/worker cleanup.
- [x] Compare every saved AI headline and quiet recount/allocation costs with
  exact prior code, without a new public request or touching private data.
- [x] Inspect rendered copy at narrow/wide widths; run strict full/cross-runtime
  tests, compilation, whitespace and final source/evidence hashes.

Evidence: `/private/tmp/signal-dash-finance-investment.XPRchlcw/`.

The saved October 15 collection contains 2,168 AI-group headlines. Exact prior
code matches 24; the added investment label matches exactly three more: two
Anthropic headlines explicitly saying it invests $100 million, and OpenAI's
ownership-stake headline for Thrive Holdings. These include older notices, not
three newly announced October 15 deals. All earlier labels remain unchanged,
and native SQL/Python results agree for every supplied AI headline. Finance
queue counts move from 215 to 218; all physical-source and other virtual-view
counts are identical. No original rows, flags, topics or stored classifications
are changed. The public archive is opened read-only and byte-identical afterward.

The new hint requires `invests`/`invested` immediately before a cash amount using
the established prefix/suffix currency formats, or the explicit phrases
`ownership stake`/`equity stake`. It does not use generic investment, financial
services or model-token statistics as a signal. The prior three labels retain
precedence. Amount/verb helpers share their implementation without enlarging
funding's vocabulary; only fixed code-owned patterns enter native SQL. These
are explainable English headline hints, not verified events, importance scoring
or a complete financial news detector. No body scanning, LLM, network request,
Python SQL callback, persistent cache, schema migration or worker is added.

Two new tests first show 70 expected failing subcases on the prior classifier.
All nine new tests then pass, including randomized native/Python parity, NUL and
Unicode/quote boundaries, multi-category priority, proper source/duplicate
membership, filters and flag deltas, same-ID refresh, body-free counts and warm
badge reads. The owned curses test selects Finance with the keyboard, displays
two distinct own bodies with the investment label, saves one, verifies auto-read
and exits with all owned workers closed. It does not test the native app.

Twenty shuffled quiet recount samples per policy compare the exact old module
with current code on the same owned copy of the saved public cache. Median
elapsed/owner CPU are 15.883/15.788 ms before and 16.661/16.435 ms current. This
adds coverage at a measured cold-recount cost, not a speed improvement. Warm
badges issue zero SQL and metadata counts load zero bodies. Forty separate
untimed recounts have traced Python live/peak bytes 11,630/86,764 before and
11,854/101,572 current. Tracing starts after fixture construction/warming;
native allocations and total RSS are not measured. These are finite samples,
not native input latency or all-day leak evidence. The first baseline diagnostic
used SQLite's transaction context where a closing context was needed; that
diagnostic was corrected before writing its successful before report.

Impeccable's scoped clarify guidance keeps the added label factual and the empty
state aligned with the rule; no visual redesign, terminal palette or controls
change. One batched rendered-cell inspection covers matched/empty states at
96 and 180 columns, including long source names. `reader-comparison.png` is an
illustrative-theme rendition of production draw cells, not a native Ghostty
screenshot. The mechanical detector returns no findings for the changed target;
that is not independent native-terminal proof.

Final checks pass **1,722 tests** on Python 3.14.8 (96.92 seconds) and **247 affected
tests** on Python 3.12.14 (5.75 seconds), with inherited strict ResourceWarnings,
zero failures/errors/skips and successful compilation on both runtimes. The
initial 50 affected cases also pass. Final hashes bind both successful suites,
the full corpus/resource comparison, rendered cells and phase diff to current
source bytes. Only the classifier, Finance empty-state sentence and new test
module change runtime/test code in this pass; shared/private config, pending
source choices, accounts, paid APIs, services, commits and pushes are untouched.
All owned checks finish. The full dashboard goal remains active: finite feed
windows, while-closed gaps, future coverage, native input/media and all-day
resources remain unproven.

## Incremental RSS parsing and worker cancellation — October 15, 2026

The investment-headline pass made verified progress. An owned dense-XHTML feed
probe now finds a separate performance gap before cancellable media preparation:
the RSS/Atom adapter builds the whole XML tree in one C call, then serializes all
entries without worker checkpoints. Fix responsiveness and allocation ownership
without truncating feeds, changing content identities or publishing a prefix.

- [x] Reproduce concurrent keyboard delay and uncancellable parsing on valid
  two/four-megabyte Atom inputs in owned curses; record exact prior source bytes.
- [x] Parse fixed-size XML chunks, detach finished entries and preserve the full
  current entry; validate the complete document before returning any snapshot.
- [x] Reuse worker cancellation and positive CPU-yield budgets; keep standalone
  synchronous parsing free of worker clocks, pauses and ownership.
- [x] Compare all saved RSS/Atom output, enrichment, IDs and digests; measure
  complete parse costs separately from cancellation/input latency.
- [x] Complete regression, strict full/cross-runtime, compilation, whitespace
  and final source/evidence binding checks.

Evidence: `/private/tmp/signal-dash-streaming-feed.wMcz9gwg/`.

The first diagnostic attempts were fixture failures, not dashboard measurements:
the controller did not drain PTY output, tried a nonexistent helper method, and
then left focus on Sources. Those processes ended before retry. The corrected
controller selects the physical source, moves focus to Items, drains output
while awaiting the real parser marker and records independent monotonic input,
parse, draw, UI-return and worker-settlement times. It never holds parser work
artificially for timing. The unit cancellation test uses an explicit gate but
does not claim input latency from that gate.

Two well-formed Atom XML fixtures contain 1,000/2,000 entries and dense XHTML-
tagged content, 1,992,829/3,987,829 bytes. Both before inputs arrive during the
measured XML C call and complete parser. Owned key-to-navigation draw times are
136.73/173.68 ms. The final build records 8.95/6.43 ms with both inputs arriving
during the actual parser; one arrives inside an XML feed call. Quit-to-worker
settlement moves from 161.29/359.78 ms to 2.10/4.03 ms, and both final parser
calls raise the owned cancellation signal. Every worker closes and both old
complete cached bodies remain. Cancellation intentionally avoids the rest of
the work; the shorter cancelled parse duration is not a full-parse speed claim.
These are one sample per shape, not p95, every input, live-source or native paint.

The adapter now feeds XML in 16 KiB slices with the standard XMLPullParser API.
Completed entries are extracted before their trees are cleared and removed;
finished non-entry metadata is also released. Full current entries remain intact
for Atom namespace, content/tail, media and title identity handling. Closing XML
and all structural/limit checks must succeed before returning the local list;
malformed tails never publish a prefix. The unchanged limits are 8 MiB and 5,000
entries, not a new display cutoff or a constant-memory/total-process guarantee.
The current large entry and complete output still occupy memory.

Only source-worker callers add the existing two-millisecond burst/one-millisecond
positive-pause policy and cancellation checks; standalone callers add no worker
clocks or sleeps. Large XHTML tree normalization/serialization can also stop.
An initial implementation intercepted every serializer write; its dense-fixture
worker CPU cost was too high. Preserve that evidence as `initial-worker-cost.json`
and use the fast standard writer for entries below 256 nodes, which already reach
frequent entry/chunk checkpoints. Larger entries retain periodic write checks.
The small-writer fast path and large-writer cancellation both have regressions.

Full output replay covers all 20 RSS/Atom sources in the saved October 15 public
collection: 1,776 records, every parsed/enriched field, supplied order, item ID
and complete snapshot digest are identical to the exact prior module. Both
standalone and checked serialization paths are compared. No fresh feed/article/
media request, source activation or private cache/config access is needed. The
parser HTTP binding stays unchanged because valid content semantics are unchanged.

Five shuffled complete-parse samples per policy (without worker sleeps) retain
the exact generated output. The small RSS fixture is 1.335/1.505 ms owner CPU
before/current; the dense 4 MB fixture is 362.225/366.947 ms. A separate untimed
traced parse of the latter peaks at 74,738,089/4,716,220 Python bytes, with complete
output alive in each case. After dropping output and collecting, live traced
bytes are 480/208. The small RSS peak instead rises from 126,318 to 168,671 bytes;
this is a large-tree reduction, not a universal allocation or CPU improvement.
Input data and reference output preexist tracing. Native/total RSS is not measured.

Separate three-sample complete worker-context parsing/enrichment includes the
real cooperative sleeps: the saved 1,294-item OpenAI feed has medians 41.696/
63.141 ms elapsed and 41.615/45.241 ms CPU before/current. Dense 4 MB medians are
451.941/900.758 ms elapsed and 450.805/542.678 ms CPU. Refresh completion is slower
and incurs checkpoint overhead; that is explicitly traded for responsiveness
and bounded tree lifetime. These measurements exclude HTTP, cache preparation/
commit and sustained/background activity. No full-refresh throughput win is claimed.

The first full and cross-runtime suites each find the same real defect in the
new implementation: Expat can defer large-token events until close(), and an
undrained final queue could appear empty. The independent Expat 2.8.3 diagnostic
on Python 3.12.14 sees end:item only after close. Drain EOF events through the
same extraction/validation path, without disabling normal reparsing protection.
Root-attribute and entry-attribute cases now pass on both runtimes. Failed suite
reports/source bytes are retained under `before-eof-*`; corrected suites are not
presented as if the first implementation had passed.

Python's official XML-security guidance identifies quadratic large-token parsing
below Expat 2.6.0. Reject those old libraries before constructing a feed parser,
give a specific update-Python error and retain the last-good cache/flags/HTTP
state. There is no unsafe override, new dependency or automatic installation.
The version-boundary/error-isolation cases are simulated; no vulnerable runtime
is installed or exercised. The Quick start now states the actual XML requirement.

Final checks pass **1,739 tests** on Python 3.14.8 (97.80 seconds) and **400 affected
tests** on Python 3.12.14 (18.60 seconds), with strict ResourceWarnings and zero
failures/errors/skips. All **17 new cases** pass independently. They cover early/
mid-parser cancellation, node ownership, complete-source failure isolation,
encodings/entities/large attributes/EOF, fast/checked writers, owner release,
worker pause cancellation and the runtime guard. Both runtimes compile the
changed modules; tracked/phase-untracked whitespace checks and final source/input/
evidence hashes pass. Only the parser, load_feed integration, new test and docs
change; shared/private configuration, accounts, paid APIs, services, commits and
pushes are untouched. All owned jobs end. The wider goal stays active: native
Ghostty input/media, all-day resources and complete future signal coverage remain
unverified, and while-closed collection stays disabled.

## Bounded Author filters counts

Checklist:

- [x] Measure the incumbent panel against generated retained history.
- [x] Add failing count-cardinality/empty-state regressions, then bound the query.
- [x] Check sparse and dominant author distributions before choosing an index hint.
- [x] Run full strict and affected cross-runtime checks against the final sources.
- [x] Confirm exact rendered cells, input controls, unchanged flags and source hashes.

The panel can show only the selected author and at most 100 personal mutes,
but its old GROUP BY returned every cached author for that source. The saved
baseline at `/private/tmp/signal-dash-author-targets.rM3YN8mr/` binds exact source
hashes and generated inputs to the prior count/exemplar/rendering behavior.
There is no private config, cache, account or live-source access in this pass.

The new query uses bound, deduplicated author targets with the existing partial
author index and the same saved/hidden/projection predicates. No selectable
authors means no item-count SELECT. Expired mutes still appear with zero counts;
configured readonly choices, including the existing normalized-empty edge case,
keep their behavior. Examples, keyboard/mouse targets, selection preservation,
revision invalidation and the 100-mute limit are unchanged. This is not a new
filter, classifier, index, schema migration or author-count cache.

The first eight tests fail in five places on the exact old implementation:
unrelated returned groups, an unnecessary empty-state item query, the maximum
target set, overlap deduplication and unbound requested author targets. These
are cardinality/SQL assertions, not flaky elapsed-time gates. Additional
coverage preserves sparse/dominant examples, read-row counts, saved/hidden and
old-projection exclusions, original titles, scope errors, invalid preferences,
warm no-query navigation, bound values and unchanged post flags/body data.

The first A/B probe finds a second source-position scan in the three-title
preview: 25,100 VM steps at 5,000 unique authors. Merely literalizing the
projection version does not change that plan. Forcing the author index is
tested separately, not shipped: at 50,000 distinct authors it reduces owner CPU
to 0.069 ms, but in a 50,000-post dominant-author case it increases CPU from
3.277 ms baseline / 3.520 ms count-only to 13.575 ms. The preview keeps its
incumbent plan; no hint or redundant index is added to disguise that tradeoff.
The exploratory failed index-plan assertion is preserved in `example-red.json`,
then replaced by a distribution/semantics test rather than encoding a slower
plan as a requirement. `preview-experiment.json` records nine shuffled samples
per policy and shape; this is a generated database experiment, not user latency.

With the count-only change, twelve shuffled samples in the same quiet process
show 5,000-author panel medians of 3.941/0.481 ms before/current, 50,000-author
medians of 47.170/7.442 ms, and 50,000-author plus 100-mute medians of
46.622/7.802 ms. Returned count rows fall from 50,000 to 1/101; the full refresh
still includes the unchanged three-title preview scan. Separate traced refreshes
peak at 9,129,062/2,774 Python bytes for the 50,000-author one-target case and
9,140,726/40,928 bytes with 100 personal mutes. Native/total process RSS, every
data distribution, all-day behavior and physical Ghostty paint are not measured.

Final verification passes **1,748 tests** on Python 3.14.8 (99.38 seconds), plus
**238 affected tests** on Python 3.12.14 (8.62 seconds), with strict inherited
ResourceWarnings and zero failures/errors/skips. The **51 focused checks** include
all **nine new tests**, owned-terminal keyboard/mouse/reader behavior and existing
author-count/state isolation. All nine full captured-cell/style/target fixtures
are exact before/after matches; the two rendered PNG samples also match inside
their terminal-cell regions. Their illustrative palette is not a native Ghostty
screenshot or proof of physical mouse/video behavior. Impeccable's detector
returns `[]` for this Python target, not a semantic or native certification.

The final verifier binds these results to all top-level Python/shared-config
hashes. Compared with the preceding Finance verification, only `author_panel.py`
and `test_author_targets.py` change there; this README/log update is separately
hashed. The example/rendering methods are byte-for-byte unchanged. No new private
configuration, subscriptions, paid APIs, services, commits or pushes are needed.
All owned jobs end. The goal remains active; the preview scan and wider native,
long-session and future-signal coverage work are not declared complete.

Local manual check after restarting the dashboard:

1. Select a Reddit post and press `a`: Author filters shows its exact count and
   up to three cached examples, with the selected control visible.
2. Select with arrows or the wheel, then press `Esc`: return to the reader;
   no mute is applied without `Enter`.

## Keep unseen release-note revisions out of shared read receipts

Checklist:

- [x] Classify the preceding Author filters turn as progress; audit local
  update-retention, failure/retry and duplicate-version interactions next.
- [x] Reproduce an unseen note disappearing, using actual parser fixture shapes.
- [x] Fail regressions before changing grouping; preserve IDs, destinations,
  original bodies, flags, exact counts and selection of an updated member.
- [x] Upgrade only known derived indexes/projections and check rollback.
- [x] Check owned arrow/mouse navigation, search, excerpt tails and key budgets.
- [x] Replay the saved public snapshot and the deterministic transition probe.
- [x] Finish full/cross-runtime checks and source-bound final verification.

Evidence lives under `/private/tmp/signal-dash-update-transitions.H8gex5ki/`.
Four deterministic generated-cache runs, 240 steps each, first find no mismatch
between list and native queues across refreshes, failed imports, flags, stale
receipts, clock changes and filter reveal. That does not prove unseen content
was actually displayed: both implementations shared URL-only note grouping.

A separate witness finds a real miss. Two supported source IDs collect the same
Gemini section URL but different complete publisher-note fingerprints. The first
source's old body is displayed; the second contains a synthetic new model. On
auto-read, both current fingerprints pass their individual stale-receipt guards,
and both rows become read. AI updates becomes empty without displaying the new
body. The two targeted regressions fail for all three Gemini/Grok/Z.ai parser
shapes, including loss from the approved cross-feed Finance queue.

Group fingerprinted release notes by both canonical section URL and their full
review digest. The internal key is a fixed 69-character SHA-256-based string;
it is not a new public URL, item identity or persisted revision record. Unknown
note fingerprints cannot certify equivalence, so those records stay separate.
Ordinary article URL grouping, model-catalogue no-group behavior, source groups,
publisher dates, actual links and the existing save/hide/read commands remain.
Identical known versions still group and share actions. If sources disagree,
their different versions stay independently reviewable until they converge.

Keep the grouping rule shared between list deduplication, native projections,
flag-snapshot closure, selection tickets and search fallback keys. When a record
changes version, selection follows that exact publisher record's current key,
not an old-version peer at a warm hint. Bodies are not loaded for this lookup.
Projection version 3 rebuilds only known reserved version-2 indexes (and the
previously supported version-1 definitions), then streams compact metadata
repairs. Unknown reserved definitions reject and roll back the entire upgrade;
user indexes, original rows/IDs/bodies/flags and source HTTP state stay intact.
Already incorrect historical read flags are not inferable and are not reset.

All 15 new cases pass before the broad suite. They cover three parser shapes,
AI/Finance auto-read, identical versions, Save/Hide deltas, warm selection,
full fingerprints beyond identical clipped excerpts, unknown legacy versions,
ordinary articles, failed commit/retry, stale grouped receipts, complete-body
search, version-2 migration without original-body reads, second-open no-op,
unknown-index atomic rollback, stale prepared projections, and owned curses
arrow/mouse-wheel navigation with distinct rendered bodies and worker cleanup.
The v3 upgrade exposes an old date-migration test hard-coding v2 in its failure
trigger; replace only that test constant with the actual projection version.
The initial new Today test also used one date for all provider fixtures; use
each provider's supplied publication date. Initial failed reports are retained.

An early unshipped revision key concatenates the full destination and exceeds
the existing page-packet bound for long section URLs. A failing structural test
now enforces a fixed-size internal key and the unchanged 64-KiB packet budget.
No packet, metadata/body/page cache limit, parser limit or runtime dependency is
increased. The first cost fixture incorrectly asks for 1,000 notes beyond the
unchanged 500-note parser limit; its rejection is retained and the probe is
corrected, not the production limit.

Seven quiet samples per shape compare exact prior/current code with two
identical archives. At 500 notes per source, one-source preparation owner CPU
is 17.592/18.187 ms, cold badge CPU 3.574/3.505 ms, and cold first-page plus badge
CPU 9.582/10.676 ms. These are finite quiet costs, not input latency or a speedup
claim. The separate page trace peaks at 573,410/574,388 Python bytes; allocated
SQLite pages total 1,798,144/1,830,912 bytes (32 KiB more). At 25 notes, page
peaks are 224,976/225,408 bytes and SQLite pages rise by 16 KiB. Every measured
navigation/count path reads zero bodies; 100 warm badge reads issue zero SQL.
Input hashes match, and native/total process RSS and long-session use are not
measured. No paid API, background collector, subscription or private edit is added.

The first full run finds a genuine ordinary-read-path regression: calling
story_url again when constructing a merged group raises the existing parse
guard from two calls to three. Preserve that failed 1,763-test report as
`full-initial.json`. Reuse the canonical URL already computed for each incoming
member; do not weaken the guard. Its three existing cases plus all 15 new
regressions then pass on the final sources. The quoted final cost numbers above
are rerun after this repair; intermediate cost/frame evidence is retained.

The saved October 15 18:59-UTC public snapshot contains 2,564 records from 37
approved sources. Replay read-only originals into separate owned before/current
copies: original IDs, positions, full JSON, flags, timestamps, summaries and
all source state share the exact same preservation fingerprint after upgrade.
Queue work/migration is denied original-body reads; the preservation audit itself
does read originals for hashing. All five checked views retain exact identities,
members, order and labels: Unread 2,559, AI updates 2,168, Finance updates 218,
AI collection 2,168 and Finance collection 191. This historical snapshot has no
new disagreeing copies; it is a non-regression replay, not a fresh coverage
or live-provider claim. No original cache is upgraded or edited by the replay.

The final deterministic probe also passes 960 steps with start/end source hashes
bound. Changed grouping can alter random candidate choices, so before/current
terminal row counts are not claimed equivalent. Each run checks its own complete
native/list membership and incremental/full count invariants after each action.
The independent unseen-content witness and actual curses arrow/wheel tests,
not the shared grouping oracle alone, establish the repaired read behavior.

Final strict runs pass **1,763 tests** on Python 3.14.8 (105.91 seconds) and
**423 affected tests** on Python 3.12.14 (13.74 seconds), with zero failures,
errors or skips and inherited ResourceWarnings-as-errors. The final verifier
binds all source/shared-config hashes, six rendered fixtures, failure/witness
reports, public-state replay and finite costs. Only four runtime files and two
test files change versus the preceding Author filters phase; the shared config
is identical. Whitespace checks pass. Impeccable's detector returns `[]` for the
Python target, not a semantic/native certification. Captured cell renderings
keep the existing controls/theme mechanics and show both distinct bodies;
their illustrative palette is not a physical Ghostty screenshot.

All owned jobs end. The broader goal remains active: native Ghostty/media,
long-session resource behavior, very-large-history one-time upgrade latency,
future upstream continuity and complete major-event coverage are not proven.
No private configuration/cache, account, source activation, paid call, service,
commit or push is changed. Previously incorrect read flags cannot be safely
reconstructed, and collection while closed remains disabled as requested.

Local regression check: from the dashboard repository run
`python3 -W error::ResourceWarning -m unittest -q test_release_dedup`.
Expect 15 passing cases, including owned arrow/mouse navigation and migration
preservation. Restart an already-running dashboard to use the new code.

## Reduce the one-time release-note cache upgrade cost

Checklist:

- [x] Classify the preceding update-retention turn as progress; measure its
  one-time upgrade using exact old-producer disk caches before optimizing.
- [x] Fail a structural regression before adding a version-specific shortcut.
- [x] Preserve full repair for old, damaged, unknown and future projections.
- [x] Catch and repair a Python-version Unicode normalization difference.
- [x] Audit every derived field and original record/state in bounded fixtures.
- [x] Check actual cached-startup handoff and older-runtime cache compatibility.
- [x] Finish full/cross-runtime suites, whitespace and source-bound verification.

Evidence lives under `/private/tmp/signal-dash-upgrade-cost.1nsBw9cl/`.
The unchanged v2 producer creates two owned disk caches: 5,000 or 50,000 ordinary
RSS rows plus 100 parser-shaped Gemini release notes. Original JSON, positions,
timestamps, summary versions, read/save/hide combinations, source state and an
unrelated user index are preserved. No private cache/config, network, provider,
media or native UI is involved.

The v3 upgrade previously recomputed every derived field even for verified v2
summaries. In the known v2-to-v3 transition, only the duplicate key changes.
Validate the summary digest and current normalized title/author/category fields,
then update only the duplicate key and projection version. Keep the existing
per-source transaction and streaming cursor. Missing/old summaries, failed
digests, incompatible filters, old/unknown versions and future target versions
still take the full repair. No new projection version, dependency, schema field,
cache size, parser limit or source/polling policy is introduced.

The first shortcut passes ordinary fixtures but a new red test catches a real
cross-runtime compatibility issue: Python 3.12's Unicode 15 tables leave two
letters unchanged that Python 3.14's Unicode 16 tables casefold. A summary hash
alone cannot certify the cached normalized filters. Share normalization with
the full projector and fall back when its result differs. An actual v2 cache
created on Python 3.12.14 then upgrades on Python 3.14.8 with every derived field
equal to a fresh projection and original rows/flags/source state unchanged.
The failing report and first timing report are retained, not relabeled final.

Three quiet independent upgrade copies per size, with allocation tracing kept
in a separate untimed copy, compare unchanged prior/current runtime sources.
Median schema-open plus metadata-to-queue readiness falls from 302.695 to
130.336 ms for 5,100 rows and from 4,762.558 to 1,981.988 ms for 50,100 rows.
The large-cache metadata portion falls from 4,612.531 to 1,861.683 ms; schema
work is not eliminated. Every row's complete derived tuple matches the full
current projector, original state/user index remain exact, no body read occurs
during upgrade, and repeat opens perform zero metadata writes. Separate
50,100-row Python allocation peaks are 54,338/54,588 bytes: no memory-reduction
or total-process-RSS claim is made.

A single separate sample per policy exercises real `run_cached_ui` through its
curses handoff, including checkpoint setup, with only the UI wrapper replaced.
At 50,100 rows the handoff takes 5,049.487/3,270.133 ms wall and
4,847.680/2,378.517 ms owner CPU. Both runs preserve originals, read zero bodies
and close their cache/checkpoint worker. This is not physical Ghostty first
paint, interactive latency, media playback, an all-day soak or live-provider
proof; the OS background load is not controlled.

Nine new regressions enforce key/version-only SQL writes, no full projection
or body reads for compatible v2 rows, complete old/damaged/future repairs,
cross-runtime normalization, other-source preservation, late-failure atomic
rollback and repeat-open no-op. Focused checks pass before the broad suites.

Final strict checks pass **1,772 tests** on Python 3.14.8 (104.35 seconds) and
**305 affected tests** on Python 3.12.14 (7.94 seconds), with zero failures,
errors or skips and inherited ResourceWarnings-as-errors. The saved public
snapshot replay preserves all 2,564 original records and source state across
37 sources, every derived field, and the five checked queues' exact members,
order and labels. It makes no fresh network calls or live-continuity claim.
The first replay comparator incorrectly compares native tuple-shaped counts
directly with saved JSON lists. Normalize that representation before comparing
the same complete values; do not change production behavior or expected counts.
The failed owned replay database remains separately preserved.

The final verifier binds all runtime/shared-config hashes, prior/final finite
costs, the real older-runtime cache, public replay and strict reports. Only
`dashboard.py`, `queue_store.py` and the nine-case `test_projection_upgrade.py`
change versus the preceding phase; shared configuration is identical. README
and this log explain the narrower upgrade and its limits. Whitespace checks
pass. No UI or rendering is changed, so this phase adds no screenshot claim.

All owned jobs end. The broader goal remains active. The one-time upgrade still
scales with history; native input/media, all-day resource use and complete
future-event coverage remain unproven. No private settings/cache, paid API,
source activation, account, service, commit or push is changed. While-closed
collection stays disabled as requested.

Local regression check: from the repository run
`python3 -W error::ResourceWarning -m unittest -q test_projection_upgrade`.
Expect nine passing cases. Restart an already-running dashboard to use the
change; the next open repairs derived metadata without redownloading posts.

## Failure/recovery resource lifetime in an open controller

Checklist:

- [x] Classify the preceding upgrade turn as progress; inspect current scheduling,
  worker/result cleanup and earlier resource coverage before choosing a change.
- [x] Rule out the initial busy-wait hypothesis: pending source jobs already use
  the controller's 100-ms idle poll, rather than the overdue-schedule 1-ms wait.
- [x] Exercise owned slow failures/recovery with actual controller input/cache
  work, complete large readers and bounded resource observations.
- [x] Check prepared payload lifetime while workers are idle, not only on close.
- [x] Bind finite results to current sources and report remaining limits.

Temporary evidence: `/private/tmp/signal-dash-refresh-recovery.7PYKCs6V/`.
No native Ghostty control, public HTTP, process inventory/RSS command, private
cache/config, source activation, account, paid call, service or publication is
needed. Slow/failing source outcomes are injected around actual worker source
preparation; this does not verify real HTTP timeout/disconnection behavior.

Run separate untraced and traced 120-second workloads: 5,000 generated records,
40 physical sources, 120 sparse 131,072-character readers, real source/search/
reader/image workers and SQLite writes, paced raw keys and SGR mouse input.
Each source's first attempt fails: 14 timeouts before preparation, 13 parse-like
rejections and 13 upstream-like errors after complete preparation. Existing
manual/periodic retries recover all 40 sources, without changing backoff or
cadence. Weak references confirm all 26 rejected PreparedItems are released.
Image conversion is real; placement uses the existing silent GridWindow stub.

The untraced run takes 120.05 seconds: 2,136 actions, 92 imports, 108 searches,
1,683 own-body checks and 887 complete large-body checks. Its 816 reader jobs
settle as 739 completed and 77 cancelled, with zero unreadable outcomes. Input
to instrumented draw median/p95/max is 3.676/48.256/92.229 ms. The slowest turn
is a filter toggle: inclusive badge recount 37.369 ms and selection restoration
20.321 ms, with owner CPU 31.285 and 20.266 ms. These become the next measured
investigation target; they are not attributed to network or native rendering.

The traced run takes 120.17 seconds: 1,837 actions, 85 imports, 860 own-body
checks and 170 complete large-body checks. All 696 reader jobs settle (314
complete, 382 cancelled, zero unreadable). Tracing changes scheduling, so the
two runs are not a before/after performance comparison. Both retain exact final
incremental/full badge parity and enforce the existing cache/worker budgets.
Sampled descriptors stay at 8–11 and Python threads at 9–10; each run closes
all workers and returns to three descriptors, one thread and zero reported
SQLite allocator bytes. Every owned fixture directory is removed.

Traced Python samples warm from about 1.10 MB into a fluctuating 3.78–5.64 MB
range. Active exit retains 5.05 MB; after resources close/forced GC it retains
1.87 MB, including diagnostic grid/timing/report structures. Tracing starts
after seeding; sampled heap is not peak or whole-process RSS. No flat-memory,
all-day, physical Ghostty input/media or unconditional no-leak claim follows.

Add one deterministic idle-worker regression. Alternate success, timeout and
post-preparation rejection for 24 real worker jobs. Observe arrival at the next
blocking request read so publication/cleanup has finished without a sleep race;
then drop the consumer result and verify its prepared snapshot is gone before
worker shutdown. An isolated in-memory mutation that removes the existing idle
cleanup fails this test, while unchanged production code passes. Keep failure
messages scalar so a broken assertion cannot dump a whole prepared body.

Two early diagnostic errors are not application defects: the benchmark rejects
an output outside this environment's configured temporary directory before
creating fixtures, and the first full run tries to weak-reference a NamedTuple
rather than its weak-referenceable PreparedItems. Correct the diagnostic and
rerun; only the two successful source-bound reports support the figures above.
The initial mutation/focused reports remain separately preserved.

Affected strict suites pass 121 cases on both Python 3.14.8 and 3.12.14, with
ResourceWarnings as errors and no failures/errors/skips. Runtime and shared
configuration are byte-for-byte unchanged; only `test_refresh_budget.py` and
this log change this phase. The preceding full 1,772-test runtime check is not
represented as a new full-suite run after adding this test. Whitespace and final
source/evidence checks pass. All owned jobs end, the full goal remains active,
and native media/input, all-day resources and sustained future coverage remain
open. No accounts, source membership, private state, paid access, services,
commits or pushes change.

## Bound cold selection work after a filter toggle

Checklist:

- [x] Classify the preceding failure/recovery turn as progress; inspect the
  installed count-cache and native selection paths before choosing a repair.
- [x] Compare equivalent ordinal prefix SQL in a bounded generated archive.
- [x] Keep only an evidence-backed change; preserve exact filter/group/order,
  unknown-date, hidden/saved and complete current-body selection semantics.
- [x] Add a regression before implementing, then verify affected scopes and
  finite before/current controller costs without native or universal claims.

Evidence root: `/private/tmp/signal-dash-filter-turn.6TP1nKOg/`.
The initial candidate adds a logically implied time range to combined-queue
selection-prefix counting, allowing the existing time index to skip older rows.
It does not change source filters, duplicate membership or the selected target.

The old predicate already requires a preceding date or an equal-date ordering
tie, but SQLite does not derive a range seek from that OR expression. Add the
implied `COALESCE(e.queue_time,0) >= t.stamp` before the unchanged exact prefix
predicate for date-ordered combined scopes. The selected target still resolves
through its original indexed lookup, in the same SQLite snapshot. Physical
source ordering is by position rather than date and retains identical SQL.
No schema/index, cache, worker, membership, receipt, flag, body or UI changes.

Before implementation, the new instruction-count regression fails in all four
Today/Unread and filter-mode subcases: increasing strictly older history from
100 to 2,100 rows grows native VM callbacks from 95 to 1,175 (Today, filters
active), with similar linear growth in the other scopes. After implementation
the generous relative work bound passes without elapsed-time assertions. A
second regression compares complete independent window-order ordinals across
physical/raw and combined AI/Finance/date scopes, both filter modes, duplicate
ties, hidden/saved exceptions, NULL/epoch/negative dates, adjacent IEEE times
and infinities. Selection is denied body loading and metadata decoding.

The initial prototype and final installed comparison use the same owned
5,000-row/40-source archive. Seventeen interleaved shuffled before/current SQL
samples per position/scope/mode preserve every selected ordinal against the
independent window order. With filters active, first Today selection improves
from 13.764 to 0.094 ms median wall (13.740/0.095 ms owner CPU); first Unread
7.179/0.045 ms, and first Finance updates 3.495/0.032 ms. Mid-list samples
improve less. End-of-list Today is 15.190/15.505 ms and Unread 10.041/10.299 ms:
not every position speeds up. Physical raw/merged SQL is unchanged. All 30
sampled shape/position/mode cases are exact and read no original bodies.
EXPLAIN changes the Today prefix from an index scan to an index range search,
while preserving the indexed story target lookup.

Two separate 40-second actual-controller runs change only the ordinal method
to its exact saved prior/installed definition. They use 5,000 records, 40
sources, sparse complete 131,072-character readers, actual workers/imports/
search/sips and paced raw keys/SGR. GridWindow/silent image placement is not a
physical terminal. Each records 34 filter turns: median 66.758/44.910 ms,
p95 94.866/94.676 ms, and maximum 97.314/129.118 ms. Overall input-to-instrumented
draw p95 is 62.059/50.572 ms, but its maximum also increases. Keep the worse
tails visible; these asynchronous runs are not fixed-work or native latency
proof. The largest new filter turn includes 54.452 ms inclusive page work
(36.241 ms owner CPU) and 8.017 ms selection restoration (0.816 ms CPU).
Remaining cold page/count work and scheduling need further measurement.

Before/current runs perform 711/708 actions, 58/58 imports, 531/526 own-body
checks and 265/263 complete large-body checks. All reader jobs settle with zero
unreadable outcomes, workers close, badge parity holds, and cleanup leaves three
descriptors, one thread and zero reported SQLite allocation. Process RSS is
unmeasured and its denied inventory command is not retried.

The saved October 15 18:59-UTC public snapshot replays into an owned copy:
2,564 records from 37 sources. All 486 sampled first/middle/last selections
match before/current and independent window identities/order across physical
raw/merged and combined queues in both modes. Original JSON, IDs, positions,
flags, timestamps and source state stay exact; navigation reads zero bodies.
This is historical non-regression evidence, not new fetching or future coverage.

All 90 affected checks pass on Python 3.14.8 and 3.12.14 with inherited strict
ResourceWarnings and zero failures/errors/skips. The complete suite passes
**1,775 tests** on Python 3.14.8 (114.54 seconds), also with zero failures,
errors or skips. Final source-bound verification and whitespace checks pass.
All owned jobs end. Only `queue_store.py`,
`test_selection_range.py` and this log change versus the preceding phase;
shared config and other runtime files are identical. No private cache/settings,
account, source activation, paid call, service, commit or push changes. The
broader goal remains active, including native input/media, remaining cold-query
tails, all-day resources and sustained major-event coverage.

## Avoid expired-history scans for sparse Today pages

Checklist:

- [x] Classify the preceding range-selection turn as progress and attribute
  current cold-page work before choosing a repair.
- [x] Keep mutable read/gallery pages on the existing invalidation path; do
  not introduce cross-filter page reuse without its own state contract.
- [x] Demonstrate old-history scaling in a small Today queue and compare the
  existing full-scope alternative before prototyping a bounded index path.
- [x] Fail a VM-work regression before changing runtime code; preserve exact
  date/group/filter/flag/body semantics and a complete dense-group fallback.
- [x] Verify installed finite costs, all affected scopes and both runtimes.

Evidence: `/private/tmp/signal-dash-page-reuse.RzMJb9Fz/`. No private data,
network, source activation, account, paid call, service or publication is needed.

Nine quiet cold-page samples per scope/mode first separate key retrieval,
metadata decoding/grouping and byte accounting. In the generated 5,000-record/
40-source Today case, key owner CPU is about 4.2 ms, inclusive metadata work
2.7 ms and accounting 1.6 ms. Nested decode/grouping work must not be summed
again. Keep current invalidation of mutable read/gallery pages. A separate
valid-producer cache exposes a specific key-path problem: 24 recent/undated
items among 5,000 versus 50,000 expired records take about 2.5 versus 17.2 ms.
The existing compact full-scope query still scales with history; do not ship
that weak improvement or infer universal controller latency from quiet costs.

For only a cold first combined Today page whose cached visible count fits the
existing 64-key page, probe a global union of undated and recent-until row IDs
through the existing `items_queue_time` and `items_queue_until` indexes. The
scalar guard visits at most 65 candidates and closes before the key request.
It includes local, inactive and filtered candidates, so its work bound does
not require finding 65 eligible source/filter matches in an unlimited history.
If there are more than 64 global candidates, retain the original complete
ordered path. This is a cost guard, not an item/member limit.

When the guard fits, use integer-primary-key candidate seeks and retain the
original membership, publication-day boundary and complete story-predecessor
checks in one key-selection statement. The row-ID union is a superset, not a
replacement for those rules. No new schema/index, retained cache, worker,
budget, source/filter policy, state flag, graphics or input behavior is added.
Warm cache hits bypass the probe. Dense views, raw/physical/other queues and
deeper pages keep their prior path. Even an external change after the cost
guard cannot truncate results: the selection recomputes the complete union.

The new native-work test fails before implementation in both filter modes:
100 to 2,100 expired records grow 100-step VM callbacks from 69 to 390 and
57 to 218. Its generous relative bound passes after the repair on both Python
runtimes. Nine new cases also cover exact cutoff and overlapping/ended days,
unknown/invalid/future dates, local/inactive scopes, hidden/saved exceptions,
complete duplicate groups larger than a page, 64/65 boundaries, empty results,
unrelated views, guard-cursor cleanup/failure propagation, and changed bodies/
flags/clock. Rejected dense candidates use the complete fallback, including
all 81 members of the duplicate-group fixture.

Seventeen shuffled before/installed whole-page samples per case/mode warm badges
outside timing. With filters active, the 24-item Today page over 50,000 expired
rows falls from 18.670 to 1.784 ms median wall (18.582/1.784 ms owner CPU).
At 5,000 expired rows it is 3.608/1.829 ms. The dense 1,603-row Today view is
6.695/6.838 ms: unchanged SQL/cost path, not a universal speedup. Both filter
modes retain complete metadata, duplicate membership and independent window
order, read zero bodies and remain within existing page/cache budgets.

Two separate 30-second controller runs use 15,000 generated records, 40 sources,
24 recent/undated items and otherwise expired dates, sparse complete 131,072-
character readers, actual workers/imports/search/sips and paced raw keys/SGR.
Only the page method changes between exact saved prior/installed definitions.
Filter-key median/p95/max is 86.559/112.848/156.152 ms over 22 old samples and
67.259/100.890/141.339 ms over 24 new samples. Overall key-to-instrumented-draw
p95 is 109.934/106.895 ms. Different asynchronous action counts and background
scheduling preclude fixed-work or native latency claims; substantial tails remain.
Before/current execute 466/483 actions, 52/52 imports, 362/392 own-body checks
and 142/163 complete large-body checks. All reader jobs settle with zero
unreadable outcomes; workers close, full badge parity holds, and cleanup leaves
three descriptors, one thread and zero reported SQLite allocator bytes. No
process RSS command is retried. GridWindow/silent placement is not Ghostty
paint, actual video/audio, an all-day soak or a leak-freedom certification.

Replay the saved October 15 18:59-UTC public snapshot in an owned copy, at its
original comparison clock and a simulated later clock. All 446 sampled cold
pages match complete before/current metadata, member flags and independent
window identities/order. Two public pages exercise the new sparse path. No
publisher dates are edited: later time simply expires dated records normally.
Original JSON, IDs/order/flags/timestamps and source state remain exact;
navigation reads zero bodies. This is not fresh provider/continuity evidence.

All 128 affected cases pass on Python 3.14.8 and Python 3.12.14 with inherited
ResourceWarnings-as-errors, zero failures/errors/skips. The complete strict
run executes 1,784 tests in 108.53 seconds with one failure, zero errors/skips:
`test_headless_deadline_disconnects_http_and_preserves_last_good_cache` reports
that its owned HTTP request had not reached the fixture before the half-second
deadline. Its preceding partial/timed-out result assertion passes. Rerun only
that failed case: it passes unchanged in isolation (0.55 seconds), including
disconnect, cache/flag preservation and worker cleanup. Preserve both reports;
this is not a clean full-suite pass or a confirmed root cause. The headless
refresh path does not invoke page retrieval; its code/test and timeouts remain
unchanged. Keep the timing-sensitive fixture concern separate from this SQL fix.
Final source/evidence and whitespace checks pass, with the full-suite failure
explicitly recorded rather than hidden. All owned jobs end. Only `queue_store.py`,
`test_sparse_today.py` and this log change from the preceding phase; shared
configuration and other runtime code stay identical. The full goal remains
active, including native input/media, remaining cold-count/page tails, all-day
resources and sustained future model/financial coverage. No private state,
accounts, paid calls, services, commits or pushes change.

## Separate refresh startup and connected-request deadline evidence — October 15, 2026

The previous sparse-Today full run failed an HTTP-start assertion before its
half-second refresh deadline; the isolated case passed unchanged. A controlled
test-only .75-second helper bootstrap delay reproduces that exact assertion
failure in .54 seconds, with the partial/timed-out report and all owned workers
and helpers closed. This confirms the assertion is not a valid precondition
for the real end-to-end startup budget. Preserve that red report, rather than
changing the production timeout or relabeling the earlier full run as green.

- [x] Split the contracts. A bounded, dashboard-module-local clock starts the
  connected-request case's owner deadline only after its owned HTTP fixture
  signals readiness; HTTP/process clocks stay real. Test both normal startup
  and startup deliberately longer than the request deadline. A separate real-
  clock case with an unreleased, finite bootstrap gate covers cancellation
  before HTTP, including the possibility of cancellation before Popen.
- [x] Keep complete cached rows/flags, exact request/no-request expectations,
  disconnect, pre-cleanup worker closure, joined threads, reaped helper handles
  and closed pipes in the assertions. Always clean up on assertion failure.
  Unit-check the fixture clock's bounded setup and module-local behavior.
- [x] Run strict focused, cross-runtime and complete verification; preserve
  actual reports and source hashes, including the prior failing evidence.
- [x] Confirm only the transport tests and this log changed in this phase;
  production clocks/timeouts, source behavior, configuration and state remain
  unchanged. This is test reliability, not a new runtime performance claim.

All 99 affected tests pass on Python 3.14.8 and 3.12.14, with inherited
ResourceWarnings-as-errors and zero skips. The two deadline cases pass three
repetitions (six test invocations, including both connected-startup variants
per repetition). All nine actually launched owned helpers exit with SIGKILL,
and their input/output/error pipes are closed. The complete strict suite passes
all 1,788 tests in 101.20 seconds, with zero failures/errors/skips. This is a
new successful full run; the prior failing full report and controlled red case
remain unchanged and explicitly recorded.

Evidence is in temporary `signal-dash-deadline-fixture.zbP2H2ga`:
`old-delayed-startup.json`, `old-delayed-cleanup.json`, `focused.json`,
`cross-runtime.json`, `repeated-pair.json`, `owned-handles.json`,
`full-strict.json` and `verified-final.json`. The final verifier ties all green
reports to the same source hashes and confirms that only
`test_source_transport.py` differs among all top-level Python/shared config
files from the controlled-red baseline. Tracked and changed untracked
whitespace checks report no errors. All owned jobs are terminal.

No production performance, native Ghostty pixels/gestures, public-feed
continuity, video/audio, process RSS or all-day leak-freedom claim follows from
this test repair. The full dashboard goal remains active. No private settings,
sources, accounts, paid calls, services, commits or pushes change.

## Keep warmed filter badges after read/save/hide — October 15, 2026

The previous phase repaired a deadline-test precondition and passed all 1,788
tests without changing runtime code. Current profiling identifies a different
interaction cost: an item flag write keeps the active mode's scoped delta but
discards the inactive, already-warm badge summary. The next filter toggle then
performs a full metadata recount, even when only one complete story changed.

- [x] Measure the complete read-plus-toggle sequence, not toggle time alone,
  using generated 5,000/15,000-row, 40-source archives with real filters,
  partial flags, duplicates, topic groups and metadata-only reads. The seven-
  sample baseline medians are 26.66/75.73 ms wall, including 24.05/72.85 ms
  for the toggle pair; each performs one full recount. Cold setup, independent
  parity checks and archive restoration are outside the measured operations.
- [x] Add a red semantic guard that rejects the old full recount after a flag
  change and a stale alternate Today cutoff. A deterministic native-work guard
  also rejects exact saved prior count/flag methods: 100 to 2,100 unrelated
  records grow 100-step SQLite callbacks from 278 to 5,019.
- [x] Capture before/after counts for both warmed modes over the complete
  affected story only. An unused mode is not warmed. Keep the same at-most-one
  inactive summary and its original cutoff; Today still rechecks when that
  mode becomes active. Publish only after both scoped counts succeed. Failed
  counts, stale generation/clock and unverified changes retain invalidation
  and full-recount recovery. No schema, worker, retained cache or budget is added.
- [x] Add focused contracts for all three flags in both modes, filtered/saved
  exceptions, complete duplicates and finance membership, original-body
  isolation, cold-mode cost, date/clock changes and before/after query failures.
- [x] Verify final quiet costs, finite controller behavior, public snapshot
  flag/count parity and bounded state. Distinguish owner-work measurements from
  native Ghostty input, process RSS and public-provider continuity.
- [x] Run final focused, cross-runtime and full strict checks and verify the
  exact source/config change boundary. Preserve failed controls and all reports.

Seven-sample installed quiet medians are 2.92/3.01 ms for the complete sequence,
versus 26.66/75.73 ms before; toggle pairs are .043/.046 ms versus 24.05/72.85 ms.
The flag write/snapshot/delta itself rises from 2.14/2.13 to 2.88/2.96 ms wall:
the additional complete scoped counts have a cost, not merely hidden work.
Both sizes retain full count parity, restore the original archive exactly and
load no bodies through BodyStore. An unused second mode still takes only the
original two scoped counts. No complete-story members or result items are capped.

Separate 30-second, 15,000-record/40-source controller runs use generated sparse
Today dates, complete sparse 131,072-character readers, real workers/imports/
search/sips and paced raw keys/SGR. The exact three saved count/flag methods are
the only before/after control. Over 24 filter keys each, median/p95/max changes
from 57.045/97.495/102.675 to 6.730/64.736/101.992 ms. Overall key-to-draw p95
does not improve (103.930/105.090 ms); substantial tails remain. Asynchronous
action counts differ (483/494), so this is not a fixed-work global speedup or
native terminal claim. Both finish 52 imports and 408 own-body checks, with
177/178 complete large-body checks, zero unreadable outcomes and all reader
jobs settled. All workers close, full badge parity holds, sampled body/page/
image caches stay within their existing budgets, and final cleanup reports
three descriptors, one thread and zero SQLite allocator bytes. RSS sampling
remains disabled; no denied process or native-terminal probe is retried.

Replay 37 saved public sources at the original and a simulated later clock,
in separate owned copies. Each policy executes 55 read/save/hide actions and
990 sampled pages across both modes; complete metadata, duplicate membership,
flags, labels and counts match exactly. The initial old-policy replay's whole-
archive preservation check correctly catches the snapshot's normal legacy
projection repair (2,564 queue_version and 229 queue_story values), not changed
original content/flags or source state. Preserve that first owned copy. Stage
the identical derived repair once before both policies, then require exact
whole-archive restoration and unchanged read-only original after replay.
No BodyStore body is read. This is saved-data behavior, not new live fetching
or proof of future major-update coverage.

All 168 affected tests pass on Python 3.14.8 and 3.12.14. The complete strict
suite passes all 1,798 tests in 103.11 seconds with inherited ResourceWarnings-
as-errors, zero failures/errors/skips. The final-source old-method mutation
still fails the deterministic native-work guard as intended. Source-hash and
AST checks restrict executable changes to QueueStore's count/flag methods,
one optional FlagSnapshot field, the renamed existing contract and the ten
new flag/filter tests. All unrelated runtime code and shared configuration
stay identical; tracked/changed-untracked whitespace checks pass.

Evidence: temporary `signal-dash-flag-counts.qz9M7DvW` contains the exact saved
`queue_store.before.py`, `before.json`, `after.json`, semantic `red.json`,
`old-work-guard-final.json`, both controller reports, `public-replay.json`,
`focused-final.json`, `cross-runtime.json`, `full-strict.json` and
`verified-final.json`, plus finite replay/control scripts. All owned jobs end.
No private source/configuration or account, polling/filter policy, original
item identity/content, media/input/theme/layout, dependency, service, commit or
push changes. The full goal remains active, including remaining key tails,
native input/media, all-day resources and sustained model/financial coverage.

Next measured interaction target: the installed controller's worst key is `j`
in Unread, 245.593 ms. It calls queue_page 44 times (216.099 ms inclusive wall,
212.122 ms owner CPU); the simultaneous source commit costs 19.384 ms. These
are nested attributed costs, not additive independent totals. Investigate that
repeated page traversal before claiming the general navigation tails resolved.

## Avoid a redundant Unread reload before a ready refresh — October 15, 2026

The preceding flag/filter phase is verified progress: 1,798 full tests pass
and filter responsiveness improves, but the broader navigation tail remains.
Attribute real page misses/stages in another finite generated controller run.
The 44 queue_page calls in a slow turn are mostly cache hits, not 44 queries.
One or two first-page misses spend about 100 ms owner CPU each selecting keys;
metadata loading is about 3 ms and page accounting about 2 ms. Preserve this
distinction and the remaining SQL issue rather than claiming all paging fixed.

- [x] Compare indexed, inner-join, shared-scope and window variants against a
  complete window oracle on the exact owned generated archive. Shared scans
  help tied dates but replace cheap ordered-prefix behavior with full work.
  Planner-statistics and scalar-lookup variants do not improve the case; stats
  writes stay in owned copies and none of these experiments ships.
- [x] Reproduce a separate avoidable miss deterministically through the actual
  input/draw loop: after auto-read invalidates Unread, a ready source refresh
  reloads the page merely to bookmark the requested next item, then invalidates
  it again. The corrected ready fixture reaches the intended assertion and
  records one pre-commit key request where the new contract requires zero.
  Initial harness focus/End-key assumptions were corrected to actual Right/G
  controls before treating any failure as app evidence.
- [x] Add a no-query peek for fresh, already-decoded metadata. Capture only an
  already-cached destination during a successful auto-read, keep it for one
  turn keyed by source/adjusted index, and use normal current membership/ordinal
  restoration after refresh. Clear the transient reference every turn. Cold
  pages keep the existing path; no speculative page/body load, new persistent
  cache, budget, SQL key-plan, flag policy or input mapping is added.
- [x] Verify keyboard, click, wheel, backward and unchanged refresh behavior,
  later-hide bookmark lifetime, cold-cache fallback and edited-note identity
  versus an unchanged old peer. Keep original/current complete own bodies,
  read/save/hide semantics, reopened notes and worker cleanup in the assertions.
- [x] Measure matched whole navigation turns and finite controller behavior;
  keep the unresolved SQL key-selection cost and native/RSS limits explicit.
- [x] Run final focused/cross-runtime/full strict checks and source/AST bounds.
  Preserve controlled failures and intermediate fixture corrections.

Seven shuffled before/after pairs over fresh generated 15,000-record/40-source
caches measure the entire controlled key-to-readable turn, not just SQL. Median
wall time changes from 121.732 to 81.952 ms; owner CPU from 119.151 to 80.223 ms.
Every old-loop case makes one pre-commit and one post-commit key query; every
installed case makes zero and one. Each checks the requested destination's
complete current body, untouched read state, count parity and worker cleanup.
The source response is gated to the keypress; this is not public-network timing.

Separate 30-second generated controller runs retain real workers, search,
imports, sips, paced raw keys/SGR and complete sparse 131,072-character readers,
with GridWindow/silent raster placement. Of 12 Unread j turns in each run,
one has a ready refresh: its pre-commit miss changes from one to zero. Ordinary
Unread median does not improve (107.183/107.640 ms), and its p95/max changes
from 247.519 to 218.004 ms. The installed run still has a 244.087 ms click;
its single required post-commit page load takes 197.537 ms wall/130.532 ms owner
CPU. Key-selection SQL remains the next issue, not a solved general input tail.
Asynchronous action totals differ (494/492), so the controller is not a fixed-
work global speedup comparison. Both finish 52 imports and settle all reader
jobs, with 413/408 own-body and 182/178 complete large-body checks, zero
unreadable outcomes, full count parity and closed workers. Sampled caches stay
within existing budgets. Final cleanup is three descriptors, one thread and
zero SQLite allocator bytes. RSS sampling stays disabled; no denied native or
process probe is retried. These finite runs do not establish all-day behavior.

All 125 affected tests pass on both Python 3.14.8 and 3.12.14. The full strict
suite passes all 1,810 tests in 111.016 seconds with inherited ResourceWarnings
as errors and zero failures/errors/skips. The exact final keyboard contract
fails against the saved old UI loop (one pre-commit query versus required zero).
Source hashes tie every final report to the same Python/shared configuration.
AST checks limit runtime changes to the UI loop and the new QueueRows cache
peek; all other runtime code, tests and shared config match the preceding
1,798-test baseline except the 12 new navigation/cache-peek tests. Tracked and
changed-untracked whitespace checks pass.

Evidence: temporary `signal-dash-unread-turn.2h8uHs70` retains exact saved
`dashboard.before.py`/`queue_store.before.py`, rejected key/statistics/lookup
experiments, initial fixture corrections, genuine `red-navigation-ready.json`,
`old-loop-guard.json`, `navigation-costs-final.json`, both `attribution-*.json`,
`focused-final.json`, `cross-runtime.json`, `full-strict.json` and
`verified-final.json`, plus finite control/verification scripts. All jobs end.
No private source/config/account, provider/polling/filter policy, media/theme/
layout/input mapping, dependency, service, commit or push changes. The full
goal stays active: ordinary paging tails, native Ghostty/video/audio/FPS,
all-day resources and sustained release/financial coverage remain unverified.

## Reuse a proven Unread prefix after automatic reads — October 15, 2026

The preceding phase passes 1,810 tests and removes the refresh-time duplicate
reload, but ordinary Unread steps still spend about 108 ms rebuilding keys.
Test retaining already-decoded first-page rows only when a complete scoped
count proves that exactly one story has left that unread view. A shortened
prefix must never masquerade as a complete page or supply shifted cursors.

- [x] Confirm the current source/config hashes match the preceding strict
  suite, preserve the exact baseline, and inspect actual invalidation/paging
  contracts before editing runtime code. The preceding turn was progress.
- [x] Add a failing no-query navigation contract and cover partial duplicates,
  update-view scopes, full-page/tail reads, cursor boundaries, selection hints,
  content/flag invalidations, complete bodies and existing resource budgets.
- [x] Implement bounded prefix reuse without caching stale membership or
  changing SQL, read policy, input mapping, source configuration or budgets.
- [x] Measure paired complete navigation sequences and finite real-worker
  controller behavior. Keep remaining cold-page and native/resource limits.
- [x] Run focused, cross-runtime and full strict checks; verify source bounds,
  count/content parity and cleanup; preserve controlled failures and evidence.

The new contract first fails all six scope/mode cases against the saved
implementation, then passes with prefix reuse. Complete scoped counts must
prove a single story goes from present/unread to absent before its first-page
prefix survives. Partial duplicate reads still rebuild the affected view and
choose its remaining eligible publisher. Shortened prefixes carry no cursor;
ordinary indexes may use their fresh metadata, but direct page requests and
indexes beyond the prefix reload a complete page. Cold selection hints use the
existing ordinal query. Existing LRU/byte limits, media choices and complete
duplicate groups stay intact. Save/hide, content, policy and visibility changes
retain their normal invalidation paths. No SQL plan, persistent cache or schema
is added. The filtered-peer fixture initially assumed position zero after a
refresh; correct it to target the actual normalized title before treating its
missing row as app evidence. The standalone input probe initially omitted the
required Health view; use the same complete virtual-view setup as the app.

The new `benchmarks/unread_prefix.py` runs actual input/draw and real reader
workers, with an idle source worker and generated owned caches. Seven shuffled
before/after pairs at each size execute 12 identical Unread navigation steps,
wait for each selected own body and require exact final archive/flags/count
hashes and worker cleanup. Median input-to-readable times change from 27.591
to 3.252 ms at 5,000 records, and 81.138 to 3.265 ms at 15,000 records, both
with 40 sources. Owner CPU changes from 27.466/80.673 to 3.226/3.239 ms.
The saved policy rebuilds 12 pages per case; the installed policy rebuilds
none and decodes no additional metadata during those steps. This is a fixed
warm navigation sequence, not cold-source, native-terminal or video timing.

A separate matched 80-step pair crosses real page refills in the generated
180x40 GridWindow. Average input-to-readable time changes from 81.387 to
5.316 ms, p95 from 83.481 to 9.972 ms. The installed maximum is still
83.084 ms at a refill; this does not eliminate every pause. Page rebuilds
change from 80 to two and metadata decodes from 15,360 to 384, with identical
final archive/flags/counts and complete selected own bodies on every step.
This is one finite long pair, not seven-pair or all-day evidence. Reproduce
installed behavior from the repository directory with
`python3 benchmarks/unread_prefix.py --records 15000 --sources 40 --steps 80`.
The probe uses owned generated data and an idle source worker, not accounts.

Separate 45-second generated 15,000-record/40-source controller runs retain
real workers, imports, search, sips and sparse 131,072-character readers with
paced raw keys/SGR, 180x40 GridWindow and silent raster placement. Over 19
Unread j events each, median key-to-draw work changes from 104.697 to 5.792
ms. Its p95/max does not improve (179.277/180.592 ms); refresh/cold-page tails
remain. The measured 38 Unread clicks each do not improve (99.927/101.169 ms
median). Overall key p95 is 102.310/83.589 ms, with different asynchronous
action totals (750/769),
so do not present that as a fixed-work global speedup. The installed worst
turn is a source-pane click back to Unread, 196.791 ms: one page request costs
113.099 ms, while source snapshot/commit/delta contribute 40.704/20.565/1.843
ms of inclusive work. These nested values are not additive independent costs.
Both runs finish 59 imports, settle all reader jobs and close workers, with
615/630 own-body and 257/267 complete large-body checks, zero unreadable
outcomes and full count parity. Sampled caches stay within existing budgets;
cleanup reports three descriptors, one thread and zero SQLite allocator bytes.
RSS probes stay disabled and no denied native/process probe is retried.

Saved public-feed replay uses separate owned copies of 37 sources at the
original and a simulated later clock. Each policy performs 55 read/save/hide
actions and 1,155 complete-field page/prefix comparisons across both filter
modes. Metadata, duplicate members, flags, labels and counts match exactly;
original content/flags/source state are restored exactly. Normal legacy
queue_version/queue_story repair is staged identically before the comparison,
not written to the original snapshot. No BodyStore body is loaded. This is
saved-data parity, not new fetching or future-provider coverage.

All 188 affected tests pass on Python 3.14.8 and 3.12.14. The first complete
suite exposes one stale mutation hook: it clears caches inside QueueStore.page,
but the new warm item fast path bypasses that method. Preserve the failure;
move only the test mutation to QueueRows.__getitem__ and reset its page bytes/
edges too. The probe again rejects deliberately repeated cold-page reads even
when cells still match. The full suite then passes all 1,831 tests in 102.193
seconds with inherited ResourceWarnings as errors and zero failures/errors/
skips. Repeat final timing, saved-data and old-method controls against the
repaired test tree; all final source/benchmark fences match current files.

AST/hash checks restrict runtime edits to six QueueStore/QueueRows methods;
SQL/key plans, source configuration and all other runtime code match the prior
1,810-test baseline. Test changes are the 21 new prefix tests, updated no-query
expectations in two input helpers and the repaired cold-page mutation hook.
Tracked and changed-untracked whitespace checks pass. The new benchmark is a
standalone local verification tool, not an application dependency or service.

Evidence: temporary `signal-dash-unread-prefix.gdQVZrJJ` retains the saved
`queue_store.before.py` and three original test files, `red.json`, initial
fixture/probe corrections, `full-first.json`, `cold-page-guard.json`, all
intermediate reports and final `*-current.json` timing/controller/public/test/
old-method reports, plus `verified-final.json` and finite control scripts.
All owned jobs end. No private configuration/account, provider/polling/filter
policy, original source data/flags, layout/theme/input mapping, media pipeline,
dependency, service, commit or push changes. The full goal remains active.
Next measured target is cold switching back to Unread, including its roughly
100 ms page-key query and concurrent source work. Native Ghostty, actual
image/video/audio/FPS, process RSS, all-day resources and sustained future
release/financial coverage remain unverified; finite cache bounds are not a
general memory-leak proof.

## Index the cold page's configured-source lookups — October 15, 2026

The preceding phase is verified progress: 1,831 tests pass, and the generated
80-post input sequence requires two page reloads instead of 80. Cold switches
back to Unread still spend about 100 ms in page selection. Confirm current
Python/shared-config hashes against that exact baseline before experiments.

- [x] Preserve the exact queue baseline and compare query variants on owned
  copies of saved generated data, with an independent full-window oracle.
  Reject CASE/JSON rank lookup and packed-order variants that get slower.
  Mere sorting/distinct/group fences do not remove the repeated source scans.
- [x] Inspect SQLite's documented affinity/index behavior and actual query
  plans. A typed materialized source projection enables automatic lookups for
  both the candidate and predecessor joins. Preserve date-index early exit.
- [x] Add a failing native-work guard and source/type/cursor parity cases;
  keep complete keys, duplicate members, flags, labels, counts and bodies.
- [x] Implement only the proven page-source projection, preserving ordinary
  counts/member/search queries, nonstandard caller semantics and all budgets.
- [x] Measure cold query and controller behavior, replay saved public data,
  run focused/cross-runtime/full strict checks and verify the source boundary.

The deterministic 4,000-record/40-source guard first fails against the saved
constructor at 1,534,000 approximate VM steps for one tied-date page, despite
correct keys. It must finish below one million steps without reading original
article JSON or decoding members. The installed projection passes, as do
source-scalar privacy, Unicode/NUL/numeric-looking/punctuation IDs, independent
scopes on a shared connection, signed-int64 ranks, reverse/forward/offset
cursors, disabled-automatic-index parity and empty/reordered/subset cases.
Nonstandard scalar policies preserve their original VALUES bindings, including
overflow behavior, instead of being silently coerced through JSON.

Only the indexed Unread/Today page-source branch changes. It materializes the
five source scalars once and declares source IDs as TEXT; date/story scans,
full predecessor scope, key packing, complete member/body loading, ordinary
count/search/member SQL and their original arguments stay unchanged. It adds
no durable schema, revision writes, cache, source limit or dependency.
SQLite documents [CAST expression affinity](https://sqlite.org/datatype3.html#affinity_of_expressions)
and [statement-local automatic indexes](https://sqlite.org/optoverview.html#automatic_query_time_indexes).
On the owned generated workload, EXPLAIN changes from scanning configuration
rows to automatic covering-index lookups on both page joins; this is observed
plan evidence, not a promise that every SQLite build chooses the same plan.

Seven shuffled before/after key-only pairs use a 15,000-record/40-source owned
in-memory copy of saved generated data. Each result matches complete independent
window ranking. Tied-date Unread first/forward/reverse medians change from
55.248/54.734/20.832 to 23.800/24.452/5.311 ms. Distinct-date medians change
from 1.114/1.176/1.189 to .760/.826/.800 ms; ordered-prefix early exit remains.
Deep offsets are unchanged (about 26–28 ms for Unread and 63 ms for dense
Today). Sparse Today direct key work also remains around 7 ms; the app's
separate sparse-ID path is not measured by this direct-query case. No body
or metadata member is loaded. These are key timings with warm SQLite pages,
not cold disk or native-terminal input. The distinct-date variant changes
only owned derived fields, never the read-only original snapshot.

All 270 affected tests pass on Python 3.14.8 and 3.12.14. The complete strict
suite passes all 1,840 tests in 102.983 seconds with inherited ResourceWarnings
as errors and zero failures/errors/skips. The final-source saved-constructor
control still fails the native-work guard at 1,534,000 steps. Saved-data replay
matches across 37 public sources: each policy runs 55 read/save/hide actions
and 1,155 complete-field page/prefix checks at two clocks and both modes,
with exact metadata/member/flag/label/count parity, zero BodyStore body loads,
whole owned-archive restoration and the read-only original unchanged. Normal
legacy projection repair is staged identically in the owned copies only.

Separate 45-second generated 15,000-record/40-source controller runs use real
workers, imports, search, sips, sparse 131,072-character readers and paced raw
keys/SGR with 180x40 GridWindow/silent raster placement. Unread click median/
p95/max changes from 101.383/169.083/195.650 to 70.732/121.942/161.516 ms.
Keyboard median stays about six milliseconds (5.722/5.974 ms), not another
keyboard speedup. Unread key samples differ (19/20), click samples differ
(38/40), and total asynchronous actions differ (767/779). Overall key p95
changes from 83.464 to 72.077 ms; this is not a fixed-work global speedup.
Both complete 59 imports, settle all reader jobs and close workers, with
628/640 own-body and 265/273 complete large-body checks, zero unreadable
outcomes and full count parity. Sampled caches stay within existing budgets;
cleanup reports three descriptors, one thread and zero SQLite allocator bytes.
RSS remains disabled; no denied process/native-terminal probe is retried.

The installed worst turn remains a source-pane click to Unread: 161.516 ms,
including one 74.687 ms page request, 44.443 ms source-count snapshot,
25.648 ms source commit and 2.329 ms count delta. These are inclusive nested
measurements, not additive independent costs. Cold item/member work and
foreground source snapshot/commit remain measured follow-up targets.

AST/hash checks limit executable edits to the indexed page-source branch of
the existing plan constructor, its two local-name substitutions and nine new
source-lookup tests. Normal base SQL/arguments and every other runtime/config
file remain identical to the 1,831-test baseline. All final tests, key queries,
controller runs, saved-public replay and old-plan control have current source
fences; tracked/changed-untracked whitespace checks pass.

Evidence: temporary `signal-dash-cold-keys.tFHxlu6i` retains the exact saved
`queue_store.before.py`, rejected `plans.json`/`native-plans.json` and affinity/
lookup experiments, `red.json`, `source-semantics.json`, `focused-final.json`,
`cross-runtime.json`, `full-strict.json`, `old-guard.json`, `key-costs.json`,
both controller reports, `public-replay.json`, `verified-final.json` and finite
control/verification scripts. All owned jobs end. No private config/account,
provider/polling/filter policy, original source data/flags, layout/theme/input
mapping, media pipeline, dependency, durable schema, service, commit or push
changes. Native Ghostty, actual image/video/audio/FPS, process RSS, all-day
resources and sustained future release/financial coverage remain unverified.
The full goal stays active; bounded finite checks are not a no-leak proof.

## Bound source-membership signature handoffs — October 15, 2026

The preceding phase is verified progress: 1,840 strict tests pass, cold page
lookups improve and mixed-workload clicks still have foreground refresh tails.
This phase targets the metadata-only membership checks, not providers, source
groups, cross-feed Finance rules, ordering semantics or the media pipeline.

- [x] Preserve the exact tested source baseline; measure quiet and busy owned
  signature workloads before changing runtime code.
- [x] Reject packing the independent order guard: it is slower in both cases.
  Narrow the candidate to ordinary membership projection types, with complete
  legacy streaming for oversized or unusual metadata.
- [x] Add a failing single-result/body-free guard, exact scalar/signature and
  fallback/cleanup checks; implement only the bounded membership transport.
- [x] Run focused, cross-runtime and full strict tests; compare final-source
  generated controllers, complete saved public data and resource cleanup.
- [x] Verify the source boundary and record measured gains, costs and limits.

The first general typed packet preserves native signatures but raises quiet
375-row membership medians from about 1.5–1.7 to 3.7–4.1 ms. Packing the
independent order guard also gets slower; reject that part. The installed
change packs only ordinary membership projection fields/flags into one native
result, guarded by a conservative one-MiB JSON payload estimate. It restores
REAL fields from precise decimal strings, preserves explicit native ID order,
and computes the same legacy digest. Oversized or nonstandard storage types
stream the complete original query, never truncate or coerce an archive.
The existing order guard, snapshot/count logic, prepared input, flags, source
groups and Finance headline rules remain unchanged. No persistent cache is
added; the payload budget is not a bound on total process memory.

The guard wraps a scalar subquery, not a directly evaluated aggregate. A
native test substitutes a failing JSON constructor and verifies that over-
budget input never constructs JSON at all. SQLite documents
[CASE short-circuit evaluation](https://sqlite.org/lang_expr.html#the_case_expression)
and its [floating-point formatting](https://sqlite.org/printf.html). Testing
Python 3.12.9/SQLite 3.47.1 finds 56 changed arbitrary doubles in a 256-value
format/parse probe; nine still compare equal after SQLite's own CAST, so a
native round-trip predicate would not be enough. The new fast path is
conservatively enabled only on SQLite 3.53.0+, whose
[release notes describe reworked floating-point conversions](https://sqlite.org/releaselog/3_53_0.html).
Older builds use the exact original stream without attempting a packet.
This adds no minimum SQLite requirement. The existing, unchanged page-key
packet has a similar extreme-value precision failure on SQLite 3.47.1;
record it as a separate follow-up rather than silently broadening this patch.

Thirteen new tests cover one-result/body-free native reads, the complete
503-record source including retained history, empty sources, explicit order,
Unicode/NUL IDs, NULLs, large integers, adjacent timestamps and arbitrary
IEEE values, byte/type fallback, legacy digest parity across budget changes,
prepared ID/projection mismatches and duplicate IDs, old-SQLite compatibility,
cursor cleanup and failure propagation. The saved method fails the final
one-result guard for both prepared/unprepared calls. All 218 affected tests
pass on Python 3.14.8/SQLite 3.53.4 and Python 3.12.14/SQLite 3.53.1; the 13
new tests also pass on Python 3.12.9/SQLite 3.47.1 through the compatibility
path, with no skips. The first full sandbox run has 19 HTTP skips and its
temporary reporter cannot serialize those test objects. Correct the reporter
and rerun with owned loopback access: all 1,853 tests pass in 104.036 seconds,
zero failures/errors/skips, with inherited ResourceWarnings treated as errors.

Final-source quiet complete-import probes use five samples per mode, fixed
clocks, full new own bodies and preserved read/save/hide flags. At 5,000
records/eight sources (625 refreshed rows), combined before/after badge-check
medians rise from 8.371/8.032 to 16.290/14.472 ms for filtered-off/on modes.
At 15,000 records/40 sources (375 refreshed rows), they rise from 4.863/5.198
to 8.005/7.588 ms. This is an intentional tail-latency/CPU tradeoff, not a
quiet throughput improvement. Whole owned-archive and badge signatures match,
new full bodies are checked outside timings, and count-time BodyStore misses
and decoded queue rows stay zero. Source commit code is unchanged.

Separate 45-second generated 15,000-record/40-source controllers use real
workers, imports, search and sips with sparse Today dates, complete 131,072-
character readers, paced raw keys/SGR, 180x40 GridWindow and silent raster
placement. Membership-check wall p95/max fall from 46.858/64.887 to
10.162/14.705 ms. Median increases from 3.081 to 4.149 ms, and owner CPU
median increases from 2.440 to 3.858 ms. Whole source-snapshot p95/max fall
from 58.329/65.172 to 26.408/35.142 ms; its unchanged order guard still has
contention tails. Unread click median/p95/max change from 70.815/154.900/
221.388 to 71.093/125.065/156.648 ms, while keyboard median remains about
six milliseconds. Overall key p95 is essentially unchanged (71.851/72.050
ms). Before/after action counts differ (774/785), imports differ (59/60),
and membership samples differ (118/120): these finite asynchronous runs are
not matched fixed-work trials or a global input-speedup claim. The final
worst turn still includes an 81.439 ms page request and a 42.530 ms source
commit. Attribution is inclusive; do not sum nested timings.

Both controllers verify complete own bodies/end markers, exact aggregate
counts, settled reader jobs with zero unreadable outcomes and all sampled
cache entry/byte bounds. Final cleanup returns to one Python thread, three
descriptors and zero reported SQLite allocator bytes. Process RSS probes are
explicitly disabled; these finite observations are not a no-leak guarantee.
The rejected general packet has its own retained comparison report.

Saved-public replay compares all 37 sources' prepared/unprepared membership
signatures exactly. Each policy additionally runs 55 read/save/hide actions
and 1,155 complete-metadata page/prefix checks at two clocks and both modes,
with exact flags, membership, labels and badges, zero BodyStore body loads,
whole owned-archive restoration and the read-only original unchanged.
Preparation reads complete original public records outside the signature
checks; this replay is not a claim that no setup code reads article JSON.
Normal derived-projection upgrades are staged identically in owned copies.

Evidence: temporary `signal-dash-source-signatures.3Je3zout` retains the exact
`queue_store.before.py`, rejected/general and narrowed prototypes with quiet
reports, all three finite controller reports, `focused-compat.json`,
`cross-runtime-current.json`, `older-sqlite-current.json`, `full-strict.json`,
`old-guard.json`, `refresh-costs.json`, `public-replay.json`,
`verified-final.json` and control/verification scripts. AST/hash checks limit
executable edits to the new membership helper/budget/import, its existing
signature consumer and 13 new tests. Every other runtime/shared-config byte,
including all source groups and Finance matching rules, remains identical.
Whitespace checks pass and all owned jobs end. No private config/account,
provider/polling/filter policy, media/layout/input behavior, dependency,
durable schema, service, commit or push changes. Native Ghostty, actual
image/video/audio/FPS, process RSS, all-day resources and sustained future
release/financial coverage remain unverified. The full goal stays active.

## Preserve native key anchors on older SQLite — October 15, 2026

The preceding phase is verified progress: 1,853 strict tests pass and the
membership-check contention tail is lower. Its cross-runtime experiment also
finds a separate older-SQLite page-key precision error. Confirm the exact
baseline before changing that path; keep current-build batching unchanged.

- [x] Preserve exact runtime/test baselines and reproduce the original
  formatting/cursor problem with deterministic native-value regressions.
- [x] Use the complete native key result on older formatters; preserve SQL
  ordering, reverse boundaries, metadata-only reads, cleanup and budgets.
- [x] Check old/current SQLite builds, complete queue/body/flag semantics,
  current-build performance equivalence and the full strict suite.
- [x] Verify the narrow source boundary and record evidence and limits.

The first regression proves altered anchors but its date-aligned positions
still return all 128 posts. Strengthen the fixture with nonchronological
positions: the saved method on Python 3.12.9/SQLite 3.47.1 returns only 127
unique posts, omitting row 65 at the page boundary. The final-source saved-
method control fails on the ID sequence itself, before comparing floats.
The installed method retains all 128 IDs/anchors and the reverse boundary.
This is a deterministic generated case, not a reported loss of user data.

Only page-key transport selection changes: SQLite before 3.53.0 executes the
complete original key query once and returns its native ordered scalars.
It never formats REAL anchors through JSON/printf or first runs a discarded
packet query. Current builds keep the exact existing packet SQL, argument
bindings, byte/row guards, decode/sort and fallback cleanup. Native keys
remain bounded by the existing page query; oversized test queries retain
their complete legacy behavior. No new cache, schema, dependency, version
requirement or provider-specific rule is added.

Six new tests cover older/current version selection, one-fetch native
errors/cleanup, the missing-post forward/reverse regression, body-free reads,
reverse ordering and empty pages. Seven original packet-test contexts now
select the packet branch explicitly, independent of runtime version; their
other assertions/fixtures remain identical. The native IEEE test still uses
the actual build without a forced version. AST checks prove both boundaries.
All 183 affected tests pass without skips on Python 3.14.8/SQLite 3.53.4,
Python 3.12.14/SQLite 3.53.1 and Python 3.12.9/SQLite 3.47.1. All 1,859 full
strict tests pass in 103.463 seconds, zero failures/errors/skips, including
owned loopback fixtures and inherited ResourceWarnings treated as errors.

Final-source paired probes use complete owned copies of the saved generated
15,000-record/40-source archive. Six cases cover first/forward/reverse/deep
Unread keys, Today and a physical source. Seven shuffled pairs per case
match independent full-window ranking and exact scalar types; timed SQL is
denied access to original JSON/summaries, with zero BodyStore body loads and
decoded queue rows. The read-only original's file hash is unchanged.
The first probe's fixed deep-offset assumption is rejected because complete
deduplication leaves fewer than 4,096 winners; the final offset is 1,837,
derived from the complete oracle, without changing fixtures or content.

On the current build, before/after statements and arguments are byte-identical
and each case still makes one query. Quiet Unread first/forward/reverse
medians are 30.971/24.144/5.081 versus 30.496/24.343/5.043 ms; deep offsets
are 26.774/26.398 ms. This is preserved work, not a speedup claim. On SQLite
3.47.1, first/forward/reverse medians are 58.825/52.723/11.304 versus
57.701/53.242/10.819 ms; physical-source first keys change from 1.644 to
1.117 ms. These are quiet key-only measurements, not busy-parser or native
input latency; cross-build timings are not direct comparisons.

Evidence: temporary `signal-dash-key-precision.Re46aSUn` retains exact saved
runtime/test files, initial weak-fixture reports, final-source
`old-guard-current.json`/`cursor-loss-current.json`, the three focused
`*-current.json` results, `full-strict-current.json`, both final-source
`keys-*-current.json` reports, `verified-final.json` and finite scripts.
AST/hash/whitespace checks limit executable changes to the version selector,
seven original test contexts and six new regressions. All other runtime and
shared-config bytes remain identical to the 1,853-test baseline, including
source groups, Finance matching, flags and body/media/rendering logic.
All owned jobs end. No private configuration/account, service, commit or push
changes. Native Ghostty, actual images/video/audio/FPS, busy older-build
latency, process RSS, all-day resources and sustained future release/finance
coverage remain unverified. The broad goal stays active.

## Profile and reduce cold queue page work — October 15, 2026

The previous phase is verified progress: the older-build key regression is
fixed and all 1,859 strict tests pass. Cold queue switches still have a
measured page-loading tail. Revalidate that exact baseline before changes.

- [x] Preserve the exact baseline and isolate page-key, complete member-load,
  decode and accounting work in the generated real-worker controller.
- [x] Use the measured bottleneck to choose the simplest effective change;
  preserve every duplicate member, body, flag, filter, label and cache bound.
- [x] Prove the failure/work guard first, then verify final-source semantic,
  performance, cross-runtime and full strict checks without native claims.
- [x] Record the source boundary, rejected candidates, costs and remaining work.

The instrumented baseline identifies key selection, not member decoding, as
the bottleneck: key work reaches 66.069 ms p95 versus 3.223 ms for complete
metadata loading. Do not add another metadata-packing path. Widen the two
existing story/Unread indexes to cover the scalar fields those queries
already use, retaining their exact lookup prefixes and index count. Neither
the queue SQL/transport nor page/body caches change. Quiet variants reject
whole-prefix scans, which penalize distinct-date early exits; moving `read`
earlier in the story prefix gives no useful advantage over preserving it.

Recognize only exact historical dashboard-owned index shapes. Upgrade both
indexes atomically from derived columns, without reading original JSON or
summaries, reprojecting items, or changing any row. Unknown definitions are
still rejected; failure or interruption of the second upgrade rolls back
the first. Warm initialization does not rebuild indexes. This changes the
derived schema: older revisions with strict shape guards can reject these
wider indexes after a code downgrade. Keep the archive intact; a downgrade
may need rebuilding these two derived indexes to the old definitions.
No user/private database is opened or upgraded by this verification.

Nine new regressions cover covering plans, exact historical shapes, full
row/user-index preservation, body-free upgrades, repeat initialization and
atomic rejection/interruption. The final-source saved-schema control fails
the new covering-plan assertion as expected. Two existing migration fixtures
only gain keyword forwarding and literal historical narrow index shapes;
all their original assertions remain unchanged. The first full run exposed
an invented wide-v2 shape in the old fixture; repair the fixture rather than
accepting an index shape that was never released. All 228 affected tests
pass on Python 3.14.8/SQLite 3.53.4, Python 3.12.14/SQLite 3.53.1 and Python
3.12.9/SQLite 3.47.1. All 1,868 full strict tests pass in 104.388 seconds,
zero failures/errors/skips, with ResourceWarnings treated as errors.

Final-source key probes use owned copies of the generated 15,000-record,
40-source archive: 18 cases, seven shuffled before/after pairs each. Complete
independent ranking and native scalar types match, original file unchanged,
zero body loads/decoded queue rows. Tied-date first/forward Unread medians
fall from 30.428/27.976 to 16.346/16.490 ms; distinct-date first keys remain
under 1 ms. Other views/deep offsets show small mixed differences, not a
general speedup. The saved 37-source public replay matches complete metadata,
duplicate membership, flags, labels and counts through 55 actions and 1,155
page/prefix checks per policy, two clocks and both filter modes. Normal
derived-projection upgrades are staged identically on owned copies; all
original content/source state/flags are preserved, with no new fetching.

In the final-source 45-second real-worker controller, generated Unread
click-to-draw work changes from 70.321 to 24.119 ms median, 118.544 to
99.192 ms p95 and 163.010 to 115.972 ms maximum. Key-stage p95 falls from
66.069 to 27.671 ms. Both runs have 40 clicks, 20 Unread keyboard samples,
40 searches, 20 refreshes and 60 imports, full 131,072-character reader
fixtures, body ownership/end checks and count parity. Async action/job totals
differ slightly; these are finite instrumented GridWindow/silent-placement
results, not fixed-work causal estimates or native input/paint proof.
Some filter/refresh turns still exceed 100 ms. Caches stay within their
existing bounds, reader jobs settle, and cleanup returns to one Python
thread, three file descriptors and zero SQLite allocator bytes. Process
RSS collection remains disabled; this does not prove absence of leaks.

The cost is measured, not assumed free: generated file fixtures add 544,768
index bytes at 5,000 records and 1,630,208 bytes (1.55 MiB) at 15,000. The
one-time upgrade takes 22/66 ms; five warm opens have medians below 1 ms.
At 15,000 records the two refresh policies add about 2.6/4.1 ms to commit
medians, preserving full bodies, flags, badge signatures and archive rows.
Storage/write costs vary with metadata and workload; these are not total
disk-growth, all-day write-amplification or memory measurements.

Evidence: temporary `signal-dash-page-members.FHjtPpll` retains exact saved
source/test baselines, prototype/rejected probes, final-source
`old-guard-current.json`, three focused `*-current.json` results,
`full-strict-current.json`, `key-costs.json`, `resources.json`,
`attribution-after-current.json`, `public-replay.json`, `verified-final.json`
and scripts. AST/hash/whitespace checks limit executable edits to the two
index definitions, exact legacy-shape support, two fixture adaptations and
nine tests; all other Python/shared-config bytes, including source groups,
Finance rules, input, media and layout, match the 1,859-test baseline.
All owned jobs end. No account/private-config, service, commit or push
changes. Native Ghostty, actual images/video/audio/FPS, process RSS,
all-day resources and sustained future release/financial coverage remain
unverified. The broad goal stays active.

## Preserve badges across a filter-switch/refresh race — October 15, 2026

The preceding covering-index pass is verified progress: 1,868 strict tests
pass and generated Unread switches are faster. Remaining filter/refresh
turns still include cold recount and atomic commit work. Preserve that
baseline, then measure the commit stages before choosing another change.

- [x] Revalidate exact source hashes against the 1,868-test baseline and
  preserve runtime/test copies for comparison.
- [x] Attribute commit work over complete generated source refreshes; choose
  a change only if it removes measured work without weakening durability.
- [x] Add a regression/work guard and verify complete content, note reopening,
  read/save/hide state, migration/rollback safety and queue/badge semantics.
- [x] Check final-source performance, strict suites, source boundaries and
  resource tradeoffs; record limits without native/all-day claims.

The commit attribution does not find redundant metadata repair: six complete
375-row body refreshes spend about 13.7 ms in upsert and 0.22 ms checking
prepared metadata, with zero repair writes. Leave that writer/durability path
unchanged. Six full-count access-path prototypes retain exact badges; a wider
covering scan plus typed configuration lowers one generated median from
55.0 to 48.0 ms, but needs another index-shape migration. Do not ship that
modest gain or add another metadata cache.

Instead reproduce a lifecycle gap: selecting a previously cold filter mode
leaves the old mode's counts cached. If a body-only refresh arrives before
the new mode is counted, the old implementation treats all badges as cold
and discards the still-valid alternate. Returning to the old mode then
recounts the full archive. Allow the existing complete same-ID/projection/
flag guard to preserve that alternate without warming the new mode. Raw
source totals are mode/date independent and can support the existing
small-source cost guard. Keep each cached cutoff so Today rechecks before
publication. A wholly cold cache, unprepared input, dominant source,
metadata/membership change, publisher note that may reopen, stale snapshot
or failed guard retains the normal invalidation/recount path. No SQL, schema,
cache budget, filter rule, source policy, flag writer or input/layout changes.

Nine new tests cover both filter directions, actual skipped recount work,
changed/added/removed/empty membership, release-note reopening, stale Today
cutoffs, flag/clock changes, failure cleanup, reordered duplicate bodies,
metadata-only SQL authorization and existing cost fallbacks. An initial
fixture accidentally retained a renamed saved record, making the complete
source guard correctly reject it; keep the original title and change only
owned flags. The final-source saved-method control fails both directions on
that corrected complete-source fixture. All 280 affected tests pass on
Python 3.14.8/SQLite 3.53.4, Python 3.12.14/SQLite 3.53.1 and Python
3.12.9/SQLite 3.47.1. All 1,877 full strict tests pass in 104.204 seconds,
zero failures/errors/skips, ResourceWarnings treated as errors.

Final-source forced-cycle probes use generated owned file caches, both
directions and seven shuffled saved/current pairs per case. The complete
switch-to-cold/refresh/count/return cycle drops from 70.3/75.1 to 56.8/62.1
ms median at 5,000 records/eight sources, and from 160.4/166.0 to 95.0/103.2
ms at 15,000/40. Full recounts fall from two to one; returning to the warm
mode costs under 0.03 ms. The necessary first cold recount remains, and the
two membership checks add about 7.3 ms at 15,000 records (11.7 ms at 5,000
with larger individual sources). If the user never returns to the old mode,
those checks are an upfront cost, not a free improvement. These measure an
explicit interleaving over two mode transitions, not native key latency or
the frequency of that interleaving in ordinary use.

Complete badges match in every pair; original generated archives and flags
are unchanged, final saved/current archives match, and full updated body
end markers are checked outside timing. Badge cycles load no bodies or
decoded item pages. A second replay uses owned copies of the saved 37-source
public archive: Reddit, Techmeme and HN in both directions, 108 metadata-page
checks across nine views including AI/Finance. Counts, labels, complete
duplicate members, flags, body ownership/end markers and final archives
match; the read-only original stays unchanged. No new collection is made.

Evidence: temporary `signal-dash-commit-work.sPKQbJuZ` retains exact saved
baselines, initial attribution/rejected prototypes and diagnostic fixture
reports, final-source `old-guard-current.json`, the three focused results,
`full-strict-current.json`, `transition-costs.json`, `public-cycles.json`,
`verified-final.json` and scripts. AST/hash/whitespace checks limit runtime
edits to `source_snapshot` and `_counts_changed`, plus nine new tests.
All other Python/shared-config bytes and all existing tests match the
1,868-test baseline. Existing count storage remains one active dictionary
and at most one alternate; no new index, worker, service, dependency,
private-config/account change, commit or push. All owned jobs end. Native
Ghostty, busy-parser timing, actual images/video/audio/FPS, process RSS,
all-day resources and sustained future release/financial coverage remain
unverified. The broad goal stays active.

## Restore Claude platform release-feed coverage — October 15, 2026

The preceding filter/refresh pass is verified progress (1,877 strict tests).
Check actual current public sources before adding providers or assuming old
publication dates mean a broken parser.

- [x] Revalidate the exact baseline and collect all 41 shared public sources
  except Oracle into an owned disposable cache, without private inputs/media.
- [x] Identify a real coverage failure against the captured official response:
  Claude's newest dated release permalink includes a numeric collision suffix.
- [x] Preserve the actual official dated permalink while keeping strict link,
  date, body, completeness, identity and last-good-cache checks.
- [x] Verify regressions, validator refresh, complete saved/live round trips,
  strict suites and source boundaries; record remaining coverage limits.

The production-scheduler audit checks all 41 public defaults except the
user-excluded Oracle, including four previously uncollected API/model sources.
It takes 11.214 seconds, receives 7,289,172 decoded metadata bytes and closes
its workers. Forty sources parse and commit; Claude fails with “lacks its
official dated permalink.” Older Kimi/MiniMax research dates agree with their
official indexes, rather than demonstrating a parser failure. No private
cache/config, Gmail, SEC contact, linked article, image/video, account or paid
API request is used in this collection.

The actual Claude feed has 154 sections. Its newest October 15 permalink
ends in `#october-15-2026-5`; constructing an unsuffixed URL from the title
rejects the entire archive. Preserve the supplied RSS link and matching GUID,
allowing only the exact validated date prefix plus an optional positive
decimal collision suffix within the existing section-ID length bound. Keep
the exact official page, matching dates, required fields, duplicate-link
checks, inert body parser, complete-note fingerprint and archive limits.
Unsuffixed/ordinal links retain their identities; same-day distinct section
IDs stay distinct. Do not hard-code the current date or collapse suffixes.
Change only Claude's parser identity from 1 to 2 so an enabled source makes
a fresh snapshot on restart without invalidating other feeds' validators.

Eight new regressions cover supplied suffix/ordinal links, body isolation,
same-day sections/duplicate rejection, wrong days/hosts/queries/identifiers,
complete output beyond the generic index limit, edited-note reopening with
saved/hidden preservation and stale-read rejection, one-source validator
invalidation and last-good-cache preservation. All 288 affected tests pass
on Python 3.14.8/SQLite 3.53.4, Python 3.12.14/SQLite 3.53.1 and Python
3.12.9/SQLite 3.47.1. All 1,885 full strict tests pass in 104.268 seconds,
zero failures/errors/skips, ResourceWarnings treated as errors.

The saved parser rejects the actual captured RSS. The fixed parser returns
all 154 publisher links, IDs and days. A links-only normalized control
demonstrates unchanged body/date/fingerprint output; it is not a claim that
the old parser accepted the real feed. The other 40 sources' complete parsed
item dictionaries remain byte-equivalent to the initial audit, and every
source round-trips its full count through an owned cache. Captured responses
and the original audit cache remain unchanged.

A separate fresh post-fix production-worker request fetches the official
Claude RSS once (217,497 decoded bytes) and commits all 154 sections. Every
reader body, ID/date and source/AI-update badge matches that fresh snapshot.
A simulated check one second later is not due: no worker/request or item/
source-state write occurs. The audit helper initially assumed nested count
report fields; correct it to the existing flat `not_due` field, then rerun
only that failed helper. No runtime/report schema changes are made.

Evidence: temporary `signal-dash-coverage-latest.NindcGuq` retains exact saved
runtime/README baselines, all 41 public response files and `collection.json`,
initial regression failures, three focused results, `full-strict-current.json`,
`replay.json`, `live-claude.json`, `after-audit.json`, `verified-final.json` and
scripts. AST/hash checks restrict executable edits to Claude permalink
validation, its one parser-version value and eight new tests. All other
provider/date/body/limit logic, existing tests and shared configuration match
the 1,877-test baseline. Whitespace checks pass and every owned job ends.

A separate read-only configuration comparison finds Claude Platform Updates,
Cohere API Updates, MiniMax Model Updates and Alibaba Model Availability
missing from the private config; Oracle is also absent intentionally. Ask once
for approval to enable the four free 15-minute/open-app sources, preserving
existing settings and leaving Oracle disabled. Approval is pending; do not
activate private sources implicitly or repeat the question without a reason.
No private config/cache/account, service, dependency, commit or push changes.
Live HTTP/parser/cache behavior is verified for these finite snapshots, not
native terminal rendering, private-source activation, actual media/FPS,
process RSS, all-day resources or uninterrupted future release/financial
coverage. The full goal stays active.

## Refresh the curated Simon workflow topic — October 15, 2026

The preceding release-feed repair is verified progress (1,885 strict tests).
The four missing official model feeds still await private-enable approval;
do not repeat that request or modify private settings implicitly.

- [x] Revalidate the exact baseline and compare four current publisher Atom
  windows using production workers and owned caches only.
- [x] Choose a publisher-curated professional workflow topic, not the broad
  personal feed, an AI classifier or an extra parallel source.
- [x] Change only the shared default endpoint; keep its source ID/cadence,
  legacy private endpoint/topic and explicit overrides unchanged.
- [x] Verify complete text, canonical overlap IDs, flags/history, HTTP
  revalidation, source audit semantics and strict regression suites.
- [x] Record live evidence, narrow source boundaries and private-enable limits.

The four finite publisher windows returned 30 items each, with 696,369 decoded
bytes across four requests. The professional `agentic-engineering` tag included
four newer workflow examples absent from the supplied `ai-assisted-programming`
window and seven overlapping canonical URLs with stable dashboard item IDs.
Keep one publisher-curated feed rather than adding the broader `coding-agents`
tag, personal everything feed, an extra union feed or automated ranking. This
comparison does not establish exhaustive coverage or future publication cadence.

Only the shared Simon endpoint changes: the same `simon-workflows` ID, title,
Workflows & ideas topic and 30-minute/open-app cadence remain; the catalog still
has 42 sources. Exact legacy-identity compatibility preserves inferred grouping
for the old official endpoint without retargeting it or hiding the URL override
from source audits. Explicit empty/custom groups and other identity overrides
remain authoritative. A read-only comparison of the actual private definitions
finds every resolved source field/topic equal before and after; private file
bytes are unchanged. The Simon private-URL migration and four official-source
activation questions are pending separately; neither is applied implicitly.

Seven new regression tests pass. All 254 focused cases pass on Python/SQLite
3.14.8/3.53.4, 3.12.14/3.53.1 and 3.12.9/3.47.1. The complete strict suite passes
1,892 tests in 104.200 seconds, with zero failures, errors or skips. Initial
diagnostics named a nonexistent test module and omitted the startup grouping
stage in an audit helper; those invocation/helper mistakes were corrected and
the affected checks rerun, without changing product behavior or existing tests.

A captured old/new-feed transition retains all 53 archive rows: seven shared
IDs, 23 retained old-only items and 23 new unread items. All existing
read/save/hide flags, complete own bodies and retained history remain exact;
six views and their badges agree with the independent membership oracle in both
filter modes. Normal history-retention rules still apply. A fresh production
worker fetch of the final shared default takes one request, returning 30 complete
publisher entries and 225,871 decoded bytes. Every reader body/date/link and
publisher tag matches the supplied Atom data. An immediate simulated recheck
does not fetch or write. These are decoded sizes, not network-transfer totals.

Evidence: temporary `signal-dash-workflow-sources.gf88YIIA` contains the four
publisher captures, `comparison.json`, `transition.json`, `live-shared.json`,
`after-audit.json`, strict test reports and `verified-final.json`. Final source
hashes permit only `dashboard.toml`, `source_groups.py` and the new
`test_workflow_source.py` relative to the 1,885-test baseline. All owned jobs
ended, workers closed and tracked/untracked whitespace checks pass. No private
config/cache/account, schema, media transport, fetch schedule, service,
dependency, commit or push changes. No native Ghostty/media/FPS, process RSS,
all-day resource, full publisher archive or future coverage proof is claimed.
Keep the broader goal active.

## Cross-feed Finance approval revalidation — October 16, 2026

- [x] Confirm the selected labeled cross-feed behavior is already implemented;
  do not duplicate rules, add another queue or rewrite private settings.
- [x] Recheck AI-lab-only headline scope, original source/topic provenance,
  view-local labels, technical false-positive exclusions, lazy own bodies,
  scoped duplicates, read/save/hide and auto-read behavior.
- [x] Run 100 targeted tests on Python 3.14 with ResourceWarning treated as an
  error: all pass, with no skips. These cover financial signals, currency/credit/
  investment refinements, update queues, flag counts, reader headers and topic
  grouping. No runtime code changes are needed for this confirmation.

Finance updates retains unread Business & finance items and adds labeled
headline matches from AI labs & APIs. Original source groups and stored item
state do not change merely by matching. Existing source filters, duplicate
eligibility and auto-read rules remain in force. Matching adds no HTTP/API call,
worker, schema, persisted classification or body scan. Rules can miss headlines
or match discussions/denials; a label is not verified financial-event evidence.
The owned-curses fixtures verify navigation and distinct supplied bodies, not
native Ghostty interaction or completeness of live financial coverage.

## Reuse ordered paging for AI and Finance updates — October 16, 2026

The previous goal turn completed the Simon-source evidence audit and reconfirmed
the approved Finance behavior with 100 targeted tests. The exact current
1,892-test source baseline is preserved. Separate private-source approvals are
still pending; native Ghostty and process-RSS probes remain outside this phase.

- [x] Profile current cold navigation and compare update-queue access paths
  before selecting a change. Use generated owned archives only.
- [x] Add failing semantic/work regressions, then reuse the existing Unread
  ordered candidate and complete-story predecessor path for update queues.
- [x] Preserve counts, complete/deep/targeted queries, source filters, duplicate
  eligibility, own bodies, read/save/hide and all existing cache bounds.
- [x] Verify final-source timings, strict suites, source boundaries and limits;
  record small-scope tradeoffs without native input/paint or all-day claims.

Initial current-build attribution finds SQLite, not text drawing, dominates
cold recount/selection work. A finite 66-case prototype compares complete
ranked-key results and first/forward/reverse/deep-offset windows on 5,000 and
15,000 generated rows, including actual cross-feed headline matches, one-lab
and sparse old-lab scopes. At 15,000 dense rows, first-page key medians change
from 21.84 to 2.97 ms for AI updates and 34.23 to 4.97 ms for Finance updates.
Keep the ordinary deep-prefix path; expanding its old Unread-only join rewrite
unnecessarily changes Finance offset costs. One-lab/small scopes can pay about
one extra millisecond for the ordered path; this is not a universal speedup.
No runtime change is accepted based on these prototype timings alone.

The accepted runtime change contains only two access-path predicates: AI and
Finance update pages reuse Unread's ordered read=0 candidates and separate
complete-story predecessor lookup; the old full-prefix join rewrite remains
limited to Unread/Today. Both candidate scopes retain the original topic,
headline, saved-exception and filter conditions. Counts, original query bases,
full keys, identity-targeted queries and deep offsets are unchanged. No schema,
index, body transport, cache budget, worker, dependency, source policy or UI
control changes are needed.

Eight new tests cover complete forward/reverse/offset windows, source-order
subsets, both filter modes, empty scopes, body-free covering plans, duplicate
eligibility, labels, flags/refresh and original-body ownership. Two work/plan
guards fail on the exact saved policy; the old dense-prefix test evaluates the
filter 4,000 times instead of staying below its 500-call budget. Final-source
controls preserve the same assertions. An initial control missed the test's
filter hook across the saved module boundary; delegate that unchanged builder
to the current instrumentation and confirm the real 4,000-call failure, rather
than treating a zero-counter instrumentation failure as evidence. All 301
affected tests pass on Python/SQLite 3.14.8/3.53.4, 3.12.14/3.53.1 and
3.12.9/3.47.1. The complete strict suite passes 1,900 tests in 106.605 seconds,
zero failures/errors/skips, with ResourceWarnings treated as errors.

Final-source measurements use 88 generated cases with seven shuffled
saved/current pairs each. They use complete supplied content and real metadata
page loading, not just raw selector SQL. Cold badge counts and setup are outside
page timings; timed metadata work is forbidden from reading original bodies.
On 15,000 varied-timestamp records across 28 sources, complete first pages fall
from 10.460 to 3.129 ms for AI updates and 30.379 to 5.656 ms for Finance updates.
Forward pages change from 10.191/29.130 to 2.960/5.092 ms; reverse pages from
9.397/28.044 to 3.014/5.129 ms. Deep offsets retain the same SQL and similar costs.
Full independently ranked metadata, labels, duplicate members, complete sampled
bodies and archive rows match in every case; existing page budgets are enforced.

Keep the adverse cases visible: with every timestamp tied, the 15,000-record
Finance first page changes from 31.504 to 32.843 ms, while its reverse page
improves from 29.552 to 10.949 ms. A sparse 12-item Finance scope with varied
unrelated history changes from 3.206 to 3.963 ms. This access path can do more
work on a small scope and cannot avoid sorting an arbitrarily large date tie;
it is not a universal speedup. The first timing helper omitted the production
reverse-order argument; fix the helper and rerun the complete measurements,
without changing the application or weakening expected-key comparisons.

A second replay uses owned copies of the saved 37-source public snapshot,
excluding Oracle from configured scopes and making no new provider request.
Both policies match through two simulated clocks, both filter modes, 24
read/save/hide actions, 1,118 complete metadata-page checks and 104 complete
original-body checks per policy. Counts agree with independent membership;
labels, full duplicate groups and original content/state are exact. Ordinary
derived-projection readiness is staged identically on owned copies; the
read-only original and the final restored archives remain unchanged.

Evidence: temporary `signal-dash-navigation-tail.LGzBDUQQ` contains exact saved
source, initial diagnostics, `old-guard-final.json`, the three focused reports,
`full-strict-final.json`, `measure-final.json`, `public-replay.json` and
`verified-final.json`. AST/hash checks limit this phase to two executable
conditions in `queue_store.py`, eight new tests and documentation; every other
existing Python/test/shared-config byte matches the 1,892-test baseline.
Tracked/untracked whitespace checks pass and all owned jobs ended. No private
configuration/account, Oracle activation/fetch, service, commit or push changes.
Native Ghostty input/paint, actual media/audio/FPS, process RSS, all-day resources
and sustained future release/financial coverage remain unverified. The full
goal stays active; existing private-source approval requests are not repeated.

## Show the supplied snapshot date window — October 16, 2026

The preceding paging pass is verified progress (1,900 strict tests). A fresh
bounded production-worker check finds all four free expert feeds reachable:
80 dated, readable supplied posts in four 20-item RSS snapshots, four requests
and 67,840 decoded bytes. Mollick's supplied window spans about 1.33 days.
That establishes current availability, not catch-up or full timeline coverage.
The existing private 100-item-window choice remains pending and is not repeated.

- [x] Verify actual free-feed snapshots and current primary provider docs;
  preserve source settings, while-open cadence and account/payment boundaries.
- [x] Choose quiet Source health details over warning badges or automatic wider
  fetching. Impeccable's scoped Operate/clarify guidance preserves the existing
  terminal interface, theme, controls and fetch-status semantics.
- [x] Record oldest supplied date and dated-item count while preparing each
  complete snapshot, reusing already parsed dates; never infer its window from
  retained/saved/hidden history or fetch time.
- [x] Preserve atomic imports, legacy/invalidated metadata, HTTP 304, identical
  responses, failed refreshes, publication precision, original bodies and flags.
- [x] Add regressions, inspect one batched narrow/wide emulated-cell rendering
  pass (at most one confirmation), and verify strict/cross-runtime checks and
  final-source costs. Native Ghostty and process-RSS probes remain out of scope.

Source health now adds `Dated items (last fetch): N/T` and the oldest supplied
date. These are quiet details in the existing reader, not badges, gap detection,
catch-up or a new queue. The existing Newest column, theme and controls stay
unchanged. A day-only date explicitly retains its missing time. Empty and
undated snapshots are known zero; missing or invalidated metadata is unknown,
never reconstructed from protected history, refresh time or an invented date.
The provider supplies recent originals/reposts, not a complete timeline contract
([primary RSS documentation](https://docs.fxembed.com/guide/advanced/rss-atom-feeds/)).

Preparation reuses each row's already parsed projection date in its existing
loop. Three optional, nullable source-state fields are committed with the
snapshot; their additive upgrade rolls back as a unit if interrupted. Existing
content-mutation invalidation also invalidates their in-memory trust. Flag-only
changes do not. A 304, identical response or failed refresh preserves the known
last-good window, or leaves legacy optional metadata unknown. Missing optional
fields alone cause no extra request. Normal full snapshots and manual `r` record
them. No change to HTTP keys, digests, schedules, source settings, item projection,
triggers, indexes, body storage, filtering, read/save/hide or retention policy.

Fifteen new tests cover epoch/negative/fractional/day precision, exact original
records, protected-history isolation, all flag combinations, known zero versus
legacy unknown, 304/error paths, rollback, invalid/future metadata, body-free
health construction and narrow/compact controls. An owned actual-curses test
refreshes date counts while retaining an old saved post and closes its workers.
Valid RFC dates can contain very long comments: only derived health labels are
capped at 128 characters; complete source date strings and bodies stay intact.
An initial padded-ISO fixture was invalid under the existing parser; retain its
undated behavior rather than normalizing source data to satisfy the test.
Five selected tests reject the exact saved pre-feature policy (seven assertion
failures including subtests, zero errors); the date-call counter is routed
through its normal instrumentation boundary before accepting that control.

The final strict suite passes 1,915 tests in 108.008 seconds, zero failures,
errors or skips, with ResourceWarnings treated as errors. All 328 affected tests
pass on Python/SQLite 3.14.8/3.53.4 and 3.12.14/3.53.1. All 15 feature tests pass
on 3.12.9/3.47.1 too. An earlier broader run on that older runtime ran 327 tests:
320 passed and seven WAL/checkpoint tests deliberately skipped because that
SQLite build lacks the required patch. Its strict runner correctly exits
nonzero; do not present it as a skip-free pass or bypass the safety guards.

One batched rendering inspection covers 20 emulated narrow/wide/compact frames,
including mixed dates, unknown, empty, failed, invalid and future states. One
confirmation pass produces the same five PNG files byte-for-byte. Its final
tuple-versus-JSON-list comparison failed in the helper, after rendering; a
non-rendering audit confirms PNG identity and all 80 complete original public
records, date bounds and four protected old records in the existing read-only
confirmation cache. No third visual pass or additional provider request is used.
Fonts/colors/cell geometry are illustrative, not native Ghostty evidence.

Finite shuffled saved/current cost controls retain full records and real Boolean
flags. The first writer fixture allowed the existing 500-row read-history cap
to prune rows; save read rows in this owned benchmark to isolate writer cost,
without changing application retention. Across seven pairs per fixture, the
20-post captured preparation changes from 1.440 to 1.445 ms thread CPU and its
forced same-snapshot commit from 1.134 to 1.174 ms wall time. The 5,000-row
non-cooperative preparation changes from 167.175 to 166.489 ms CPU, but the
cooperative case is noisy: its initial 543/767 ms wall and 321/424 ms CPU result
does not repeat in the one isolated follow-up (415/433 ms wall, 221/208 ms CPU).
Keep both reports; this is not evidence of a general speedup or a strict worker
latency bound. The prepared slotted object's own size rises from 96 to 120 bytes,
not a measurement of total process memory.

Formatting the additional dates costs work. Returning `just now` before an
unused local-calendar lookup keeps a fresh-check 40-source health rebuild near
its old cost (9.429 to 9.545 ms); an all-aged rebuild still rises from 9.488 to
12.589 ms. Existing historical/future timestamps retain their local offset.
This change adds information, not a universal performance improvement.

Evidence: temporary `signal-dash-expert-current.37lfg6wa` contains captured
responses, `collection.json`, the strict and three final runtime reports,
`old-guard-final.json`, `costs-final.json`, `cooperative-cost-check.json`, initial
cell/PNG evidence and `confirmed/confirmation-final.json`. Final source fences
limit executable changes to the snapshot fields/health preparation in
`dashboard.py`, optional fields in `cache_snapshot.py` and the new test module;
all other existing Python/test/shared-config bytes match the 1,900-test baseline.
No private configuration/cache/account, Oracle activation/fetch, service,
dependency, commit or push changes. All owned jobs ended. Native Ghostty
input/paint, media/audio/FPS, process RSS, all-day resources and complete future
release/financial coverage remain unverified; keep the broader goal active and
do not repeat pending private-source approval requests.

## Official Codex product-workflow updates — October 16, 2026

The preceding source-health pass made verified progress (1,915 strict tests).
The shared workflow catalogue has Claude Code release notes but no official
Codex product updates. Primary OpenAI documentation redirects to ChatGPT Learn
and advertises a free RSS feed. Its current 140 supplied notes cover ChatGPT and
Codex, including app updates; this is a curated changelog, not a stable-CLI-only
or complete model-release feed. Leave all private source choices untouched.

- [x] Check the current official page and advertised feed, including complete
  entry inventory and ordinary-RSS duplicate behavior on an owned replay.
- [x] Add a bounded product-note adapter preserving section IDs, literal complete
  text, supplied dates, independent read/save/hide and full revision fingerprints.
- [x] Reuse while-open HTTP/cache scheduling, clarify the product header and
  source-health scope, and leave general article deduplication unchanged.
- [x] Verify failure/cancellation, own-body/revision isolation, narrow/wide
  rendering, full/cross-runtime suites, costs and exact source boundaries.

The plain-RSS replay demonstrates the issue before adaptation: 140 independent
section URLs collapse into one ordinary article story. `product_sources.py`
instead assigns stable section IDs and complete title/text review fingerprints,
then reuses the existing release-note cache and stale-read-receipt guards.
Ordinary article fragments still deduplicate as before; no global URL exception,
schema, index, trigger, source policy or item-state migration is introduced.
Bodies remain complete escaped Markdown, with literal examples preserved.
The reader says `[PRODUCT UPDATE]`, not API or model update, and source health
states the combined ChatGPT/Codex scope. Impeccable's clarify/Operate guidance
keeps the incumbent terminal layout, theme and controls unchanged.

The shared optional `codex-updates` source belongs to Workflows & ideas and polls
hourly only while open. It uses the existing metadata HTTP worker, host/admission
limits, cancellation owner, cooperative parse checkpoints, unchanged-content
digest and atomic cache import. `source_parse_check` extracts the unchanged
worker-only callback formerly nested in `load_feed`; synchronous callers still
make no worker-clock/sleep calls. The request identity binds both product-adapter
and reused RSS-parser versions. All other source identities/settings stay the
same; no private source is activated. A new, separate activation question is
asked once without repeating older pending choices.

The October 16 public page advertises
[`/codex/changelog/rss.xml`](https://learn.chatgpt.com/codex/changelog/rss.xml).
The feed supplies 140 complete dated notes in 163,737 decoded bytes, and all 140
section anchors occur in the captured official page. No linked documentation,
media, executable examples or release binaries are fetched. One production
worker fetch followed by a bounded worker recheck verifies complete own text,
links/dates, 140 separate combined-view items, and exact flags on an unchanged
response without item rewrites. Workers close and join. The final cache-key
guard is checked separately against every existing shared source; its addition
does not claim another live HTTP or provider-continuity check.

The initial public audit helper wrongly compared the full stored note with RSS
`description`, which is only a headline here. Independent inspection confirms
all 140 stored bodies equal `content:encoded`; there was no application body
loss. Reaudit the existing captured response using the correct field, then make
one worker recheck into a fresh owned cache. The regression fixture now models
the publisher's headline description plus full encoded text. Headline-only,
empty, malformed, duplicate-section, unsafe-link, invalid-date and over-limit
snapshots fail as a whole and retain last-good content. Limits are 2 MiB/500
notes, not silent truncation at the generic 100-item index display window.

Fifteen new tests cover literal complete content, independent same-title
sections, more than 100 entries, all failure cases, source/group/cadence and
parser-version isolation, cancellation, unchanged responses, full-text edits,
saved/hidden state, stale receipts, ordinary article deduplication and narrow
reader/health labels. An owned actual-curses PTY test reads and saves two
separate notes through real keyboard navigation and checks persisted flags.
The initial focused command also named a nonexistent test module and hit nine
intentional restricted-runner loopback skips; that diagnostic is not a pass.
Final unrestricted full discovery and correctly named cross-runtime suites
replace it, without bypassing any test guards.

One batched inspection covers six actual draw-cell frames at 96/180 columns:
two same-title public app updates have distinct own content, and Source health
retains its scrolling/footer behavior. One confirmation after the nonvisual
cache-key guard matches all six frames and both PNGs exactly. These use
illustrative fonts/colors and do not establish native Ghostty rendering.

This snapshot provides no reusable HTTP validator. Unchanged detection saves
item writes, not network bytes: at this size, 24 hourly responses total about
3.9 MB decoded per continuously open day; compressed wire traffic is unmeasured.
The supplied archive is finite and includes app/mobile product announcements;
it is neither every stable CLI build nor complete future model-release coverage.

Final-source checks pass 1,930 strict tests in 107.985 seconds, with zero
failures, errors or skips and ResourceWarnings treated as errors. All 312
affected tests pass on bundled Python/SQLite 3.12.14/3.53.1; all 15 feature tests
also pass on the older 3.12.9/3.47.1 runtime. The source-key guard and headline-only
failure cases are included in these final bytes, not just earlier green runs.

Seven isolated captured-response samples measure full cooperative worker
parse/preparation at median 20.105 ms wall/12.613 ms thread CPU, first disk commit
at 5.901/5.806 ms (schema startup excluded), and an identical-content recheck at
8.747/5.760 ms with no item rewrite. One parser call retains 292,152 traced Python
bytes and peaks at 383,642; this is neither process RSS nor long-session leak or
native input-latency evidence. All original rows remain exact across rechecks.

Evidence: temporary `signal-dash-codex-source.Ov3iVwyu` holds the official page/RSS
captures, live recheck and owned-cache audit, initial diagnostics, final strict/
cross-runtime reports, `costs-final.json`, six-cell-frame evidence, matching
confirmation PNGs and `verified-final.json`. AST/hash checks limit runtime
changes to the new product adapter and its dispatch/callback/header integration,
one new shared source and 15 new tests. Every other existing Python/test byte,
all old shared source settings and all old request identities match the verified
1,915-test baseline. Tracked/untracked whitespace checks pass. No private
configuration/cache/account, Oracle activation/fetch, dependency, background
service, commit or push changes. All owned jobs ended. Private activation awaits
the new optional choice; older pending questions are not repeated. Native
Ghostty input/paint/media, process RSS/all-day resources, remaining Reddit policy
and complete sustained model/financial coverage remain open; keep the full goal
active.

## Atom relative URLs and repeated Finance approval — October 16, 2026

- [x] Revalidate the approved cross-feed Finance behavior without duplicating
  rules or changing private settings. All 68 selected Finance, amount, credit,
  investment, update-queue, paging and flag-count checks pass on Python 3.14
  with ResourceWarning treated as an error. Existing labels, source groups and
  read/save/hide semantics stay unchanged; no runtime Finance edit is needed.
- [x] Reproduce the remaining Atom-base issue offline: an article is returned
  as `one` and its relative image is dropped despite an explicit publisher base.
  Two regression cases fail on that behavior before the repair.
- [x] Resolve Atom entry links, HTML/XHTML href/src and image enclosure URLs
  against scoped XML Base or the effective retrieval URI. Keep plain RSS policy,
  Atom identifiers, prose, dates and existing URL/title/video-derived item IDs.
  No media/article fetch, GUID/schema migration, settings or source-group change.
- [x] Bound URI/base expansion across the complete snapshot; reject over-budget
  input atomically and preserve the last complete cached rows and their flags.
  Descendant XML bases are not duplicated into the streaming parser's stack.
- [x] Complete public common-path compatibility, finite parse-cost checks and
  strict full/cross-runtime validation against the exact source hashes.

The first shared-budget test used a 150-byte fixture ceiling above the fixture's
actual two-entry growth. It was a test expectation error, corrected to check one
entry fits and two exceed the same 100-byte budget. It is not reported as a
runtime allocation failure. Initial restricted transport checks skipped owned
loopback cases; those are not counted as complete transport validation.

The first complete run caught six refresh/navigation failures: adding a metadata
keyword to `source_items` broke its existing two-argument injection contract.
The repair restores that contract, retaining metadata only on the request-local
fetch callback. A dedicated compatibility test and all 27 affected cases pass;
the final complete suite passes 1,951 tests on Python 3.14.8/SQLite 3.53.4 in
108.81 seconds. All 345 selected affected tests pass on bundled Python 3.12.14/
SQLite 3.53.1; all 21 new tests pass on Python 3.12.9/SQLite 3.47.1. Each strict
runner treats ResourceWarning as an error, has zero skips and verifies that its
source hashes did not change during the run. Failed reports remain evidence,
not silently replaced by the final results.

One bounded public read of the shared Simon workflow source returns 30 items
from 225,871 bytes, with 580 absolute references and no XML bases. Final offline
comparison against the preceding parser preserves every complete item, body,
date, order and legacy ID exactly. This is common-path compatibility evidence,
not a live publisher reproduction of relative links. A real child-worker round
trip through one owned loopback origin follows exactly one redirect, resolves
the article/image against the final document URL, clears primary validators and
makes no article/image fetch. All owned processes, contexts and server handles
close. Public URL validation is relaxed only for that exact disposable test
origin, never in application code.

Seven quiet paired measurements show the cost of URI handling rather than a
speedup: the captured 30-item feed parses in median 2.50/16.35 ms wall time and
2.50/16.15 ms CPU before/after. A generated 300-entry, 641,095-byte relative-link
fixture parses in 10.72/200.78 ms wall and 10.66/199.60 ms CPU. Its final parser
retains 1,311,028 Python-traced bytes with a 1,413,497-byte peak. These finite
synchronous parse measurements exclude cooperative worker yields and are not
process RSS, native input latency or all-day leak proof. Existing worker-only
cancellation/yield points remain in place; no new worker or cache is introduced.

Evidence is in temporary `signal-dash-atom-urls.KECEUY3b`: initial diagnosis and
saved baseline sources, exact captured public Atom, live/roundtrip/cost reports,
failed and final strict reports, and `verified-final.json`. AST/hash checks limit
runtime changes to `refresh_source`, `item_id`, `load_feed`, Atom parsing, bounded
HTTP metadata and its worker validation, plus the pure URL helper and 21 tests.
Every other Python/test file and the complete shared source config remain exact
against the preceding 1,930-test baseline. Whitespace checks pass. No private
config/cache/account changes, Oracle requests, new source activation, dependency,
service, commit or push. No UI layout/control changes require a new visual pass;
native Ghostty/media behavior is unverified. The broader goal stays active.

## Skip redundant Atom HTML rewrite passes — October 16, 2026

The preceding goal turn made progress: complete Atom URI handling and 21 tests
were added and the full 1,951-test suite passed. Its measured common-path parse
cost rose from 2.50 to 16.35 ms on 30 captured posts despite no relative URLs.
This phase addresses that observed overhead without weakening URI handling or
changing the active goal's scope.

- [x] Confirm the worktree matches the preceding exact 1,951-test source fence.
- [x] Reproduce redundant tokenizer construction in three absolute-URL/data-URI
  subcases before the fast-path change.
- [x] Add a conservative 64 KiB probe with bounded 512-character attribute
  lookahead. Uncertain cases fall back to the existing standard HTML tokenizer;
  the probe never establishes HTML structure, resolves URLs or changes content.
  Names straddling scan boundaries are covered. Worker cancellation is checked
  per chunk and per 64 candidate attributes. No new thread/cache/dependency.
- [x] Keep support for Python tokenizer differences, including repeated `=` and
  Unicode whitespace. Six tests cover 900 generated markup comparisons, encoded
  and protocol-relative values, long/uncertain attributes, chunk edges,
  cancellation, full item/video identity equivalence and read/save/hide receipts.
  All 90 selected Atom/RSS/media checks pass on Python 3.14 with ResourceWarning
  treated as an error.
- [x] Measure seven quiet shuffled before/after pairs using the exact existing
  public capture offline, with no new network or private source access. Complete
  item dictionaries are equal in every pair, not merely displayed titles.
- [x] Finish strict complete/cross-runtime tests and final source-boundary audit.

Median wall/CPU milliseconds on the same 30-item capture:

| Work | Before | After |
| --- | --- | --- |
| Parse | 15.647 / 15.648 | 6.613 / 6.613 |
| Cold load plus enrichment | 28.534 / 28.463 | 19.321 / 19.322 |
| Load with cooperative source-worker checks | 39.450 / 28.943 | 23.586 / 19.017 |
| 300-entry relative-link fixture parse | 185.358 / 185.234 | 187.895 / 187.798 |

The relative-link fixture still needs the complete tokenizer and is not faster.
A separate 300,000-character absolute-link fixture shows additional Python-traced
peak allocation of 4,200,138/3,143 bytes before/after; its input is constructed
before tracing. This is not total process RSS or an all-day leak measurement.
The paired parse/load costs are not native Ghostty input/media latency evidence.
The original pre-URI parser remains faster on parse-only work; the safe URI fix
is retained, not removed to produce a faster benchmark.

Final verification: 1,957 tests pass on Python 3.14.8/SQLite 3.53.4 in 107.76
seconds; 351 affected checks pass on bundled Python 3.12.14/SQLite 3.53.1; all
27 Atom URI/fast-path checks pass on Python 3.12.9/SQLite 3.47.1. Every strict
runner has zero errors/failures/skips, treats ResourceWarning as an error and
checks its source fence before/after execution. Owned loopback and PTY fixtures
use the approved test-only runner, not native Ghostty or private settings.

Temporary `signal-dash-atom-fast.SaxK3hEO` holds the baseline helper, paired
offline costs, exact strict reports and `verified-final.json`. AST/hash checks
limit runtime edits to the conservative probe/constants and `html_references`;
the only added Python file is the six-test module. All other Python/test bytes,
the shared source configuration, parser/request bindings, identities and resource
caps match the preceding verified 1,951-test baseline. Whitespace checks pass.
All owned jobs ended. No private config/cache/account access, new network,
Oracle request, source activation, UI change, dependency, service, commit or
push. Native input/media, all-day resources and complete sustained model/
financial coverage remain unproved; keep the full goal active.

## Current release snapshots and controller tails — October 16, 2026

The preceding goal turn made progress: the conservative Atom fast path reduced
measured processing cost, added six regression tests and passed 1,957 checks.
Current sources and actual controller work, not another speculative optimization,
determine this phase's next action. Impeccable's Optimize/Operate guidance keeps
the established terminal layout/controls and requires a measured bottleneck
before a UI change; native probes remain outside the permitted evidence scope.

- [x] Confirm current Python/shared-config bytes match the preceding verified
  1,957-test source fence. The read-only `--check-sources` reports 46 configured
  sources, 37 shared IDs and nine custom sources. Six missing optional sources
  and the Simon URL override correspond to existing unanswered choices; leave
  them untouched. The command reads the active config but exposes no private
  endpoint, mail query, contact, credential, path or custom title.
- [x] Make exactly one bounded production-worker request each for the already
  active Mistral and DeepSeek API notes. Independent publisher inventories match
  all 58 Mistral updates and all 22 DeepSeek updates; cache round trips preserve
  the checked original fields. No parser change is warranted by this evidence.
- [x] Run a finite current controller workload with 5,000 generated records,
  four sources, twelve sparse 1 Mi-character readers, search, refresh/imports,
  local image preparation and raw key/mouse input. Preserve exact own-body and
  count parity assertions; settle and close all owned work.
- [x] Attribute slow input turns and inspect bounded caches, queues, SQLite
  allocation and descriptor/thread cleanup before choosing a repair.

Temporary evidence: `signal-dash-release-current.hvQ60y0b`. Live collection at
10:15 UTC returned 14,692/48,079 decoded bytes; newest supplied publication days
are October 6/September 10, 2026. The initial audit attempt stopped at its local
temporary-output-path validation before any request. Correcting that path did
not repeat a completed public read. Both real source helpers/context owners
closed, and the saved public bytes allow offline rechecks without refetching.
These snapshots prove recognized supplied-note coverage, not future continuity
or all announcements. The controller workload has process-RSS probing explicitly
disabled: no retry or alternative to the denied ps/native probes is attempted.

The 120-second paced controller completes 1,132 actions, 57 searches, 28 refresh
requests and 32 real imports; it verifies 851 own-body displays and 29 complete
large-body displays. All 225 reader jobs settle: 31 complete, 194 cancel and zero
are unreadable. Sampled cache entry/byte limits hold and final counts equal the
full recount. Cleanup returns to three own descriptors, one Python thread and
zero reported SQLite allocation. These finite observations do not prove process
RAM stability, native image/video behavior or an all-day leak-free session.

The remaining slow tail is real in this owned workload: key-to-draw median/p95/
max are 6.000/31.298/271.768 ms, while draw work is 1.917/6.330/18.005 ms. The
worst wheel turn includes a 145.869 ms source commit, a 92.754 ms membership
snapshot, a 14.976 ms post-import count check and a 12.525 ms page request.
These are inclusive spans, not additive CPU totals. Calling-thread CPU is
60.510 ms for the commit and 17.226 ms for the snapshot; contention inflates the
wall times. This is not a native terminal input-to-paint measurement.

A separate owned warm-cache profile of 1,250 changed items, including three
1 Mi-character bodies, rejects the initial metadata-repair hypothesis: zero
metadata rows need repair and finalization takes only 1.76 ms. The profiled
76.65 ms commit spends 52.10 ms in prepared upserts and 22.51 ms in transaction
exit; native execute calls across the whole import total 44.99 ms. Do not implement metadata batching as
the fix for this result. Original read/save/hide flags remain exact. Profiled
timings include observer overhead and are diagnostic, not before/after claims.

- [ ] Address the foreground atomic-write/input stall, then compare actual
  queued input and complete refresh state before/after. Preserve durability,
  flags, new-release revision acknowledgements, bounded work and while-open
  collection; do not treat a faster draw-only metric as elimination of blocked
  input arriving during a commit.

No application edit is retained in this diagnostic phase. Current runtime/test/
shared-config bytes remain identical to the verified 1,957-test baseline; the
live source and owned controller runs exercise those exact bytes. No new source
activation, private config/cache write, account/credential, paid call, Oracle
request, dependency, service, commit or push. All owned handles are terminal.
Impeccable limits this to measured bottleneck attribution on the established
Operate interface; no layout/control edit or new visual review is needed yet.
The full goal remains active.

## Source-write offload experiments and Finance revalidation — October 16, 2026

- [x] Keep the application on the verified 1,957-test runtime/configuration
  baseline while testing alternatives in owned temporary scripts and databases.
- [x] Reject two source-only write-offload prototypes rather than retain a
  narrower improvement that still permits foreground input stalls.
- [x] Add five two-connection regression contracts for complete read visibility,
  serialized flag writes, journal compatibility, atomic import rollback, stale
  release-note acknowledgements, and refreshed counts with each item's own body.
- [x] Revalidate the user's approved labeled cross-feed Finance behavior. It is
  already implemented; do not add another classifier or change source groups.
- [x] Finish strict complete/cross-runtime checks and the final source fence.

Both experimental workers complete eighteen real owned imports in sixty-second
paced 5,000-record controller runs. The first has key-to-draw-work median/p95/
maximum 5.976/40.578/219.091 ms: synchronous commit time moves into count/page
work. A second, more invasive revision-notification experiment retains valid
counts but still reaches 312.144 ms (median/p95 6.055/28.318 ms). Neither is
shipped. These are generated workloads of different duration from the preceding
120-second control, not matched comparative speed claims or native input-to-paint
measurements. Both retain exact count/body checks, zero unreadable jobs, and
close all owned actors; final observations are three descriptors, one Python
thread and zero SQLite allocation, with process-RSS probing disabled.

A deterministic owned WAL fixture holds a writer for 200 ms. A separate read
takes 0.013 ms, but a foreground saved-flag write takes 228.907 ms wall time and
1.495 ms calling-thread CPU. New content and the saved flag are both preserved.
This confirms writer-lock waiting, not its frequency in actual use. WAL permits
concurrent readers but still only one writer ([SQLite WAL](https://sqlite.org/wal.html)).
Source-only offloading therefore is not sufficient: a broader writer design
must also preserve explicit pending/confirmation semantics for read/save/hide,
revision guards, bounded notifications and scoped count invalidation. The user
choice about pending versus optimistic flag acknowledgement was asked once;
it remains separate from the approved Finance change. An Astra architecture
review was suggested after two unsuccessful workhorse approaches, without
switching models or dispatching an unauthorized agent.

The first experimental helper run assumed a named-tuple replacement method on
a dataclass; correcting that temporary helper allowed the second experiment.
Initial strict tests also caught a new fixture expecting a two-value virtual
badge tuple where physical sources return raw/total/unread/filtered. Correcting
the fixture, not application code, makes that contract pass. Failed reports
remain alongside the corrected runs under temporary
`signal-dash-source-write-proto.3G3QTQB5`; no production schema, trigger, writer
thread or durability change is retained.

Finance still uses metadata-only English headline rules and labels cross-feed
matches beside the original source. Existing filters, duplicate eligibility,
lazy original bodies, auto-read and save/hide semantics are covered by the
targeted checks, including owned curses/PTY navigation. No article-body scan,
additional network request, source regrouping or private configuration change
is needed. This is not verified financial-event detection or complete coverage.

Final strict verification: all 1,962 tests pass on Python 3.14.8/SQLite 3.53.4;
188 affected checks pass on bundled Python 3.12.14/SQLite 3.53.1; the five new
coordination contracts pass on Python 3.12.9/SQLite 3.47.1, including the intended
rollback-journal fallback. The 63-test focused Finance/cache selection also
passes. All runs have zero failures/errors/skips, treat ResourceWarning as an
error, and retain exact source fences. `verified-final.json` confirms every
existing Python file and the shared configuration are byte-identical to the
preceding 1,957-test baseline; only the new five-test module and this log are
retained from this phase. Whitespace checks pass. All owned jobs are terminal.
No native Ghostty retry, process-RSS probe, private config/cache write, new
network request, Oracle activation, account, paid call, dependency, service,
commit or push occurred. The foreground-write stall is not fixed by this
phase; native media/input, all-day memory stability and sustained future
release/financial coverage remain unproved. Keep the full goal active.

## Avoid identical model and filing imports — October 16, 2026

The preceding turn made progress by adding five verified cache-coordination
contracts and rejecting unsafe-to-claim source-only offloading. The changed-
content foreground-write stall remains open; do not redefine it as solved.

- [x] Reproduce the missing unchanged-snapshot shortcut for both Hugging Face
  model metadata and SEC filing metadata before changing application code.
- [x] Test a conditional per-row writer in owned temporary code first. Reject
  it when exact cache parity is preserved but paired commit costs do not improve.
- [x] Apply the existing complete parsed-snapshot fingerprint to all historical
  source types; preserve the shared request/retention binding, full-content
  validation, HTTP 304 semantics, force refresh and mutation guards.
- [x] Add eleven fixture-only regression tests covering both metadata types,
  empty/new/changed/reordered selections, original flags and bodies, stale
  in-flight receipts, health recovery, settings/cache invalidation, unchanged
  headless workers and warm page/count reuse without item-table reads.
- [x] Run a shuffled seven-pair before/after controller-callback measurement for
  each metadata type against the exact preceding refresh function.
- [x] Finish strict full/cross-runtime verification and the final source fence.

The conditional-writer experiment uses 1,250 records with three large originals,
each with an additional 1 Mi characters. Complete item/state parity holds at
0/1/10/100 percent changed records, but no case improves: for example, the
one-percent-changed median commit is 135.674 ms before versus 140.678 ms in the
candidate. No conditional UPSERT, positioning helper, schema or trigger change
is retained. SQLite's [conditional UPSERT](https://www.sqlite.org/lang_upsert.html)
and [UPDATE FROM](https://www.sqlite.org/lang_update.html) references establish
semantics, not evidence of a performance benefit.

The retained change is limited to `refresh_source`: Hugging Face and SEC now use
the same complete-content shortcut as RSS/index sources. Its existing
source-check-only commit avoids item preparation, item rewrites, membership
snapshots and queue-page/count invalidation. It still fetches/parses metadata
unless a valid HTTP 304 is available. No model weights, filing documents,
articles, images or video are requested. A changed selection still takes the
complete atomic import path, with the previous read/save/hide semantics.

Owned callback medians, with 4,970 unrelated archived records plus the metadata
selection (20 models / 30 filings):

| Source | Foreground before / after | Parse/prepare before / after |
| --- | --- | --- |
| Hugging Face | 3.085 / 0.237 ms | 0.815 / 0.303 ms |
| SEC | 3.027 / 0.206 ms | 1.675 / 0.881 ms |

Every paired run verifies original content, IDs, flags, displayed ordering and
counts, including equality to the full recount; the irrelevant records are not
fetched. These are owned callback measurements, not independently queued input,
native Ghostty latency, live-provider availability or a memory-leak claim.
Impeccable's Optimize guidance kept the terminal layout/controls unchanged and
required rejecting the unhelpful writer prototype before retaining this result.
Temporary `signal-dash-conditional-write.tS4DIsBG` contains the exact preceding
code, paired measurements and strict reports. No private config/cache write,
new provider request, Oracle activation, account, paid call, dependency, service,
commit or push is part of this phase. The full goal remains active.

All 1,973 tests pass on Python 3.14.8/SQLite 3.53.4 in 107.35 seconds. The 216
affected checks pass on both that runtime and bundled Python 3.12.14/SQLite
3.53.1; 43 metadata/filing/cache compatibility checks pass on Python 3.12.9/
SQLite 3.47.1. Every strict run has zero failures/errors/skips, treats
ResourceWarning as an error, and verifies exact source hashes before and after.
The final warm-page test was added after the paired timing run; all runtime and
other source bytes match that measurement. The source audit limits the runtime
edit to removing the two-type fingerprint restriction in `refresh_source`;
other Python/configuration bytes match the preceding 1,962-test baseline. Only
the eleven-test module and README/log documentation are added alongside it.
Whitespace checks pass. Every owned test/measurement handle is terminal.
No native probe or process-RSS workaround was attempted. The larger changed-
content input stall, native media/input behavior, all-day resource stability
and future sustained announcement/financial coverage remain unproved.

## Single-owner write-queue foundation — October 16, 2026

The preceding turn made progress: unchanged model/filing selections avoid
imports and passed 1,973 checks. The large changed-content foreground stall is
still open. This phase builds the missing shared write primitive rather than
repeating the rejected source-only offload or claiming another draw-only win.

- [x] Add an isolated `cache_writer.SerialWrites` module, not imported or
  activated by the dashboard. No controls, read/save/hide acknowledgement,
  current SQLite policy or source setting changes in this phase.
- [x] Own one legacy-transaction SQLite connection on one worker thread;
  bound admission through queued, active and completed-unconsumed work.
  Retain FIFO ordering, duplicate-key exclusion and explicit failed admission.
- [x] Use one outer transaction per job, with savepoints for existing helper
  `with connection` scopes. Returning from a helper cannot prematurely commit
  a later-failing composed operation. Reject callback transaction controls.
- [x] Separate committed data from read-only post-commit state collection;
  metadata failure cannot falsely report that an already committed save failed.
  Unknown commit outcomes stop admission and require a reread, not a retry.
- [x] Keep truthful close receipts and two lifetime signals: `stopped` and
  `connection_closed`. A requested stop can cancel queued work, but cannot
  relabel a racing actual commit as cancelled. Lease release requires both
  signals; a timeout or failed final close is not proof of closure.
- [x] Add 22 owned tests for helper rollback, FIFO source/flag ordering, stale
  grouped read receipts, commit uncertainty, read-only collection, shutdown/
  factory races, payload collection, queue limits and rollback-journal locks.
- [x] Measure actual independently queued arrow/mouse packets while real
  source and flag writes execute, with complete cache/state parity.
- [x] Finish strict complete/cross-runtime checks and the final source audit.
- [ ] Integrate all mutations and confirmed receipts with UI cache/page/count
  replication before enabling this module. The isolated worker is not that
  integration, nor a repair to the running dashboard's changed-content stall.

SQLite [savepoint nesting](https://www.sqlite.org/lang_savepoint.html) explains
why inner helper releases must stay inside an outer transaction. Its
[interrupt lifetime contract](https://www.sqlite.org/c3ref/interrupt.html)
requires protecting interrupt against concurrent connection close; an interrupt
can arrive too late to stop a commit. The implementation detaches the handle
before its owning thread performs final close, avoiding an unbounded close-lock
wait while accurately reporting that the connection is not yet confirmed closed.

The final matched probe uses 1,250 complete changed records, three with an
additional 1 Mi characters, and a subsequent saved-flag write. A separate owned
producer sends eight actual pipe packets per trial; the calling thread runs
the real terminal packet decoder. Five shuffled pairs run identical post-commit
state queries and verify the complete SQLite item/source state, not merely the
displayed titles. Median per-trial worst input delay is 66.461/0.090 ms for
synchronous/queued writes. Total work-through-verification is **slower** in this
probe, 74.163/101.571 ms. This supports input separation, not faster writes,
lower CPU/RAM use or a live UI responsiveness claim. UI rendering, cache
replication and native Ghostty are deliberately outside the probe. All owned
input/writer threads, pipe descriptors and connections close.

Earlier probe variants collected extra post-commit state only on the worker
path. Keep those files, but use `input-paired-matched.json` for the final
matched-work comparison. Temporary `signal-dash-serial-writer.KZWLI2aE` contains
the owned probe and strict source-fenced reports. Impeccable's performance gate
keeps this as a measured backend phase until UI cache coherence and while-open
behavior are proved. The README documents the dormant status and integration
gates; it offers no new setting or automatic activation. Python 3.11 itself is
unavailable here; its missing-autocommit API shape is emulated, not claimed as
an actual 3.11 runtime run. No private config/cache write, live provider call,
native/RSS probe, source activation, account, paid call, dependency, service,
commit or push is involved. Keep the full goal active.

Verification: the full Python 3.14.8/SQLite 3.53.4 run passes 1,994 of 1,995
tests and fails one existing Atom-title PTY test. Its isolated unchanged retry
fails at the same first-body marker. At 12:21 UTC on October 16 the fixture's
October 15 noon timestamp is 24.359 hours old; the owned source has three rows
but Today correctly has zero. The test assumed its initial Today screen would
always contain that fixed-date post. Add only explicit named-source navigation
before its first body expectation; the corrected case passes in 0.25 seconds,
including the title/identity/body/saved-state and worker-closure assertions.
Production Today policy and all existing runtime Python/configuration bytes are
unchanged. Rerun only the failed case after the fix; do not describe this as a
single all-green 1,995-test run or increase the test timeout. Preserve both
failed reports and `fixture-clock.json` alongside the corrected result.

All 92 selected worker/transaction/lifecycle checks pass on Python 3.14.8 and
bundled Python 3.12.14/SQLite 3.53.1. All 47 worker/cache/review compatibility
checks pass on Python 3.12.9/SQLite 3.47.1. These include all 22 new worker tests.
Strict runs have zero skips, treat ResourceWarning as an error, and enforce
before/after source fences. The final scope audit permits only the two-line
existing-test setup fix, the new worker/test modules, and README/log changes;
the input measurements match that worker's exact bytes. Whitespace checks pass.
All owned jobs are terminal. Live UI integration, full-reader cache coherence,
native media/input, all-day resources and sustained release/financial coverage
remain unproved; the full goal remains active.

## Frozen flag commands and dormant reader handoff

The approved cross-feed Finance behavior is already implemented and documented:
unread AI-lab funding, earnings, acquisition and investment headline matches
appear with explicit labels, without moving sources or changing local flags.
This phase continues the write-coordination work, not another source activation.

- [x] Freeze flag targets, eligible duplicate members and already-seen note
  hashes before dispatch. No UI dictionaries, body references, stores or
  connections travel in these commands; legacy references supply their hash
  without loading a complete body. Keep the current synchronous flag controls
  and commit-before-publishing behavior.
- [x] Extract queue count SQL without changing its predicates; extract the
  existing Today-only invalidation without changing normal clock behavior.
- [x] Add an isolated commit-epoch protocol. Count snapshots are immutable,
  budgeted metadata, matched to policy/filter settings and a date forecast.
  Delayed receipts cannot install old counts over a newer committed database.
- [x] Pin query-only main-reader frames to the same committed epoch for counts,
  metadata and direct body reads. Release the transaction before waiting for
  input. Distinguish source/content revisions from later flag-only revisions.
- [x] Test publication-day exclusivity, exact-time inclusivity, duplicate member
  expiry, clock rollback, changed policies, unknown commits, collection failure,
  session restart, reserved-table collisions and rollback-journal lock failure.
- [x] Add 9 frozen-command tests and 20 handoff tests, strict full/focused runs,
  a matched owned-cache input experiment and a final source-scope audit.
- [ ] Integrate every production mutation and receipt, original-item flags,
  pending/failure controls, health state and async reader/search connections
  before enabling queued writes. None of that is established by these isolated
  main-reader contracts; the epoch table is not installed by the dashboard.

The first clock regression test reproduced a stale Today total (3 instead of 2)
after a fresh count packet crossed a date boundary without a database write.
The fix expires only Today's pages/token and adopts the fresh counts, preserving
unrelated source pages. A second check covers the harder duplicate-member case:
the total remains one, but the representative and unread badge must change.
SQLite's [isolation reference](https://www.sqlite.org/isolation.html) supports
pinning reads to a committed snapshot; it also explains why rollback-journal
readers can delay a writer. Journal/durability policy is unchanged.

The owned experiment uses 5,000 records across four sources, a full 1,250-row
changed snapshot (three records include an extra 1 Mi characters), and a saved
flag. Five shuffled pairs execute matching transactions/count collection while
an independent producer sends actual arrow/mouse packets to the input decoder.
Both paths install version-checked counts and verify complete own body content;
complete SQLite items/source-state parity is also checked. Median per-trial
worst packet delay is 158.663/0.067 ms synchronous/queued. Median work through
the final read frame is approximately equal, 162.265/161.180 ms. Largest accepted
frame adoption is 3.767/4.180 ms. This is input separation in an owned harness,
not a claim of faster writes, reduced CPU/RAM, production event-loop integration,
rendering/native Ghostty latency or all-day resources. Every owned thread,
connection and pipe descriptor closes. The Impeccable measurement gate keeps
the queued UI path disabled until its remaining coherence gates are satisfied.

The full Python 3.14.8/SQLite 3.53.4 run passes all 2,024 tests in 108.6 seconds;
185 focused checks pass there and on bundled Python 3.12.14/SQLite 3.53.1.
Older Python 3.12.9/SQLite 3.47.1 passes 184/185: one newly written test assumed
WAL, while the existing compatibility guard correctly selects DELETE. Repair
only that owned fixture's assumption: test simultaneous commit under WAL and
honest busy rollback followed by a retry after reader release under DELETE.
That case then passes independently on all three runtimes. The full/focused
runs precede this test-only repair; do not claim a single final-byte full rerun.
All runs have zero skips, inherited ResourceWarning errors and source fences.

Temporary `signal-dash-write-handoff.VTwdHrTl` retains pre-edit snapshots,
strict reports (including the failed compatibility case), the matched probe
and `verified-final.json`. The audit permits only flag-command delegation in
the dashboard, count/Today helper extraction in QueueStore, four new module/
test files and README/log changes. Other root Python and shared config bytes
are unchanged; no private config/cache write, provider/native/RSS probe, source
activation, dependency, service, commit or push occurs. No live UI layout or
controls changed; the full goal remains active.

## Truthful flag rejection in the live controller

- [x] Revalidate the preceding phase's current code and trace every live writer:
  source success/unchanged/error records, auto-read, manual read/save/hide,
  undo and author preferences. A source-only offload remains insufficient.
- [x] Measure, then reject a compact-metadata read-guard prototype. It does not
  improve normal 8,000-character notes: median owned warm-file guard/commit is
  0.1274/0.1277 ms original/prototype. Even a synthetic 2 Mi-character note
  changes only 1.620/1.366 ms. No guard SQL or source truth rule is changed.
- [x] Reproduce false success for six flag/value combinations when one member
  of a group is gone, and false success for an empty group. Require exactly one
  matched row per frozen target and roll back the complete action otherwise.
  Same-value writes and repeated identities remain valid when their rows exist.
- [x] Reproduce an auto-read rejection being sent to the search flag callback:
  one member updates, the second is ignored, and the transaction rolls back,
  but total_changes still increases. Use only the post-commit published item
  flag as the successful receipt, not SQLite's mutation counter.
- [x] Reload rows/counts, clear stale reader/search state, retain the requested
  cached navigation destination where available, and show a recoverable error
  for rejected manual and automatic writes. Do not create a failed-hide Undo
  receipt or overwrite the prior successful receipt.
- [x] Add five flag contract tests and three actual-controller tests, including
  real owned peer deletion after draw, six manual flag flows, rejected auto-read
  search publication and supported-width recovery text. Inspect 96/180-column
  rendered GridWindow fixtures in one batch, not native Ghostty screenshots.
- [x] Finish strict full/cross-runtime tests and exact source-scope verification.
- [ ] Complete the shared-writer UI integration and verify its latency, cache
  coherence, pending/exit semantics and native terminal behavior. The existing
  queued worker and epoch protocol remain disabled; the large write stall and
  the wider source/signal/resource goal are not complete.

The existing Undo recovery fixture deliberately included a nonexistent flag
target. Its new flag write must now reject that incomplete group. Preserve its
recovery intent by explicitly checking that capture excludes the missing row,
then performing the hide on the two existing members. Do not weaken the new
write contract or remove the missing-row recovery assertion. The original
74-test affected run exposes this one incompatibility; after the fixture repair
only that failed case reruns and passes. The later full run covers the final
code and fixture together.

Verification: all 2,032 tests pass on Python 3.14.8/SQLite 3.53.4, with 191
selected flag, reader, queue, navigation, undo, write-actor and release-receipt
checks passing on both bundled Python 3.12.14/SQLite 3.53.1 and older Python
3.12.9/SQLite 3.47.1. All have zero skips, ResourceWarning errors and source
fences. Original stale-note rejection still checks the authoritative stored
content; no compact-metadata authorization optimization ships. No layout,
theme, shortcut, polling policy or provider configuration changes.

Temporary `signal-dash-read-guard.5zCABJ` retains the rejected prototype probe,
pre-edit snapshots, strict reports and owned rendered fixtures. The final scope
audit permits only dashboard rejection/auto-read helpers, flag target checking,
the two affected existing tests, one new UI-flow test module and README/log
updates. No other root Python/shared config changes, private config/cache write,
provider/native/RSS probe, source activation, service, dependency, commit or push.
Impeccable's measurement gate rejected the unhelpful optimization and kept the
incumbent layout; it does not turn these owned checks into native verification.
The full goal remains active.

## Complete shared-writer mutation plans (backend only)

- [x] Add `cache_jobs` immutable source, flag, error, Undo and author commands
  for the same SerialWrites owner. Reuse current cache/flag/author/Undo helpers
  with fresh worker-owned dictionaries; no live UI dictionary, body reference,
  SQLite handle, Gmail query/path, SEC contact or media configuration crosses
  through the catalog. Original prepared article JSON remains intact.
- [x] Freeze/validate complete updates on the source worker. Admission performs
  no SQLite or article decoding. Bound pending/unconsumed work through the
  existing actor rather than adding a second queue; release consumed payloads.
- [x] Collect counts, committed health and current personal author rules under
  one read-only epoch. Resolve author policy inside that same transaction so
  new counts and old preferences cannot be combined. Keep read-frame behavior
  and count SQL unchanged; extend Collector with a scoped collection context.
- [x] Capture hide receipts on the writer before changing flags. Only confirmed
  commits return those receipts; Undo keeps exact existing identities and never
  recreates missing rows. UI bookmarks/preference objects remain untouched.
- [x] Roll back a complete failed source helper before recording its error in
  the outer transaction. Retain last-good rows/flags/validators/dates; metadata
  collection failure cannot relabel an already committed save as failed.
- [x] Fix a newly reproduced transaction-lifetime bug: after caught SQLite
  rollback, a subsequent direct write could create a replacement transaction,
  or a helper savepoint could commit by itself. Require the original outer
  transaction before every write-facade execute/executemany/helper entry.
  Lost transactions stop admission as unknown; no replacement write persists.
- [x] Add 20 all-mutation tests and one writer regression with direct/helper
  subcases; retain all preceding tests. Verify rollback, source error handling,
  stale notes, save/hide/Undo, author filters, metadata consistency/budgets,
  consumed payload release, read-only collection and unknown-commit recovery.
- [x] Measure matched six-action work and actual independently queued packets;
  complete strict full/cross-runtime checks and exact source/AST fences.
- [ ] Connect the production event loop, every write path, safe error/pending
  controls, exit/lease lifetime, checkpoints and async reader/search revision
  checks. No UI activation, setting or claimed live-dashboard speedup ships.

The final owned probe uses 5,000 records across four sources and updates a
1,250-record source with three extra 1 Mi-character bodies. A separate owned
thread prepares/freezes the source. Refresh, save, hide, receipt-derived Undo,
mute and error recording then execute on the same owner while 16 actual arrow/
SGR mouse packets are produced independently. Five shuffled synchronous/queued
pairs perform the same SQL mutations, read-only metadata collection and one
final verified count/body frame; complete item, health, mute and epoch parity
is checked. All owned threads, connections and pipe descriptors close.

Median per-trial worst packet delay is 168.836/0.163 ms synchronous/queued.
Median work through the final verification is 188.126/180.673 ms, with a
504.863 ms synchronous outlier: do not infer a stable throughput improvement.
Largest queued admission is 0.040 ms. Final verification frames include a full
independent count oracle and take up to 26.797/22.912 ms; they are not routine
UI draw/adoption latency measurements. These are finite owned-loop results,
not production event-loop/native Ghostty, CPU/RSS or all-day evidence.

An earlier probe performed intermediate reader adoption only on the queued
path. Preserve it and its exact script as exploratory evidence, but use
`jobs-input-matched.json` for the corrected comparison. The backend remains
unimported by the dashboard. Raw internal writer diagnostics are not safe UI
copy; future integration must use safe hints and distinguish unknown outcomes,
write failures and committed writes whose state collection failed.

All 2,053 tests pass on Python 3.14.8/SQLite 3.53.4 in 113.3 seconds. All 183
selected mutation/writer/handoff/flag/undo/author/release/cache checks pass on
bundled Python 3.12.14/SQLite 3.53.1 and older Python 3.12.9/SQLite 3.47.1.
Strict runs have zero skips, ResourceWarning errors and exact source fences.
Temporary `signal-dash-write-jobs.mBrOE3` retains pre-edit files, both probes,
reports and `verified-final.json`. The audit permits only new job/test modules,
the writer's lost-transaction guard and regression, Collector's scoped metadata
extension and README/log updates. All dashboard/configuration and other root
Python bytes are unchanged. No private config/cache write, live provider/native/
RSS probe, activation, dependency, service, commit or push occurs. The larger
write stall and the full source/signal/usability/resource goal remain open.

## Controller writer trial rejected; stable runtime retained

- [x] Exercise all mutation plans in an explicit owned controller: refresh/error,
  read/save/hide, receipt Undo, personal author filters, pending acknowledgements,
  query-only frames and exit draining. Add 16 isolated controller/frame/resource
  tests, retaining them with the candidate rather than enabling a public setting.
- [x] Catch integration failures absent from the backend-only checks: unchanged
  bodies restarting after flag updates, Save blocking an immediate auto-read,
  stale author-control revisions, quitting before an accepted preference commits,
  and a cancelled follow-up obscuring an unknown commit outcome. Repairs pass
  the small owned checks; that is not sufficient rollout evidence.
- [x] Measure actual `_run_ui`/InputReader/draw behavior with 5,000 generated
  records, a 1,250-record import containing three large bodies, and 16 raw arrow/
  mouse packets timestamped by an independent pipe producer. Run three shuffled
  synchronous/queued pairs with complete final item/flag comparisons.
- [x] Reject the rollout: final median per-trial worst packet-to-draw time is
  59.549/278.081 ms synchronous/queued; complete-controller duration is
  225.020/574.081 ms. Final six runs match all item/flag bytes, but an earlier
  matched attempt recorded only 15 rather than 16 auto-read rows in two queued
  trials. Do not dismiss that preceding failure or claim responsiveness/parity
  from the final finite rerun alone.
- [x] Preserve the full experimental candidate under the owned temporary phase
  directory, then restore every production Python/configuration byte to the
  preceding verified baseline except one concurrency-policy comment. No queued
  UI module, constructor, CLI switch or acknowledgement behavior remains active.
  Existing user work and prior backend foundations are preserved.
- [x] Inspect pending, drain and failed-write GridWindow captures in one batch
  at 96/180 columns. Status and controls fit, but visual correctness does not
  override the failed timing gate. Impeccable's before/after measurement gate
  is why this candidate was not shipped.
- [x] Confirm the approved Finance cross-feed behavior already works: AI-lab
  headline matches remain labeled, original source groups and read/save/hide
  semantics remain intact, and matching uses no paid service or article-body
  scan. No private source/configuration activation was needed.
- [x] Revalidate the restored runtime: all 2,053 tests pass on Python 3.14.8 /
  SQLite 3.53.4 in 108.7 seconds. All 184 selected stable Finance/cache/flag/Undo/
  author/release checks pass on Python 3.12.14 / SQLite 3.53.1 and Python 3.12.9 /
  SQLite 3.47.1. The isolated candidate's 93 selected checks pass on all three
  runtimes, including its 16 new tests. All strict runs have zero skips, inherited
  ResourceWarning errors and exact Python/configuration fences.
- [ ] Before another integration: avoid archive-wide count/page invalidation
  per flag, preserve auto-read intent under bounded admission, and pass the
  matched controller timing and final-state gates. No need to change languages
  has been established by this trial.

`signal-dash-ui-writer.lgZbz1` retains pre-edit files, the isolated `candidate`,
failed exploratory probes, corrected `controller-matched.json`, separate stable
and candidate strict reports, rendered fixtures and the final scope audit. The
initial full activation attempt had 22 failures and 19 sandbox fixture skips;
it is not the final verification result. Approved disposable loopback fixtures
run in the final stable suite, without provider calls or personal data.
There is no native Ghostty, process RSS/CPU, long-session or deployed proof.
Previously denied native/process probes were not retried. No private config/
cache mutation, source activation, dependency, service, commit or push occurs.
The overall performance, usability and source-quality goal remains active.

## Queued writer integrated after targeted-count and terminal-frame repairs

- [x] Replace per-flag archive recounts with guarded before/after count deltas,
  including configured-source duplicates, noise filters, Today boundaries and
  Finance cross-feed matches. Full recount remains the stale-clock/error fallback.
  A SQLite VM-work regression caught unrelated-row scans; indexed row-ID lookup
  and targeted-first story joins keep the 100/2,100-unrelated-row check bounded.
- [x] Carry a bounded cumulative read-address chain so a reader can skip receipts
  without reloading unchanged source/Today article JSON. Other flags, policies,
  sessions or content revisions invalidate old pages. Keep metadata count packets
  within 1 MiB and read addresses within 64 KiB; neither is a process-RAM limit.
- [x] Retain one exact auto-read receipt under admission pressure and one decoded
  lookahead packet until it can be admitted. A capacity-one controller test keeps
  Save plus auto-read, leaves the destination unread and drains both on quit.
- [x] Activate one leased writer for normal disk-reader runtime mutations:
  source refresh/errors, read/save/hide, receipt Undo and personal author rules.
  Main reads are query-only and matched to committed epochs. No optimistic Saved
  state, false success after unknown commits, stale Undo receipt or early lease
  release. Memory/explicit query-only and headless paths retain compatibility.
- [x] Release read frames before curses flush, graphics and cleanup waits, not
  only before input. The older SQLite run exposed an actual rollback-journal
  lock during painting; owned output/cleanup assertions now enforce the fix.
  FULL durability and default automatic checkpoints remain on the writer; normal
  UI sessions do not start a second passive-checkpoint owner.
- [x] Guard buffered item/reader clicks when their view changes, without blocking
  source selection. Preserve selected Open/Copy status during background reads.
  A full trial caught an overbroad source-click guard, an action-status regression
  and incremental-curses status assertions; fixes retain their independent
  state/request/flag checks. Two missing public-preset fixtures were copied into
  the isolated candidate, not removed from discovery or skipped.
- [x] Repeat the actual-controller comparison with independent raw arrow/SGR
  producers and matching flush timestamps. Across three shuffled pairs with
  5,000 generated records, a 1,250-record import and 16 packets, median per-trial
  worst delay is 60.187/55.427 ms synchronous/queued; median packet delay is
  29.066/18.115 ms. All original item/flag bytes and 16 auto-reads match. Total
  controller duration increases from 221.676 to 269.032 ms; one queued worst is
  61.610 ms. This supports responsiveness, not overall throughput/CPU savings.
- [x] Use Impeccable's measurement gate and bounded rendered review: inspect
  pending/drain/error captures at 96/180 columns, then one confirmation including
  keyboard action selection. Preserve the existing terminal theme and layout.
- [x] Verify the exact promoted checkout: 2,081 tests pass on Python 3.14.8 /
  SQLite 3.53.4 in 109.8 seconds; self-test passes. The same code bytes pass all
  333 selected controller/count/flag/Undo/author/Finance/release/reader checks on
  Python 3.12.14 / SQLite 3.53.1 and Python 3.12.9 / SQLite 3.47.1. Strict runs
  have zero skips, ResourceWarning errors and Python/config/benchmark fences.

`signal-dash-delta-writer.DcJNyjDp` retains the isolated candidate, pre-rollout
files, failed and corrected strict reports, interaction traces, the matched
controller probe, two rendered-review batches and `verified-final.json`.
The working checkout matches the candidate tested in the final reports; shared
configuration and other pre-existing work are preserved. No private config/cache
write, source activation, live-provider/native Ghostty/process RSS/CPU probe,
dependency, background service, commit or push occurs. The Finance choice was
already implemented and remains labeled; this phase preserves it in queued
count/publication paths. Native media/long-session performance and the broader
source-quality goal remain open; the goal stays active.

## Save/Hide Today-expiry work bounded to affected stories

- [x] Attribute remaining queued flag work with owned databases and SQLite
  progress/thread-time instrumentation. The full Today-expiry forecast, not the
  flag transaction or count delta, scanned unrelated dated history on Save/Hide.
  At 15,000 unrelated rows it consumed roughly 11–13 ms per action.
- [x] Capture affected-story expiry bounds with the existing indexed row-ID
  scope and certify the old global bound when unrelated members still determine
  it. Recompute globally when an earliest member disappears, an exclusive
  day-only/exact tie becomes ambiguous, or the existing epoch/policy/clock gates
  reject the hint. No new index, migration, dependency or original-body read.
- [x] Reject the first broad-scope version: 5,000 duplicate peers increased SQL
  work from about 2.51 to 3.11 million opcodes and slowed receipts. Use one full
  forecast when the affected raw scope covers at least half the unhidden
  archive. The final dense-scope comparison retains identical SQL-work counts.
- [x] Add 14 regression tests: 343 boundary/inclusivity combinations, independent
  full count/expiry oracles, duplicate peers, Finance matches, saved filter
  exceptions, local/undated items, hidden-first-expiry restoration, mixed clock
  and filter changes, pre-hint and postcommit failures, no original JSON reads,
  and bounded native work as unrelated dated history grows from 100 to 2,100.
- [x] Run three sequential mixed-order baseline/candidate pairs at 250, 5,000
  and 15,000 unrelated rows, plus a 5,000-member duplicate scope. All complete
  original item/flag hashes and count/boundary oracles match. At 15,000 rows,
  median Save receipt time is 18.433/7.685 ms and Hide is 19.536/7.671 ms before/
  after; SQLite 100-opcode progress counts are 7,375/28 and 7,370/23. Dense Save/
  Hide receipts remain roughly 32 ms; small fixtures are not consistently faster.
- [x] Apply only `queue_handoff.py`, the new test module and documentation to the
  existing dirty checkout. All 2,095 tests pass there in 109.8 seconds on Python
  3.14.8 / SQLite 3.53.4; self-test passes. The same bytes pass 347 selected tests
  on Python 3.12.14 / SQLite 3.53.1 and Python 3.12.9 / SQLite 3.47.1. Strict runs
  have zero skips, inherited ResourceWarning errors and public-source/config/
  benchmark fences. Impeccable's measurement workflow exposed the dense-case
  regression before rollout; no layout or control rendering changed.

`signal-dash-forecast.GgmzeqVn` retains pre-edit files, the isolated candidate,
initial/dense/corrected measurements, six final matched runs, strict test reports
and `verified-final.json`. These are instrumented serial-writer receipt/SQL
measurements, not native Ghostty input-to-paint, OS CPU/RSS, media or all-day
evidence. No private config/cache write, source activation, provider/native/OS
probe, service, dependency, commit or push occurs. Existing read/save/hide,
filters, source groups, release/Finance coverage and durability are unchanged.
The broader performance, usability and high-signal coverage goal remains active.

## Cross-feed model visibility and bounded public-source audit

- [x] Check the four configured free expert feeds through the bounded production
  transport on October 16, 2026. Boris, Thariq, Pete and Mollick each return 20
  nonempty posts with one successful feed fetch and an in-memory cache round
  trip. These are observed feed windows, not complete timelines or continued
  availability. No account, paid API, linked article or media is fetched.
- [x] Correct the initial NVIDIA hypothesis using captured public XML: the
  existing newsroom releases feed already includes the October 15 Nemotron
  announcement. The narrower Nemotron-tag feed omits it in this snapshot, so
  adding that source would not solve this case. The actual gap is visibility:
  NVIDIA belongs to Business & finance, outside the former AI-updates scope.
  Replay all 20 captured records through the parser and owned cache: AI updates
  now includes that one model headline; Finance and the original collection
  retain all 20. All supplied bodies and original row/flag bytes round-trip.
- [x] Extend AI updates with labeled model-announcement headline hints from
  Business & finance, preserving all unread AI labs & APIs items. Require whole
  model/models words plus an announcement verb, excluding common business,
  pricing, financial and hardware-model phrases. No publisher/model-name
  hardcodes, body scan, Python SQL callback, migration, index, source addition,
  new fetch or persisted classification. Negated/hypothetical announcements
  can match; missing headline vocabulary can be missed. These are hints, not
  verified events, importance scores or a complete-release guarantee.
- [x] Keep Finance's already-approved labeled AI-lab financial hints. Refresh
  either shortcut's two contributing groups without moving sources. Include
  model membership in native compact badge/count deltas and page scopes; retain
  one extra boolean, not bodies, in the count fence. Keep original collections
  free of transient match labels and preserve the existing reader call shape.
- [x] Add 12 tests covering SQL/Python literal-rule parity, punctuation/case/NUL,
  clear false positives, excluded sources and body-only mentions, old/undated
  items, filters and saved exceptions, deduplicated full bodies, read/save/hide,
  queued matching AI/Finance counts, refresh scope and owned real-curses actions.
  Update existing navigation and compact-column expectations for the deliberate
  new shortcut/boolean. Initial failures remain in the diagnostic reports; no
  test discovery exclusions, assertion removals or skips hide them.
- [x] Measure one sequential before/after pair with three repetitions per owned
  28-source, 5,000/15,000-record fixture. All non-AI counts and complete original
  row/flag hashes match. AI membership matches the independent Python fallback.
  This feature adds work: median cold counts are 24.220/34.739 ms at 5,000 and
  71.167/116.324 ms at 15,000; first AI pages are 4.892/23.146 and 9.084/59.094 ms.
  Warm badges issue no SQL, metadata work reads no original body, and repeated
  traversal stays at eight pages and under 1 MiB estimated metadata against the
  existing 4 MiB cap. These are not native input-to-paint, process RSS or leak
  measurements; differing Read targets are not a matched latency comparison.
- [x] Use Impeccable's clarification/craft review to retain the existing theme
  and pane layout, label uncertain matches explicitly, and inspect one rendered
  batch of matched/empty states at 96/180 columns. Open/Copy stays in its existing
  action row. These are actual draw() cells and owned PTYs, not Ghostty paint or
  downloaded-media proof.
- [x] Verify the exact promoted checkout: 2,107 tests pass in 113.2 seconds on
  Python 3.14.8 / SQLite 3.53.4; self-test passes. The same code bytes pass 482
  affected tests on Python 3.12.14 / SQLite 3.53.1 and Python 3.12.9 / SQLite
  3.47.1. Strict runs have zero skips, inherited ResourceWarning errors and exact
  public Python/config/benchmark fences. The isolated candidate also passes the
  full 2,107-test suite before rollout.

`signal-dash-signal-audit.Ax3UIMC3` retains pre-edit files, the isolated candidate,
strict reports, before/after probes, captured-feed replay, rendered review and
`verified-final.json`. `signal-dash-sources.mESuHYdc` retains the bounded public
expert/newsroom discovery results and XML. Replay corrects the original inventory
diagnostic's lexicographic RFC-date maximum using parsed publication timestamps;
that diagnostic issue was not a dashboard date bug. Only nine Python files and
documentation change in this phase. Shared/private source configuration and the
private cache remain untouched; no source activation, native/OS probe, dependency,
service, commit or push occurs. Native media, long-session memory/latency, broader
noise filtering and reliable major-update coverage remain open. The goal stays
active.
## Model-headline query cost without a language rewrite

- [x] Use the Rust review's fresh attribution to choose the next action: native
  SQLite calls dominated the 15,000-record cold-count/first-page profile. A port
  of the same query would retain that work. No Rust prototype or rewrite is
  started without approval; no claim is made about measured Rust speed.
- [x] Compare five native expressions on owned fixtures before changing code:
  original, reordered exclusions, inline singular normalization, a reusable
  one-row projection, and that projection with earlier exclusions. All 8,100
  generated literal-rule cases and full count/key/label decisions match. Keep
  the measured reusable projection/early-exclusion form, not the weaker options.
- [x] Normalize models/model to the same singular word in one statement-local
  string. Longer words remain longer words; punctuation, Unicode casefolding,
  repeated occurrences and SQLite's visible NUL boundary retain the original
  decisions. LIMIT prevents flattening the single-row correlated projection;
  the native plan normalizes once rather than once per GLOB. There is no archive
  materialization, persisted classification, SQL Python callback, new index,
  schema change, source change, network request or additional retained cache.
- [x] Add four regressions covering all announcement verbs and singular/plural
  exclusions, misleading longer words, generated Unicode/NUL/boundary cases,
  repeated statements/updated rows, NULL input and native opcode shape. Existing
  queue, duplicate, full-body, flags, refresh, paging and search tests retain their
  assertions; no existing test is weakened, excluded or skipped.
- [x] Run three serial mixed-order before/after pairs, three repetitions per
  file-backed 28-source fixture. At 5,000 records, median first AI page falls
  from 27.912 to 12.631 ms and cold counts from 37.463 to 30.547 ms. At 15,000,
  first page falls from 65.295 to 27.979 ms and counts from 117.210 to 90.513 ms.
  First-page opcode progress counts fall from 247,200/689,800 to 180,600/501,600.
  Read medians are not consistently faster (0.816/0.880 ms at 15,000), so this is
  a cold-query improvement, not a universal action-latency or throughput claim.
- [x] Preserve complete original row/flag hashes, every count/key/label, native
  and Python membership parity, complete selected bodies, zero metadata body
  reads and zero SQL for warm badges. Repeated traversal retains the same eight
  metadata pages and roughly 0.95 MiB estimated cache, below the existing 4 MiB
  budget. These are estimates, not process RSS or long-session leak proof.
- [x] Compare every cell/style in 16 actual draw() states at 96/180 columns:
  AI/Finance unread, saved, read and empty layouts match exactly. The terminal
  theme, spacing, copy and controls do not change. Impeccable's measurement gate
  guided selection; there is no visual redesign or native Ghostty paint claim.
- [x] Keep the user's pending-first choice: read/save/hide show pending, then
  confirm after disk commit and matched publication. No optimistic flag or false
  Saved confirmation is added. Queued writer/failure/unknown-commit/control tests
  remain in the affected suite.
- [x] Verify exact candidate code: 2,111 full tests pass on Python 3.14.8 / SQLite
  3.53.4, and 486 affected tests pass on Python 3.12.14 / SQLite 3.53.1 and Python
  3.12.9 / SQLite 3.47.1. Runs have zero skips, inherited ResourceWarning errors
  and exact public code/config/benchmark fences. Promote only model_signals.py,
  the new test module and documentation, then check byte equality, the affected
  suite and self-test in the working checkout.

`signal-dash-query-cost.VOhugXZv` retains the exploration, pre-edit files,
isolated candidate, six matched file-backed runs, complete draw-cell comparison,
strict reports and final byte-scope audit. Owned databases, files, PTYs and
loopback servers are the verification boundary; there is no private config/cache
mutation, source activation, dependency, service, native/OS/provider probe, commit
or push. Model/Finance rules remain unverified headline hints. Native media,
long-session responsiveness/memory, source noise and reliable major-update
coverage remain open; the full goal stays active.

## Bounded inline local-video traffic — October 16, 2026

- [x] Attribute local lag before changing the player. The selected H.264 clip
  is 874×720 at 30 fps. The installed mpv 0.41 Kitty driver sends uncompressed
  RGB as base64 and can upscale to a Retina-sized pixel viewport. This is a
  terminal-output cost, not evidence that Python decoding needs a rewrite.
- [x] Bound the encoded raster to 640×360 without changing the existing 30 fps
  cap or duplicating slower input. Preserve the video size in the reader pane
  using exactly one Kitty column/row placement constraint; do not stretch it or
  shrink it to the encoded pixel size. Leave still-image rendering, TCT,
  shared-memory policy, sources and database behavior unchanged.
- [x] Route Kitty playback through an owned controlling PTY. A pipe-only
  prototype failed the pause/quit tests because mpv deliberately disables input
  when stdout is not a TTY; that prototype is not promoted. Forward keys to the
  owned PTY unchanged and serialize all player output, including /dev/tty
  escapes, through one bounded adapter. No preexec_fn, runtime dependency,
  resident helper, full-frame buffer/history or persistent video cache is added.
- [x] Reap the owned player on failed output, invalid protocol, interruption
  and termination escalation; close both PTY descriptors even if spawning fails.
  Finish interrupted graphics packets before curses repaints. Keep missing-file,
  corrupt-file and nonzero-exit feedback, terminal restoration and TCT fallback.
- [x] Reserve both footer rows, including for tall videos. Review actual
  draw/playback cells in one rendered batch at 96×12, 96×24 and 180×40; the source
  and item panes stay intact. These are emulated cells, not native screenshots.
- [x] Measure real output from the selected clip through owned streams, with
  audio discarded and no source/cache access. Normalized per-frame traffic falls
  from 2,522,701 / 10,090,659 bytes to 630,719 in the two terminal geometries.
  The 30 fps extrapolation is 18.9 MB/s instead of 75.7 / 302.7 MB/s. These are
  byte-volume measurements including redraws, not measured playback FPS, CPU,
  process RSS, audio sync or native Ghostty paint. The original clip is unchanged.
- [x] Add 20 regression cases, including real frame reassembly/base64 validation,
  fragmented arrows with an owned mpv seek probe, pause/resume/quit, both placement
  axes, bounded retained state, footer bounds and failure cleanup. All 2,131 tests
  pass on Python 3.14.8; 109 affected tests pass on Python 3.12.14 and 3.12.9.
  After promotion, 277 affected tests pass in the working checkout. All runs have
  zero skips and inherited ResourceWarning errors. The self-test passes; code,
  public config and benchmark hashes match the verified candidate exactly.
- [ ] Review native Ghostty smoothness, audio sync and the sharpness tradeoff
  on the user's display. A disposable local demo is available through
  `python3 benchmarks/local_video.py --video /path/to/clip.mp4`: Enter starts,
  Space pauses/resumes, arrows seek and q returns to the dashboard.

`signal-dash-video-fix.Xrbulm` retains pre-edit code, the isolated candidate,
strict test reports, matched traffic results and the emulated layout capture.
No private source config/cache, source activation, paid calls, background service,
native app automation, OS process probe, dependency installation, commit or push
is included. The broader improvement goal remains active.

## Keep distinct shared-page feed updates visible — October 16, 2026

- [x] Classify the preceding goal turn as progress: it changed the bounded video
  path and verified byte traffic and owned playback controls. Native Ghostty
  smoothness/audio sync remains unverified; do not repeatedly retry denied native
  app/OS probes or turn that limit into a blocker while other useful work exists.
- [x] Inspect the current catalogue and verify a prospective primary Nova source
  with anonymous, bounded requests. AWS advertises `nova2-ug.rss` in its page
  metadata; guessed history/category feeds return 404 and are not used. The
  advertised feed returns 2,816 bytes and three entries, newest August 6, 2026.
  It is documentation history, not current daily news or complete Nova coverage.
  Do not enable it, add a noisy AWS firehose, or alter shared/private source config.
- [x] Reproduce the real problem with captured public XML: all three parsed
  updates have distinct GUIDs/headlines but the same history-page link. All three
  survive in an owned cache, yet the list, source queue and AI updates show one.
  Leaving the visible SDK update marks all three read, including the unseen model
  release. This is a grouping bug, not a missing HTTP fetch or parser truncation.
- [x] Retain a fixed-size, feed-scoped entry key only when the current RSS/Atom
  snapshot supplies distinct publisher IDs for one page URL (ignoring fragments).
  Ordinary article links, repeated/missing IDs, publisher order, cache IDs, full
  supplied text/dates/URLs and source policy retain their existing semantics.
  There is no publisher/domain hardcode, body classification, GUID URL fetch,
  new periodic request, schema/index, runtime package or whole-archive scan.
- [x] Use the same fixed-size grouping key in Python and native queues/search.
  Preserve legacy row IDs and flags on refresh. A parser-version bump prevents
  an old conditional snapshot from certifying the previous grouping metadata;
  regular RSS/product-feed snapshots revalidate on their next normal sync.
- [x] Guard frozen mark-read packets against changed feed-entry grouping keys.
  A source refresh followed by an old grouped read now rejects the entire stale
  read, including through the serial FIFO writer. Ordinary feed body edits still
  accept ordinary read receipts. Save/hide/manual-unread semantics and the user's
  pending-first, confirm-after-disk-write choice are unchanged. No body is loaded
  to capture the receipt, and no optimistic confirmation is added.
- [x] Replay the captured feed: all three entries now appear in both queue paths
  and AI updates. Reading the first changes flags to `[1,0,0]`, not `[1,1,1]`.
  Original field hashes, cache IDs and publisher dates match; queue metadata reads
  load zero bodies. A 500-entry shared-page fixture retains bounded page decoding.
- [x] Measure generated 1,000/4,000-entry parse cost in a final serial before/after
  pair. Candidate medians are 17 / 67–68 ms on 0.72 / 2.90 MB fixtures versus
  baseline 16 / 62–63 ms. This adds roughly 1 / 4–6 ms of background parsing, not
  a speedup. Only ambiguous entries retain one
  64-character key. These are offline parse/metadata checks, not process RSS,
  all-day memory, native Ghostty paint or public-network latency measurements.
- [x] Preserve the existing no-body/no-summary-read authorizer assertion. The
  first guard prototype used full JSON and failed that test; it is not promoted.
  The final guard uses only compact queue_story/queue_version columns. The
  original assertion and new stale-read/serial-writer assertions pass unchanged.
- [x] Verify 2,149 full tests on Python 3.14.8 / SQLite 3.53.4 and 258 affected
  tests on Python 3.12.14 / SQLite 3.53.1, with zero skips and inherited
  ResourceWarning errors. Self-test passes. The Python 3.12.9 / SQLite 3.47.1
  affected run has one rapid Save-then-Quit failure; its isolated retry and the
  unchanged pre-edit baseline fail the same case. Do not call that runtime fully
  validated, skip the failing test or fold a separate controller fix into this
  grouping change. After promotion, all 258 affected checks and the self-test
  pass in the working checkout; exact Python/public-config/benchmark fences match
  the full-suite candidate. A rendered before/after batch of actual draw() cells
  shows the previously missing model release with its own complete body; this is
  emulated UI evidence, not native Ghostty painting. Git diff whitespace checks
  pass. The known older-runtime Save/Quit case remains an explicit follow-up.

This deliberately does not replace the legacy URL/title cache identity policy.
Same-title/same-URL entries, ambiguity appearing only across separate feed windows,
and previously inherited read flags remain separate follow-up questions; do not
claim they are repaired or that all major releases are now covered. The captured
feed and tests provide positive current-snapshot evidence, not completeness or
future-publisher guarantees. `signal-dash-nova.YYyZ2E` retains bounded discovery,
the pre-edit snapshot, candidate, captured-feed replay, cost and strict reports.
No private config/cache, source activation, paid service, background installation,
native app automation, OS process probe, dependency, commit or push is included.
The full improvement goal stays active.

## Keep explicit actions during writer backpressure — October 16, 2026

- [x] Classify the previous video turn as progress from evidence, not a shipped
  playback fix. A fake-player relay probe passed but actual mpv still stalled
  when its output thread backed up; retain that failed experiment outside the
  working checkout. Native-window versus terminal playback remains a user
  choice. Do not retry denied native-app/OS probes or change playback defaults.
- [x] Revalidate the earlier rapid Save/Quit report. Its first replay and eight
  instrumented older-runtime replays pass this turn, so those observations do
  not establish a deterministic cause for every historical failure. Independently
  reproduce real action loss with one occupied writer slot: navigation queues an
  automatic read, Save is rejected, and Quit commits only the read. Both the real
  controller fixture and a generated-RSS controlling-PTY regression fail on the
  unchanged source. Keep their save/persistence assertions unchanged.
- [x] Extend the existing single immutable wait slot to explicit flag, exact-row
  Undo and author-filter commands. Freeze targets and value once; do not replay
  the key against a later selection or invert a toggle after a receipt. Keep the
  writer's queue size, SQLite journal/durability policy and thread ownership
  unchanged. Pending admission does not publish Saved or mutate old UI rows.
- [x] Include the retained packet in pending/quit-drain handling. In-flight
  conflicts remain rejections. Unknown commits or a stopped writer reject the
  retained action with truthful feedback; they are not blind write retries.
  Observation retries cannot repeatedly consume the next free slot ahead of an
  already retained action. A retained Hide is pending before worker admission.
- [x] Add bounded regressions for real-curses Save/Quit, Read, Hide, author
  controls, receipt-based Undo, immutable/no-body capture, single-slot ownership,
  conflicts, observation-failure fairness, stopped writers and unknown prior
  commits. Existing accepted-write/disk-failure/cleanup tests remain intact.
- [x] Verify 2,163 full tests on Python 3.14.8 / SQLite 3.53.4 and 139 affected
  tests on each of Python 3.12.14 / SQLite 3.53.1 and Python 3.12.9 / SQLite
  3.47.1, with zero skips and inherited ResourceWarning errors. The original
  rapid Save/Quit case passes unchanged in both affected-runtime runs. Review
  actual pending/drain/unknown-commit cells at 96 and 180 columns in one rendered
  batch; there is no layout/theme change or claim of native Ghostty proof.
- [x] Verify byte scope and promote only the controller/admission change,
  fourteen new regressions and documentation. All 139 affected tests and the
  self-test pass in the working checkout. Exact Python/public-config/benchmark
  bytes match the full-suite candidate; Git diff whitespace checks pass.

`signal-dash-save-quit-fix.CzaaLC` retains the pre-edit source, isolated candidate,
instrumented replays, before/after regression evidence and strict reports.
The boundary is owned caches, generated feeds, pipes/PTYs and emulated draw cells,
not native Ghostty responsiveness, video FPS/audio sync or long-session memory.
No private configuration/cache/credentials, source activation, paid call,
background installation, dependency, native app automation, OS process probe,
commit or push is included. Model/financial coverage and source-noise quality
remain incomplete; the full improvement goal stays active.

## Offer GPU-window playback for terminal-video lag — October 16, 2026

- [x] Keep the unfinished cache-identity experiment isolated after the user's
  renewed local-video lag report. Do not promote that experiment or change
  source identity, flags, schema, source configuration or other pending work.
- [x] Recheck the working playback code against the earlier owned-stream
  measurements. The unchanged reduced-resolution Kitty path still emits about
  630,709 bytes per update for the local clip, extrapolating to 19 MB/s at 30 fps.
  That is protocol traffic, not native GPU/CPU/FPS or audio-sync proof. The
  earlier relay prototype did not fix actual mpv pause under output backpressure;
  it stays unshipped. Do not retry denied native-app or OS resource probes.
- [x] Compare three substantive paths: existing inline Kitty, lower-detail TCT,
  and a GPU-rendered player window. Add the third as an explicit option, not an
  automatic fallback or a new default. `3` selects it; Enter or v starts it;
  1/2 select Kitty/TCT and t cycles all three. The existing initial mode stays
  Kitty and the list/reader/theme are unchanged.
- [x] Request mpv gpu-next and safe automatic hardware decoding when available,
  bypassing terminal raster transfer and the Kitty adapter. Keep source frame
  cadence/resolution; do not introduce prefetch, frame queues, transcoding,
  video-disk caches, packages or browser use. This is a normal separate player
  window, not embedded, asynchronous or picture-in-picture playback.
- [x] Keep the current post behind the video window, show pause/seek/stop
  controls, retain terminal-mode restoration, and show native failure/recovery
  without silently replaying the file in another mode. Shorten the new error
  after the emulated 96-column review exposed a clipped recovery hint; add a
  regression that the complete hint fits alongside the position counter.
- [x] Add routing, safe-argument, no-extra-PTY/no-Kitty-adapter, missing-file,
  failure/interrupt, explicit-mode, unchanged-default and complete-control
  regressions. A real mpv test uses null audio/video and an owned Unix socket
  to verify Space, fragmented seek, q stop/return and subsequent wheel input.
  This does not exercise the actual GPU driver, window focus or audio.
- [x] Verify 2,182 full tests on Python 3.14.8 / SQLite 3.53.4 and 116 affected
  tests on each Python 3.12.14 / SQLite 3.53.1 and Python 3.12.9 / SQLite
  3.47.1. All pass with zero skips and inherited ResourceWarning errors;
  the self-test passes. Review actual draw()/playback/help cells at 96 and
  180 columns, including the complete failure recovery hint at minimum size.
- [x] Promote only the video option, nineteen new regressions, demo copy and
  documentation with exact-byte fences; check affected tests/self-test in the
  working checkout and Git whitespace errors. All 116 affected checks and the
  self-test pass in the working checkout; the final public-source bytes match
  the full-suite candidate exactly. Tracked and new-file whitespace checks pass.
- [ ] Manually review the GPU window's picture, controls/focus, audio sync and
  sustained smoothness in the user's Ghostty session. The account-free demo
  supports 3 then v and uses an in-memory cache; no private config is needed.

`signal-dash-native-option.4JI6aS` retains pre-edit public source, an isolated
candidate, strict reports and rendered actual draw()/playback cells. These are
emulated terminal controls, not native screenshots or a video-lag fix claim.
The primary design boundary comes from the installed mpv path and its
[hardware-decoding documentation](https://mpv.io/manual/stable/#options-hwdec),
not an assumption that changing Python to another language removes terminal
frame-transfer costs. Impeccable hardening guidance drove the explicit option,
visible stop/return instructions and minimum-size error regression. No private
config/cache/credentials, source activation, paid call, service installation,
dependency, native app automation, OS resource probe, commit or push is included.
Inline Kitty smoothness, long-session resource behavior and broader source/
model/financial coverage remain incomplete; the improvement goal stays active.

## Preserve publisher identity through the cache — October 16, 2026

- [x] Classify the preceding goal turn as progress: the optional GPU-window
  mode changed the working checkout and passed its regression/byte-scope checks.
  Native smoothness/audio remains a manual check. Keep that option, the initial
  Kitty default and all other current changes when resuming this separate fix.
- [x] Rebase the isolated feed-identity candidate onto the current public code,
  without copying private configuration, credentials or caches. Confirm the
  loss again using generated standards-shaped RSS: two distinct publisher IDs
  and bodies share a title/page, become one cached row, and the second body
  inherits the first entry's Read/Saved state. This is fixture evidence, not a
  newly observed live-provider collision.
- [x] Retain fixed-size publisher/page and feed-origin hashes across narrow
  feed windows. Use source-scoped native addresses for new identified entries;
  existing positive aliases or unique complete-body/publication matches retain
  their physical cache IDs and flags. Unknown/ambiguous old history stays
  separate. Do not guess flags onto unmatched content, fetch opaque IDs, or
  change ordinary cross-feed destination deduplication.
- [x] Use immutable worker-prepared identity sidecars and one derived partial
  metadata index. Resolve aliases/legacy matches through indexed point/range
  probes in bounded, power-of-two SQL batches. Return only five length-bounded
  identity/date fields from legacy metadata, not whole metadata or article JSON.
  Normal TUI flag capture retains exact cached addresses without a new lookup.
- [x] Repair same-page history one metadata record at a time. Keep complete
  body/title/URL/date values and flags; update only derived grouping metadata.
  Older metadata invalidators are repaired transactionally. A rejected split,
  including one that leaves version numbers unchanged, rolls back immediately
  rather than looping indefinitely. Unknown reserved index definitions are not
  replaced. Journal/durability settings and the disk-confirmation UI are unchanged.
- [x] Fix the separately reproduced one-entry legacy-window case and missing,
  old-version or malformed metadata cases: a newly identified update must not
  regroup with unmatched old history after both physical rows survive.
- [x] Preserve the existing Atom empty-body-recovery assertion unchanged. The
  first full run found its compatibility regression; the final resolver uses
  narrow structured-Atom parser-repair evidence and an unambiguous date/address
  match. Ordinary empty posts do not qualify; ambiguous IDs retain old history.
  Missing versus empty legacy publication fields retain their established match.
- [x] Repair the new curses fixture's assumptions, not its persistence oracle:
  a populated JSON cache needs an explicit r refresh. Mirror actual curses draw
  calls into an owned test grid so incremental terminal byte patches cannot
  invalidate full-body/count assertions. Verify both entries, the selected
  complete new body, independent Save and confirmed Save/Quit persistence.
- [x] Add 35 regressions across RSS/Atom, legacy IDs/flags, narrow/reordered
  windows, edits, absent IDs/links, body references, source deduplication, native
  counts/queues, stale read guards, late flags, immutable packet bounds,
  migration/trigger rollback, bounded metadata projection and actual curses.
  Existing stale-read/body-recovery assertions remain intact. Legacy fixture
  builders omit the newly introduced fields to represent genuine old caches.
- [x] Verify 2,217 full tests on Python 3.14.8 / SQLite 3.53.4 and 247 affected
  tests on each Python 3.12.14 / SQLite 3.53.1 and Python 3.12.9 / SQLite 3.47.1,
  with zero skips and inherited ResourceWarning errors. Self-test passes.
  One intermediate full run was invalidated by a concurrent edit; the source
  fence caught it and it is not counted. The final source-fenced run is fresh.
- [x] Replay the generated collision through both cache/queue paths: before
  retains one incorrectly flagged body; after retains two original bodies,
  with flags [(read,saved)=(1,1),(0,0)]. Inspect matched actual draw() cells;
  the new entry is independently unread/unsaved. This is emulated UI, not native
  Ghostty pixels or live-provider coverage.
- [x] Measure final before/after imports serially on owned file-backed caches.
  At 4,000 entries (3.32 MB XML), preparation took 134/169 ms and warm prepared
  imports had 84/171 ms medians. One-row medians were 0.14/0.22 ms; the first
  candidate statement took 1.06 ms. Index-upgrade open was about 0.9/7.1 ms.
  Complete original fields, physical legacy IDs and flags matched throughout.
  Logical cache size grew 7.03 to 10.13 MiB; incremental Python preparation
  peaks measured 6.93/9.33 MiB. This is a correctness/storage cost, not a bulk
  speedup. No new per-key body work or network calls are introduced. These are
  finite warm-filesystem/allocation measurements, not cold disk, process RSS,
  native input-to-paint, hardware/video performance or long-session leak proof.
- [x] Promote only the parser/cache-identity change, tests and documentation
  after exact-byte checks; verify affected tests/self-test and whitespace in
  the working checkout. All 247 affected checks and the self-test pass in the
  working checkout; final public bytes match the full-suite candidate exactly.
  Tracked and per-file before/after whitespace checks pass for all nine files.

`signal-dash-feed-identity-final.TfR9uU` retains the pre-edit public snapshot,
candidate, failing edge-case replays, strict reports, source-fenced costs and
the emulated before/after artifact. No private source activation/config change,
paid call, service installation, dependency, native app automation, OS resource
probe, commit or push is included. The next open builds only the derived index;
normal source syncs revalidate parser metadata. Previously overwritten content
or wrongly inherited historical flags cannot be reconstructed from discarded
IDs. Page moves and absent/incorrect publisher IDs remain conservative cases;
the change does not prove complete future release/financial coverage. Native
media, source-noise quality and long-session resource behavior remain open.
The full improvement goal stays active.

## Official Claude product/workflow notes — October 16, 2026

The preceding video-only turn made no implementation progress: it rechecked
the existing player and requested the outstanding native GPU-window comparison,
without resolving inline lag. Do not count that request as a verified wait or
repeat denied native-app/process probes. Continue independent coverage work
while preserving every video default and the user's while-open-only policy.

- [x] Complete the pending bounded eight-source audit: Anthropic News, Claude
  API, OpenAI News/API, ChatGPT & Codex Updates, NVIDIA results, Alphabet investor
  news and Meta investor news. Eight production metadata reads supplied 1,936
  records in 1,757,173 decoded bytes; each parsed and round-tripped through an
  isolated cache. This verifies those supplied snapshots, not full topic or
  sustained future coverage. No broken endpoint was found in that set.
- [x] Identify the official Claude product changelog as a separate workflow
  layer, not a replacement API/model feed. Add an optional public-catalogue
  `claude-product` provider under Workflows & ideas, hourly only while open.
  Ask once about private activation; do not read or change private config.
- [x] Keep all readable text for each supplied publisher day, real section links,
  lists, Unicode and literal examples. Preserve day-only precision. Stable day
  identities survive publisher anchor changes; full-text revisions reopen only
  the edited day, retaining Save/Hide and unchanged-day state.
- [x] Bound the reader to the marked article body, 2 MiB input, 500 dated notes
  and the shared HTML node/depth/text limits. Reject partial/unbalanced articles,
  missing or conflicting date sections and ambiguous identities as a whole.
  Do not silently slice at the generic 100-index limit. No linked documentation,
  script/style resources or media are requested; script markup in fetched HTML
  is data, never executed. Unsafe text-link targets lose the link, not the text.
- [x] Reuse the established product-update reader, controls, terminal theme and
  source-health details. Impeccable's scoped clarify/Operate guidance favors
  precise source/coverage copy over a new surface or model-release guarantee.
- [x] Add 22 regressions for complete/independent days, exact own text, Unicode,
  literals, links, omission boundaries, precision, limits, cancellation, request
  keys, unchanged imports, persistent flags, stale reads, anchor changes and an
  actual owned-curses navigation/Save/Quit round trip. Diagnostic checks reject
  partial/mixed inventories, unapproved network runs and existing output files.
- [x] Verify 2,239 full tests on Python 3.14.8 / SQLite 3.53.4 (125.680 seconds)
  and 281 affected tests each on Python 3.12.14 / SQLite 3.53.1 and Python
  3.12.9 / SQLite 3.47.1. All pass with zero skips and inherited ResourceWarning
  errors; self-test passes. The first restricted affected run correctly fails
  its strict gate on nine denied loopback fixtures; it is not counted as a pass.
- [x] Run the opt-in public diagnostic with exactly two changelog GETs: both
  responses are 358,988 decoded bytes. All 61 publisher days/section links and
  readable character order match an independent parser, ignoring inter-block
  whitespace. Full records round-trip; revalidation writes zero item rows.
  No reusable HTTP validator was supplied: unchanged detection saves item writes,
  not the next transfer. Dates span August 1, 2025 through October 7, 2026;
  first activation can therefore add historical unread entries.
- [x] Inspect a batched 96/180-column actual-draw rendering and one confirmation
  with visibly distinct generated day bodies. Product labels, scrollable source
  scope, original/link actions and footer controls remain intact. These are own
  fixture cells, not native Ghostty screenshots or live-provider visual proof.
- [x] Measure the captured public snapshot serially in five owned file-backed
  fixtures: median cooperative parse 21.528 ms, preparation 6.593 ms and import
  2.123 ms for 61 updates / 42,246 readable-body bytes. Original fields/flags
  match. Logical database size is 270,336 bytes including schema, excluding
  journals; incremental parser Python peak is 2,315,488 bytes, excluding imports.
  These are warm fixture/allocation costs, not process RSS, wire traffic,
  native interaction/media latency or hours-long resource evidence. A first
  cost-helper assertion misread string flags; its final check uses actual SQL
  flag values without changing application semantics or weakening the invariant.
- [x] Promote only the ten source/config/test/diagnostic/documentation files
  after exact-byte fences, then check affected tests/self-test/whitespace in
  the working checkout. All other existing public-source bytes must stay intact.
  All 281 affected tests and self-test pass in the working checkout; final
  public bytes match the tested candidate and per-file whitespace checks pass.

`signal-dash-claude-product.6p5jj2` retains the before/candidate source, captured
public changelog, strict reports, independent live diagnostic, serial costs and
emulated reader artifact. `benchmarks/claude_product_notes.py --live --revalidate`
is an opt-in repeatable check; it never opens personal configuration or caches.
Private activation remains pending. No Oracle activation, paid X/API call,
account, background service, dependency, native-app automation, OS resource
probe, commit or push is included. Inline video lag, real media/input behavior,
low-noise Reddit curation, hours-long resources and complete continued release/
financial coverage remain unfinished. Keep the full improvement goal active.

## Keep inline player controls responsive under terminal backpressure — October 16, 2026

The preceding Claude-product source turn is verified progress: the public
provider, 22 regressions and onboarding changes are in the checkout with exact
source fences. Private activation and the native GPU-window comparison remain
pending; neither is a verified wait on a live process. Preserve those choices.

- [x] Reproduce pause/resume and fragmented-seek freezes against saved current
  code using a real, silent mpv player and an owned unread PTY/Unix socket.
  Both old-code cases time out; the frame-aware candidate acknowledges input
  without draining the terminal. No user media, feeds or accounts are involved.
- [x] Keep draining mpv independently of terminal writes. Retain one in-flight
  frame, one newest complete queued frame and one assembling frame. Replace
  only whole, not-yet-started uploads, preserve reliable controls and use the
  latest cursor placement. There is no video history, transcoding, prefetch,
  disk video cache, new renderer, default-mode or resolution/cadence change.
- [x] Follow the primary [Kitty chunking contract](https://sw.kovidgoyal.net/kitty/graphics-protocol/#remote-client),
  bounding packets, headers, controls and frames without interleaving image
  uploads. Complete real RGB payloads remain valid base64 and never spill into
  plain terminal text. Handle only the known mpv 0.41 unterminated a=d teardown
  packet at EOF; never certify an unfinished image upload. The behavior is
  grounded in [mpv's installed-version driver](https://github.com/mpv-player/mpv/blob/v0.41.0/video/out/vo_kitty.c).
- [x] Add a one-second no-progress deadline only while terminal bytes are
  pending. Keep explicit retry control: a stall offers 3 then v for a GPU
  window or 2 then v for TCT, with no silent mode switch or automatic replay.
  Impeccable clarify/Operate guidance keeps the existing interface and makes
  this error distinct from an unsupported format. The full hint fits at 96×12.
- [x] Fix the measured teardown problem rather than hiding its test. An early
  malformed large-output case raised a permission error at SIGKILL. Moving the
  identical stream from argv into a file did not fix it. The error path had
  stopped reading its PTY before waiting on a blocked writer. After successful
  SIGTERM, drain only that owned PTY within the same half-second deadline.
  Cooperative blocked writers now exit/reap without a forced kill; the new
  regression explicitly blocks SIGKILL in this case. The existing uncooperative
  player test still passes unchanged. A read-only signal-zero check confirmed
  both original failed-test groups were absent; no denied SIGKILL, native-app,
  ps/CPU/RSS probe was retried. Subsequent tests retain/reap their child handles.
- [x] Add 19 regressions for packet splits, exact payloads, newest-frame
  replacement, reliable controls, in-flight immutability, EOF/truncation,
  invalid chunk/interleaving and size bounds, short writes/EAGAIN/deadlines,
  successful/failed descriptor restoration, full/closed sink ownership, bounded
  repeated replacements, actual mpv input/return and complete narrow hints.
- [x] Verify 2,258 full tests on Python 3.14.8 / SQLite 3.53.4 in 128.064 seconds
  and 125 affected tests on each Python 3.12.14 / SQLite 3.53.1 and Python
  3.12.9 / SQLite 3.47.1. All pass with zero skips and inherited ResourceWarning
  errors; self-test passes. Failed cleanup experiments remain failed reports,
  not counted as verification. No existing test assertion was relaxed.
- [x] Inspect the actual draw cells for generated stall recovery at 96×12 and
  180×24. The complete action hint, selection, source and footer remain usable.
  This is emulated-cell evidence, not native Ghostty rendering or actual FPS.
- [x] Measure direct processing overhead with five before/after pairs of 60
  full-size synthetic frames, preserving identical emitted byte counts/digests.
  Median parser/handoff/hash CPU rises from 1.3043 to 4.7540 ms per frame for
  923,667-byte uploads: a control/correctness tradeoff, not a universal speedup.
  A separate one-in-three-consumption allocation fixture replaces 20/200 of
  30/300 supplied frames. Retained tracked Python bytes stay 925,966/926,398;
  peaks are 3,815,815/3,822,095 bytes. Input/imports are excluded; this does not
  measure mpv, whole-process RSS, terminal/GPU memory or long-session behavior.
- [x] Promote only terminal_video.py, its dashboard stall handler, nineteen new
  tests and documentation after byte fences. The working checkout passes 125
  affected tests in 21.749 seconds plus self-test. Its executable bytes match
  the full and both older-runtime tested snapshots exactly; unrelated public
  files are unchanged. Tracked/new-file whitespace checks pass.
- [ ] Review real Ghostty smoothness, audio sync and the buffering/CPU tradeoff.
  Terminal-side image-placement retention is also a separate unmeasured concern;
  the relay's bounded Python storage does not prove bounded terminal/GPU memory.

`signal-dash-video-frames.2g6A9G` retains the saved source, candidate, paired
old/new control evidence, failed cleanup reports, final strict results, serial
direct-processor costs and the emulated recovery artifact. No private config,
cache, credentials, source activation, paid service, dependency, native app
automation, system-wide resource query, commit or push is included. The change
does not establish physical video FPS or complete future model/financial
coverage. Native media/input, sustained resources and low-noise curation remain
unfinished; keep the full improvement goal active.

## Bound terminal-side video image lifetime — October 16, 2026

The preceding frame-aware relay phase made verified progress: it reproduced
and fixed real mpv control starvation in owned PTYs and added nineteen
regressions. Native Ghostty smoothness/audio are still unverified, not a live
process wait. This follow-up checks terminal-side image lifetime separately.

- [x] Inspect installed Ghostty version metadata (1.3.1, build 15212), its
  matching tagged Kitty execution/storage source, mpv 0.41's anonymous uploads
  and Kitty's published chunk, placement and deletion rules. This is code/data
  evidence, not a running terminal memory measurement.
- [x] Reproduce anonymous image/placement accumulation with generated uploads
  and a reference protocol accounting fixture checked against primary rules
  and the tagged code. The same real-player test fails on saved code with 30
  complete uploads/30 peak images in one second; final code emits 30 complete
  uploads with two peak images/placements and no owned images on return. This
  reference does not execute Ghostty or measure native RAM/GPU/FPS. The tagged
  default image quota is 320 MB, so this is accumulation/eviction pressure, not
  evidence of an unbounded whole-process leak. Preserve that distinction.
- [x] Assign two reusable nonzero image slots only when sending a complete
  frame; preserve a displayed frame until its replacement upload is complete.
  Free the previous slot's placements and data before reusing it; suppress
  terminal replies and keep whole-frame ordering under drops/short writes.
- [x] Request cleanup of owned image slots on stop/error without a new unbounded
  wait; preserve mode, aspect, input, child ownership and stall bounds.
- [x] Add thirteen regressions for real production output, partial writes/drops,
  retention counts, scoped deletions, cleanup and malformed-frame failure.
  Existing exact-byte assertions now include explicit slot headers/deletions;
  payload/control bytes, short-write ordering and exit behavior remain checked.
- [x] Check direct processing cost with five warm serial before/after pairs of
  sixty 640×360 frames: median thread CPU for parser/handoff/hash changes from
  4.5289 to 4.5957 ms per frame. A 300-frame reference accounts for 207,360,000
  versus 1,382,400 peak RGB bytes without modelling terminal quota/GPU copies.
  Isolated header/view rewriting peaks at 2,749/7,238 tracked Python bytes for
  30/3,000 calls; pre-existing payloads, frame assembly, imports and RSS are
  excluded. Full payloads are viewed, not copied. No native speedup is claimed.
- [x] Pass 2,271 full tests on Python 3.14.8 / SQLite 3.53.4 in 126.399 seconds
  with zero skips and inherited ResourceWarning errors; self-test passes.
- [x] Pass 138 affected tests on Python 3.12.14 / SQLite 3.53.1 and Python
  3.12.9 / SQLite 3.47.1, zero skips and inherited ResourceWarning errors.
  Promote the exact tested code, then pass the same 138 tests in the working
  checkout in 22.669 seconds plus self-test. Full/cross-runtime/root byte
  fences agree; unrelated public code/configuration stays unchanged. Tracked
  and new-file whitespace checks pass. Only the relay, two adapted exact-byte
  tests, thirteen new regressions and documentation changed in this phase.
- [ ] Review native Ghostty FPS/audio and whole terminal/GPU memory separately.

Work and evidence are retained in signal-dash-video-slots.QzdkAi. No private
dashboard configuration, cache, credentials, paid service, dependency, source activation, native-app
automation, OS CPU/RSS query, commit or push is in this phase. The broader
curation and complete release/financial coverage requirements remain open.

## Reddit curation decision and direct Microsoft AI coverage — October 16, 2026

The preceding video phase is verified progress, not completion of native FPS,
audio or terminal/GPU memory requirements. Preserve its tested image slots.

- [x] Fetch one current public r/accelerate RSS snapshot and parse it through
  production with shared rules. All 25 entries have only the subreddit category,
  no post flair, and zero default meme-rule matches. Do not silently identify
  image-only news as memes or mute a public author based on post frequency.
- [x] Propose browse-only Reddit (omit Today/Unread, retain original source and
  Saved) versus existing personal author mutes or optional lossy media filtering.
  Ask once and preserve current visibility while that intent choice is pending.
  Impeccable Shape/Operate guidance holds implementation for confirmation;
  no source visibility, post state, layout or keyboard/mouse control is changed.
  The user subsequently confirmed browse-only; implement that as the next
  distinct phase, preserving this independently verified source addition.
- [x] Check a candidate Reddit model headline against the official publisher.
  Microsoft AI announced completed MAI-Base-2 pre-training on October 15; its
  article says post-training is ongoing, not that weights/API are released.
  The shared catalog lacks this direct lab feed; the existing Microsoft company
  press-release feed is distinct and must stay unchanged.
- [x] Verify the official general RSS is empty while the public news-post RSS
  contains ten entries, including that announcement. Its 1,973,700-byte snapshot
  agrees in title, URL, date and order with an independent XML inventory.
  Production parse/enrichment takes one measured 21.05 ms thread-CPU sample;
  this is not native responsiveness or a long-run cost guarantee.
- [x] Add the official news RSS as a shared, optional source under AI labs & APIs
  using the existing parser/transport/retention, not a custom crawler. Preserve
  original publisher claims, full supplied text, dates and other source blocks.
- [x] Verify conditional fetch/unchanged import, cache flags/identity, queue/topic
  scope, bounded fetch behavior and corruption/failure recovery with fixtures.
- [x] Add six source/reader/cache regressions. Correct two initial test fixtures:
  a 304 still calls the RSS loader to issue its conditional request, so forbid
  XML parsing rather than the entire loader; close the owned response even on
  a failed assertion. Truncated XML raises the existing ParseError. Preserve
  the substantive no-parse/no-rewrite and last-good-state assertions.
- [x] Verify a finite live production pair and in-memory cache: HTTP 200 for
  1,973,700 bytes then HTTP 304 for zero body bytes, ten entries in publisher
  order with exact title/URL/date XML inventory parity. Commit thread CPU was
  12.83 ms; a saved/read item's complete rows stayed unchanged on revalidation.
  Dates span July 29–October 15. No article, image or video requests occurred.
- [x] Pass 2,277 full tests on Python 3.14.8 / SQLite 3.53.4 in 141.518 seconds,
  zero skips and inherited ResourceWarning errors; self-test passes. Pass 99
  focused tests on both Python 3.12 runtimes with the same strict warning policy.
- [x] Promote exact tested public bytes; pass the same 99 affected tests in
  the checkout in 2.101 seconds plus self-test. Full/cross-runtime/root source
  fences agree. Only catalog configuration, six tests and documentation changed;
  unrelated public bytes and private config stay unchanged; whitespace passes.
- [ ] Private Microsoft AI activation and native media verification remain
  pending; while-open-only collection remains the user's chosen policy.

Public discovery evidence is in signal-dash-reddit-audit.ow5MiS; source work is
staged in signal-dash-mai-feed.xvCUfz. No private dashboard config/cache,
credentials, paid service, media download, native-app automation, installed
service, OS resource probe, commit or push is included. Full expert/source
continuity, low-noise effectiveness and major-event completeness remain open.

## Browse-only Reddit — October 16, 2026

User decision: keep r/accelerate browse-only, excluding it from Today/Unread.
This is explicit source scope, not a claim that every Reddit post is noise.

- [x] Reproduce old Today/Unread inclusion with an independent source-exclusion
  oracle before changing production policy; preserve the failing evidence.
- [x] Add strict per-source include_in_overview boolean, default true. Opt the
  shared accelerate source out, without changing retention or request identity.
- [x] Apply scope to list/SQL paths, complete paging, badges, scoped flag/source
  deltas, immutable writer handoffs and Today clock invalidation. Keep source,
  Saved, Media, Mail, topic and search semantics unchanged; f cannot opt back in.
- [x] Add 21 regressions covering independent list/SQL membership, same-story
  own-body selection, filtered/saved exceptions, physical versus combined badges,
  warm deltas, all-excluded queues, bound IDs, paging, writer scope, draw cells
  and real keyboard/mouse sidebar navigation in an owned PTY. Initial fixtures
  were corrected to initialize curses drawing constants and read-only capture,
  then to use the production reader-focus name; assertions remain substantive.
- [x] Inspect actual SQL-backed draw-cell renders at 96 and 180 columns: Unread
  says INCLUDED SOURCES, the physical Reddit badge remains independent, and
  Source health explains its exclusion without clipped controls. This is an
  illustrative terminal-cell render, not a native Ghostty screenshot.
- [x] Pass 2,298 full tests on Python 3.14.8 / SQLite 3.53.4 in 145.765 seconds,
  zero skips and inherited ResourceWarning errors; self-test passes. Pass 225
  affected tests on Python 3.12.14 / SQLite 3.53.1 and 3.12.9 / SQLite 3.47.1.
- [x] Check five timed cold-count samples on an owned 50,000-record/28-source
  fixture. Default-included count signatures agree before/after: median 133.23
  versus 133.45 ms. With fourteen browse-only sources, median is 144.84 ms,
  while Today/Unread match an independent excluded-source list oracle. Other
  views/physical badges and the archive stay unchanged; content reads are
  forbidden and body reads remain zero. This finite check is not native latency
  or a long-session memory claim; physical badges still require metadata counts.
- [x] Promote exact tested public bytes; pass all 225 affected tests in the
  checkout in 7.613 seconds plus self-test. Full/cross-runtime/root/render/cost
  source fences agree; nine public files changed in this phase. Unrelated
  public bytes and tracked/new-file whitespace pass their checks.
- [x] Apply only the approved exact r/accelerate private setting. A sanitized
  semantic fingerprint verifies every other parsed setting and unread retention
  is unchanged; config still validates, remains Git-ignored and has mode 0600.
  No private cache or credentials were accessed. Restart (q then relaunch) is
  required; an already-running process is not silently reconfigured.

Work and failing/passing evidence are retained in signal-dash-browse-only.RqtSMb.
No private cache, credentials, paid API, source activation, installed background
service, native Ghostty automation, OS resource probe, commit or push is needed.
Native playback quality and complete release/finance coverage remain separate.

## Direct free company-news coverage — October 16, 2026

The preceding turn made verified progress: Reddit is browse-only in shared and
approved private settings, with 2,298 passing tests. Preserve that policy and
the existing bounded/cancellable media pipeline. The broader goal is not done.

- [x] Make four finite public metadata checks. Meta's official index returns
  16 supplied records, including Muse Spark Open; the Grok API changelog returns
  57 notes, including Grok Voice 3.0. Those recent models are already recognized.
  StepFun's proposed blog index returns an HTTP error: do not add that broken
  endpoint. No article/media, private cache, X login or paid call is involved.
- [x] Identify a separate direct financial-source gap: x.ai's company index
  supplies funding notices not present in its API-only notes. Its captured
  HTML advertises no RSS/Atom alternative. Add a separate optional shared
  company-news source, not a replacement API feed or silent private activation.
- [x] Parse only publisher article cards, preserving their own complete title,
  day and excerpt. Scope links to the exact HTTPS publisher origin, retain
  stable announcement IDs and reject missing/conflicting/unsupported cards
  before a cache commit. Keep whole-index/record/text/depth bounds, cooperative
  cancellation and a one-feed HTML parse to avoid repeated large-token parsing.
- [x] Reuse standard source cadence/backoff, conditional HTTP, snapshot digest,
  serial writer, history, original-item flags and AI/Finance queue membership.
  Finance remains headline hints; do not turn a vague acquisition title into
  a verified event or broaden matching to “joins” without evidence.
- [x] Add 22 regressions for full own-context/Unicode/dates, canonical URLs,
  changed layouts and partial snapshots, complete collections beyond 100 cards,
  bounded parsing/cancellation, HTTP/defaults/304 closure, unchanged imports,
  stable IDs/flags, original-order preservation, Finance membership, parser
  identity and independent diagnostic/output-scope checks. Initial fixture
  failures are retained: use the real 15-second HTTP default, permit omitted
  empty headers, and compare original fields/flags rather than internal snapshot
  positions. A diagnosed indentation error was fixed before any promotion.
- [x] Independently inventory all 87 captured official article cards: every
  title, URL, publication day and full excerpt agrees with production. A finite
  live production/cache pair confirms all fields and a complete row/flag round
  trip; both responses are 279,869 bytes, not HTTP 304. The second inventory is
  unchanged and item writes are forbidden. Dates span November 3, 2023 through
  October 14, 2026. This is supplied-window evidence, not complete world events.
- [x] Add an opt-in two-GET diagnostic for repeatable independent field/cache
  verification, without private config/cache, X credentials or media. Its first
  live attempt stopped before network at the macOS temp-path guard. Supporting
  both platform temp and /tmp fixes that. A new regression also exposed a staged
  repository under /tmp, now explicitly rejected as an output destination.
- [x] Pass 2,320 full tests on Python 3.14.8 / SQLite 3.53.4 in 126.711 seconds,
  zero skips and inherited ResourceWarning errors; self-test passes. Pass 170
  affected checks on Python 3.12.14 / SQLite 3.53.1 and 3.12.9 / SQLite 3.47.1.
  All tested public source/config/benchmark byte fences agree.
- [x] Check five warm captured-index/cache samples: median calling-thread CPU
  is 15.00 ms parse, 3.38 ms preparation and 2.38 ms import for 87 announcements.
  Logical in-memory database pages total 204,800 bytes, excluding journals;
  separate parse Python peak is 1,680,096 bytes, excluding imports/preexisting
  payload. Forty further parses show retained tracked deltas 5,891/7,819/8,163
  bytes at 1/20/40, not a process-RSS or long-session leak claim. Complete fields
  and read/save flags match; no public request is made for these measurements.
- [x] Attest live production byte equality and exact independent inventory/
  probe function equality after the CLI-only output-guard tightening. That
  guard is covered by the final full/cross-runtime runs; no redundant live
  request is needed to retest a local output-path condition.
- [x] Promote only the eight tested files; pass all 170 affected tests in the
  checkout in 4.210 seconds plus self-test. Final public bytes equal the
  full/cross-runtime/cost-tested candidate, unrelated public bytes remain
  unchanged, and tracked/new-file whitespace checks pass. No private source
  activation or configuration change is included.
- [ ] Private activation is a separate user choice; preserve Oracle exclusions,
  while-open-only collection, unrelated config and all existing post state.
  One new question offers the two new optional Microsoft AI/Grok company-news
  sources together, explicitly noting their historical unread backlog. Leave
  existing pending source choices alone rather than repeating them.

Discovery evidence is retained in signal-dash-release-inventory.tAdr6P; staged
code and failing/passing reports are in signal-dash-company-news.KA22Zx. Native
video/input, hours-long resources and complete future financial/release coverage
remain unverified. No source activation, installed service, dependency, native
automation, OS resource probe, commit or push is included in this source phase.

## Linear long-token reader wrapping — October 16, 2026

Preserve Reddit's approved browse-only policy, pending private-source choices,
the terminal theme/controls and the existing bounded media pipeline. This phase
targets measured formatter CPU, not native video playback quality.

- [x] Profile the remaining controller workload with the normal queued writer.
  A generated 30-second trial preserves complete selected bodies, all count
  parity and clean writer/worker shutdown, but still has a 188.786 ms worst
  decoded-key-to-draw turn. Cold page/selection work and CPU contention matter;
  draw work itself peaks at 19.281 ms. This adaptive-input diagnostic does not
  measure time waiting before input decoding or native terminal paint.
- [x] Identify quadratic shrinking-suffix copies in inherited long-word wrapping.
  Keep the original chunk with a local offset, delegating only line-sized
  prefixes to stdlib for identical hyphen and Python-version whitespace rules.
  Cache the last non-whitespace position and scan long trailing whitespace in
  cancellable bounded blocks rather than rescanning each remaining suffix.
  No persistent cache, thread, dependency or scheduling-policy change is added.
- [x] Add eight regressions for full Unicode/token/hyphen/paragraph/default-rule
  output, linear slice/check-input growth and cancellation. The saved baseline
  fails the new cost/cancellation checks. Also fix the complete CPU benchmark:
  its stdlib control previously reused the candidate wrapping implementation;
  the reference now uses the complete independent standard-library wrapper.
- [x] Alternate five complete before/after runs per owned input with independent
  stdlib output equality. A 1 Mi-character token drops from 121.73 to 9.85 ms
  median calling-thread CPU; a pathological nonbreaking-space token drops from
  9,507.48 to 21.28 ms. Ordinary paragraphs are roughly unchanged, 131.23 versus
  133.19 ms. For a 65,536-character token, instrumented slices fall from
  35,237,403 to 133,198 characters. These are finite synthetic inputs, not a
  claim that normal posts or the whole dashboard became twelve times faster.
- [x] Account for the memory tradeoff: the 1 Mi-character token's traced Python
  peak rises from 2,258,957 to 2,589,290 bytes while retaining the original chunk.
  Both release their output; settled tracked deltas are 1,584/64 bytes. This is
  reduced allocation churn, not lower peak process memory or long-run leak proof.
- [x] Compare all cells and style attributes across twelve generated loading,
  complete and error frames at widths 96/180 and heights 20/40. They are equal;
  inspect both diagnostic before/after rasters. These are emulated draws, not
  native Ghostty captures. Pass 50 focused primary-runtime checks and 84 affected
  checks on Python 3.12.14 / SQLite 3.53.1; self-test passes.
- [x] Run the queued-controller follow-up for 30.06 seconds: 348 actions, 18
  searches, nine refresh requests, thirteen imports and full count/body parity.
  All 43 reader jobs settle, with zero unreadable outcomes; the writer closes
  without pending user writes or fatal errors. Cleanup returns to three owned
  descriptors, one Python thread and zero SQLite allocator bytes. Sampled
  caches stay within their existing limits. This adaptive workload still has a
  206.719 ms worst decoded-key-to-draw turn (54.482 ms inclusive page work,
  38.405 ms selection restoration, 1.468 ms draw). It is not a matched-action
  latency improvement or native rendering claim; cold paging remains work.
  The existing session_soak default uses its compatibility writer path; this
  temporary wrapper explicitly installs the normal leased queued writer and
  disables OS RSS/child-resource probes. Do not conflate the two paths.
- [x] Diagnose a separate date-dependent full-suite failure: the October 15
  product-note fixture ages out of Today at UTC October 17. The unchanged test
  passes when only the child clock is restored. Make it await the Sources
  header, select its explicit physical source and verify saves/content on both
  frozen clock sides of that cutoff. Both Python runtimes pass both cases.
  An initial repair awaited a status string overwritten by startup refresh;
  replace it with the same stable header used by neighboring PTY tests.
  No Today/filter/publisher-date runtime behavior is changed.
- [x] Finish the final full strict source-fenced suite: 2,328 tests pass on
  Python 3.14.8 / SQLite 3.53.4 in 133.465 seconds, zero failures, errors or
  skips, with ResourceWarning errors inherited by children. Self-test passes;
  affected Python 3.12 checks and the corrected date-boundary case agree with
  the same final runtime bytes. Only the four intended code/test files differ
  from the saved phase baseline; configuration and unrelated code are unchanged.
  The first sandboxed full attempt cannot bind owned sockets: four player tests
  fail and nineteen local-network checks skip. A separate 38-byte owned Unix
  socket fails with EPERM; the four exact player cases pass with fixture access.
  The next full attempt has zero skips but the single date-dependent failure
  above. Preserve these reports; do not call either failed full run clean.

Owned profiles, before bytes, output parity, diagnostic rasters and test reports
are retained in signal-dash-queued-session.h5NJXM. No private data/config, live
provider call, native app automation, OS RSS probe, source activation, service,
commit or push is required. The broader improvement goal remains active.

## Match the diagnostic writer and reduce polling — October 16, 2026

- [x] Use the production leased queued writer in `session_soak`, not the
  compatibility foreground-write path. Keep the UI query-only with zero
  lock-wait timeout and avoid a second checkpoint owner. Drain accepted writes,
  check writer/worker shutdown and verify badges in a matched final frame.
- [x] Attribute operations only on the creating UI thread. Writer-thread
  commits no longer contaminate an unrelated key's timings. Separate page-key,
  member-load, page-cost and selection spans. Exclude deadline-quit polling
  from key samples and describe adaptive raw-packet timing accurately.
- [x] Disable OS RSS sampling by default and remove child-resource sampling;
  an explicit benchmark option can enable own-PID RSS. No denied native or
  OS-resource probes are retried. Add regressions for default behavior and
  worker/UI attribution. The focused benchmark suite passes 27 tests.
- [x] Reject two isolated paging prototypes after finite paired checks: bounded
  JSON aggregation increases matched draw cost, and cold near-top hint checks
  make many filtered lookups slower. Neither application change is retained.
  Cold metadata/selection reads remain a future performance target, not solved
  by faster draw-only figures or these benchmark corrections.
- [x] Apply the user's six-hour choice to all 47 remote sources in the private
  configuration and enable Microsoft AI/Grok company news. Preserve every
  unrelated parsed setting, source identity, Oracle exclusion and 0600 mode;
  confirm the local file remains ignored. No private cache or credential file
  is read. The runtime loader validates all intervals at 21,600 seconds.
- [x] Add five fixture regressions covering every remote source type, six-hour
  deadline boundaries, immediate forced manual refresh, separate failure
  backoff and headless cadence. Existing startup and failure-retry policy stays
  unchanged; local media stays manual. Restart is required after config edits.
- [x] Time exactly one live forced metadata fetch for each new public source
  through normal worker transport: Microsoft AI 0.505 seconds / 10 records,
  Grok company news 0.387 seconds / 87 records, 0.519 seconds together. This is
  fetch/parse timing, not private archive commits, a whole collection, native
  paint or a latency guarantee. No Gmail, media, account or paid API call runs.
- [x] Verify 97 affected checks on Python 3.12.14 / SQLite 3.53.1 with inherited
  ResourceWarning errors and zero skips/failures/errors.
- [x] Finish 2,335 strict primary-runtime checks on Python 3.14.8 / SQLite
  3.53.4 in 131.490 seconds, with inherited ResourceWarning errors and zero
  skips/failures/errors. Self-test passes. Cross-runtime source hashes match.
  Compared with the saved 2,328-test baseline, only the benchmark, its tests
  and the new cadence tests change public Python bytes; app runtime stays exact.
- [x] Run the final queued-controller diagnostic for 30.07 seconds over 5,000
  generated records and twelve sparse 1 Mi-character articles: 346 actions,
  eighteen searches, thirteen imports and 332 own-body checks. All 43 reader
  jobs settle, six complete and 37 cancel; no unreadable outcomes. Badges equal
  the final recount, sampled caches remain bounded, all actors close, and
  cleanup returns to three owned descriptors, one thread and zero SQLite
  allocator bytes. No OS RSS/child-resource probes run.
  Adaptive key-to-draw median/p95/max are 2.012/49.779/201.848 ms; the worst
  turn includes 109.050 ms inclusive page work and 38.892 ms selection work,
  while drawing is 3.337 ms. These are finite attribution results, not a
  matched-action speedup, independent arrival latency or native paint proof.

The diagnostic output guard rejects an initial `/private/tmp` report path before
fixture creation: this machine's system temporary directory is under `/var/folders`.
Use that allowed directory without weakening the guard. Public fixtures, rejected
source bytes and check reports stay under `signal-dash-page-load.klyTvR`; source
configuration changes are confined to the already-authorized ignored local file.
The generated queued report is under system-temp `signal-dash-probe.akdflkgKww`;
the final audit records its exact location and public source fence.
No app layout/control edit, dependency, daemon, service, commit or push is added.
The broader improvement goal remains active. Impeccable Optimize keeps this pass
measurement-led; it does not establish a dashboard speedup or native graphics proof.

## Yield CPU preparation to foreground read frames — October 16, 2026

- [x] Revalidate the previous turn as progress: the normal queued-writer probe
  and six-hour private-source configuration are verified against the current
  2,335-test public baseline. Keep private config, cache and accounts untouched.
- [x] Distinguish calling-thread CPU from elapsed work: the preceding worst
  page span was 109.050 ms wall but 17.466 ms UI CPU. Test actual reader CPU
  contention before building another SQL shortcut or a larger async UI refactor.
- [x] Reject a first prototype that checks priority on every reader line and
  source record. Its cold-read figures improve, but three alternating mixed
  controller pairs do not consistently improve median/p95 work. Preserve its
  bytes under the owned `v1` folder; do not ship per-line guard overhead.
- [x] Retain one bounded priority window around matched foreground read frames,
  with a guard only at existing two-millisecond worker-yield boundaries. One
  checkpoint uses a two-millisecond timed wait, not a loop waiting for release.
  The UI never waits on the guard. No new thread/cache, SQLite policy, schedule,
  source identity, body, flag semantics or native terminal operation is added.
- [x] Add nineteen contracts for idle/short-burst behavior, nested/multi-thread
  ownership, bounded worker progress, cancellation, full source-row parity,
  1,000 released tokens, invalid epochs/scopes, BEGIN/ROLLBACK failures and
  arrow/save input after priority release. Avoid importing TestCase classes
  into the new test module, which initially duplicated existing tests.
- [x] Alternate five paired cold-read cases per variant and pressure mode over
  5,000 owned records. Busy Today/Unread/physical-source metadata medians move
  from 12.717/13.823/9.454 ms to 5.518/6.504/4.528 ms; all returned row addresses,
  titles, read/save flags and duplicate counts hash identically. Idle medians
  are 4.523/4.914/2.280 versus 4.495/4.807/2.398 ms. These are finite matched
  metadata reads, not native paint, complete application latency or CPU savings.
- [x] Verify all twelve loading/complete/error frames at 96/180 by 20/40 have
  identical cells and style attributes; inspect both before/after rasters.
  These are emulated draws, not Ghostty screenshots. Complete 1 Mi-character
  paragraph/token/hyphen preparation outputs also hash identically; their
  isolated timing samples are not a matched-throughput/native-media claim.
- [x] Pass nineteen new contracts and 159 of 160 affected checks in sandbox.
  The owned local-player IPC fixture cannot find its socket there; rerun only
  that failed fragmented-arrow case with owned socket access and it passes.
  Preserve the initial failed result rather than calling it clean.
- [x] Finish 2,354 strict source-fenced tests on Python 3.14.8 / SQLite 3.53.4
  in 136.996 seconds, zero skips/failures/errors and inherited ResourceWarning
  errors. Pass 143 affected checks on Python 3.12.14 / SQLite 3.53.1 with the
  same source hashes; self-test passes. Only the four runtime files and one
  new contract file differ from the preceding verified Python baseline.
- [x] Run the normal queued controller for 60.05 seconds against those same
  final hashes: 715 actions, 36 searches, eighteen manual refresh requests,
  22 imports, 690 own-body checks and fourteen verified complete large-body
  displays. All 88 reader jobs settle (fifteen complete, 73 cancel, zero
  unreadable), final badges match a full count, sampled caches remain bounded,
  and writer/worker shutdown leaves three owned descriptors, one thread and
  zero SQLite allocator bytes. Read priority is fully released after shutdown.
  No OS RSS or child-resource probe runs. The finite workload has key-to-draw
  median/p95/max 2.516/52.283/240.512 ms, so residual stalls remain explicit;
  its longer duration/work differs from the preceding twenty-second trials.

The first prototype's three adaptive mixed-workload p95 medians are 42.035 ms
before versus 45.930 ms after; its median session maximum improves but one run
still reaches 221.803 ms. The narrower variant's initial twenty-second check
completes 234 actions, ten imports and five verified complete large-body displays,
with all 28 reader jobs settled and correct final badges. It still reaches
137.908 ms maximum key-to-draw work (p95 46.855 ms). Do not convert these separate
adaptive traces into a universal latency win or claim that cold-queue/input
waiting is eliminated. Larger asynchronous metadata reads remain a future
option if the remaining wait justifies the state-handling complexity.

Public before/candidate bytes, finite experiments, rasters and reports stay in
owned `signal-dash-read-priority.XnJ0ff`. Impeccable Optimize keeps this a measured
contention refinement of the existing Operate surface. No private settings,
credential, live provider, native Ghostty automation, OS RSS/child-resource probe,
daemon, dependency, commit or push is touched. The full goal stays active.

## Reuse verified counts on queued body/order refreshes — October 16, 2026

- [x] Preserve the 2,354-test baseline and isolate public before/candidate
  snapshots. No private config/cache, provider, account, native terminal or
  OS resource probe is used. Keep six-hour while-open scheduling unchanged.
- [x] Trace actual queued-controller input/frame/writer boundaries on 5,000
  generated records with a busy 1 Mi-character reader. The worst 205.351 ms
  action spends 0.024 ms decoding, includes a 74.170 ms page load and overlaps
  a 100.439 ms writer count collection. This is not native input-to-paint.
- [x] Add an optional complete-source certificate only when the source is
  smaller than half the configured archive. Compare all count-relevant
  metadata inside SQLite before and after import, including exact REAL values;
  hash only bounded IDs/integer flags. Never read original JSON/summaries for
  the proof, truncate source content or publish pre-commit acknowledgements.
- [x] Require the exact preceding snapshot/session, content commit, scope and
  unexpired Today forecast. Changed/missing rows, reopened notes, filters,
  expiry, unsupported SQLite, oversized metadata or failed proofs keep the
  complete count/forecast path. Main/TEMP custom or changed triggers also
  force fallback; they are neither overwritten nor deleted by a count hint.
- [x] Share the eight existing canonical trigger definitions with setup while
  preserving known upgrade/unknown-definition behavior. Source bodies/order
  still invalidate reader pages and break read-only page-reuse chains.
- [x] Make hints request-owned, not retained on the long-lived Jobs owner.
  Release temporary metadata after successful/failed collection, rolled-back
  imports and uncertain commits that never run a collection callback.
- [x] Add 27 regression contracts with independent full badge/expiry oracles,
  fresh selected-body checks, adjacent doubles, metadata/version/cost guards,
  custom main/TEMP triggers, weak-reference cleanup and unrelated-history
  native-work scaling. All 184 affected strict checks pass on Python 3.14.
- [x] Alternate three six-refresh cases per variant, never concurrent timing
  probes. Median-of-case-median whole transaction plus state collection moves
  from 77.959 to 69.853 ms; corresponding writer CPU is 72.523 to 65.287 ms.
  Source preparation, network and scheduling are excluded. Complete count and
  forecast parity holds; this is a modest fixture-specific improvement.
- [x] Finish 2,381 strict source-fenced tests on Python 3.14.8 / SQLite 3.53.4
  in 131.095 seconds, with zero failures/errors/skips and inherited
  ResourceWarning errors. All 184 affected checks pass on Python 3.12.14 /
  SQLite 3.53.1 against identical public source hashes; self-test also passes.
- [x] Verify identical cells/styles across twelve loading/complete/error
  captures at 96/180 by 20/40, then inspect both before/after rasters. The
  primary interpreter lacks Pillow, so rasterize using the already bundled
  runtime, without installing a dependency. These are not native screenshots.
- [x] Run the final same-byte normal queued controller for 60.10 seconds:
  699 actions, 36 searches, seventeen manual refresh requests, 21 imports,
  673 own-body checks and nineteen complete large-body displays. All 99
  reader jobs settle (27 complete, 72 cancelled, zero unreadable); final
  counts match the complete oracle. Sampled caches stay within their budgets.
  All workers/writer close and priority releases; owned descriptors/threads/
  SQLite allocation return to three/one/zero after cleanup. No OS RSS or
  child-resource sampling is enabled, so this is not all-day leak proof.
- [ ] Continue tracing cold page/snapshot waiting. This workload has median/
  p95/max key-to-draw work of 3.036/44.259/119.996 ms. Its worst action still
  includes an 81.440 ms page load. The adaptive action mix, duration and
  instrumentation differ from earlier traces: do not claim a universal
  latency ceiling or native input-to-paint/video improvement.

Owned reports, public snapshots and diagnostic scripts remain under
`signal-dash-frame-waits.vgjFyr`. Impeccable Optimize keeps this a measured
refinement, not a rewrite, a new persistent cache or a native media speed claim.
The final audit verifies that only four runtime files and the new contract file
differ from the preceding verified public code; private settings and source
cadence stay untouched. This pass is progress, not completion of the active goal.

## Locate remaining cold-page contention; reject regressive shortcuts — October 16, 2026

- [x] Revalidate the 2,381-test public baseline against current bytes and save
  isolated public variants under `signal-dash-member-page.4cjEdL`. Keep private
  config/cache/accounts, native Ghostty and OS resource probes out of scope.
- [x] Attribute the normal queued controller's actual member cursor work.
  In one 112.629 ms turn, 189 cursor steps take 37.475 ms wall but only 0.773
  ms UI CPU. Decode takes 0.856 ms and deduplication 0.722 ms. This supports a
  handoff/contention hypothesis, not a claim that SQLite computes for 37 ms.
- [x] Test a bounded native member packet with complete cursor fallback,
  exact REAL ordering, no original-body reads and fourteen passing contracts.
  Reject it: all nine matched idle/reader/combined-pressure median cases are
  slower across three alternating rounds. Combined-pressure Today/Unread/
  physical-source reads move from 9.614/8.481/5.965 to 11.155/11.125/8.773 ms.
  Correct complete member/flag hashes do not make the optimization worthwhile.
- [x] Test four/eight-millisecond yield windows against the current two.
  Fixed combined-pressure Today/source reads improve, but Unread does not.
  Three alternating actual thirty-second controller pairs reject four ms:
  median-of-run median/p95/max figures are 2.572/44.936/101.213 ms before
  versus 2.632/44.367/133.390 ms after; each paired maximum is worse. Reader
  completions are 9/9/9 versus 9/8/7, with adaptive action mixes, so this is
  not an equal-background-throughput comparison. Keep the two-ms policy.
- [x] Preserve rejected bytes and measurements rather than promoting them.
  Add only opt-in `--attribute-members` to the existing generated session
  probe. It implies operation attribution and measures execute/step/fetch
  wall and calling-thread CPU while preserving exact SQL/bindings/returns.
  No SQL/row/body data is retained. Timing windows remain bounded, worker and
  stopped calls bypass the wrapper, and the original connection always returns.
- [x] Pass eleven new diagnostic contracts and 38 affected strict checks,
  including 1,000 cursor lifetimes and failures during execute/step/caller
  decoding. The CLI rejects non-system-temp output before fixture creation;
  retry its owned diagnostic using the actual macOS temporary directory.
- [x] Finish 2,392 strict source-fenced tests on Python 3.14.8 / SQLite 3.53.4
  in 127.230 seconds, zero errors/failures/skips and inherited ResourceWarning
  errors. All 57 affected checks pass on Python 3.12.14 / SQLite 3.53.1 with
  the same public hashes; self-test passes. Audit confirms that only the
  benchmark, its new helper and eleven-contract test file changed in public
  code. Every application runtime/config file, including the two-ms policy,
  is byte-identical to the preceding verified baseline.
- [x] Run final same-byte default/deep workloads for 20.06/20.11 seconds:
  232/235 actions, 231/232 own-body checks, five complete large-body displays
  each and ten imports each. Both have full badge parity, all 28 reader jobs
  settled, no unreadable body and clean worker/writer shutdown. Default mode
  has no member cursor timings; opt-in mode does. Both end with three owned
  descriptors, one thread and zero SQLite allocator bytes after cleanup.
  No RSS/child-resource sampling runs. Default/deep maxima remain
  124.460/132.234 ms in separate adaptive mixes; these are not a speedup,
  native-render or all-day leak claim.
- [x] Next architectural work: asynchronous metadata page loading with exact
  epoch/scope checks, cancellation and current body/flag semantics. Keep input
  responsive during cold reads; do not weaken matching-epoch safeguards or
  hide stale content behind a new selection header. Implemented and checked
  in the following cold-page work, rather than by either rejected shortcut.

The rejected experiments are not app changes. Impeccable Optimize changed the
next action from packet/sleep tuning to metadata-read isolation. The broader
goal remains active; native media, live-provider coverage and all-day memory
proof are still incomplete. No commit, push, daemon or dependency is added.

## Keep cold metadata off the input thread — October 16, 2026

- [x] Classify the preceding refresh-choice turn as progress: it verified the
  six-hour private cadence, 37 refresh contracts and two read-only public fetch
  timings. This phase preserves those settings and the exact 2,392-test public
  baseline while developing in `signal-dash-async-pages.zt3Soc`.
- [x] Add one read-only metadata owner for cold source/combined/search pages
  and selection bookmarks. Share the existing queries, filters, duplicate
  members and ordering. Guard the UI store against accidental cold-page SQL;
  adopt immutable metadata/address results only inside a matching read frame.
  Health-only changes can reuse rows; data/policy/search/Today changes cannot
  install obsolete work. Shared-page publisher entry keys stay distinct.
- [x] Keep one active, one replaceable pending request and one result. Cancel
  obsolete SQL and keep a duplicated lease until the real reader handle closes.
  Retain the complete current window, including an oversized 150-member
  duplicate group, without truncating it or creating an archive-wide cache.
  Reuse warm partial prefixes and do not restart a job for every move within
  the same requested page window. Search pages load once even with zero cache.
- [x] Use the existing input loop for loading, ready and error states. Never
  display a previous post's body/image under the new header, or treat a loading
  placeholder as read. Freeze already identified flag targets immediately;
  hold at most one unknown-row action, never retarget it, and show cancellation
  after navigation/data changes. Preserve the outgoing read's exact destination.
  Quit drains accepted background commits as well as user writes; a second q
  can cancel an unsubmitted unknown-row action, not an accepted disk write.
- [x] Keep same-body preparation alive but hidden during a metadata-only reload;
  require fresh address validation before reuse. A changed body/source/selection
  still cancels it. A generated three-second probe caught the earlier excessive
  cancellation; do not hide that loss of complete large-article displays behind
  a faster placeholder acknowledgement.
- [x] Add 29 direct transport/controller contracts: held reads with live input,
  exact flags and receipts, epoch races, source replacement, sanitized/latching
  errors, manual retries, matched searches, complete groups, pinned adoption,
  lease/connection cleanup, shared-link entries and retained same-body layouts.
  Fix rapid action/filter handoffs before promotion. Existing PTY fixtures now
  wait for the selected view's real metadata, not old terminal output or a
  loading list mistaken for an empty search; their exact save/read/undo and
  complete-body assertions remain. A repeated held-reader Save check passes.
- [x] Pass 2,421 strict source-fenced checks on Python 3.14.8 / SQLite 3.53.4
  in 136.746 seconds, with zero failures/errors/skips and inherited
  ResourceWarning errors. Pass all 156 affected checks on Python 3.12.14 /
  SQLite 3.53.1 in 5.021 seconds with identical public Python/config hashes.
  Self-test passes. Inspect six rendered loading/ready/error states at 96/180
  columns; these are GridWindow captures, not native Ghostty screenshots.
- [x] Run a final same-byte 20.07-second generated stress sample with 5,000 rows,
  eight sources and sparse 512-Ki-character articles: 345 adaptive packets,
  18 searches, 17 imports, 326 own-body checks and 26 complete large-body checks.
  All 61 article jobs settle (33 complete, 28 cancel), none is unreadable;
  badge parity and writer/worker shutdown pass. Cleanup returns to three owned
  descriptors, one thread and zero SQLite allocator bytes. No OS RSS or child
  resource probe, personal cache, account or live-provider call is used.
  First-draw p95 is 16.998 ms; metadata-ready p95 is 28.964 ms and complete-reader
  p95 is 40.978 ms for the measured surviving requests. New input replaces an
  unfinished readiness measurement. This sample overlaps another test process
  and is not a matched speedup, independent input arrival, native paint/FPS,
  public-network result or all-day leak proof.
- [x] Recheck the authoritative root fence and apply only the thirteen reviewed
  runtime/test/documentation files. All workspace Python/config bytes match
  the full candidate gate. The workspace's 156 affected primary-runtime checks
  pass in 6.144 seconds with no skips/errors/failures; self-test and whitespace
  checks pass. A separate final 20-second workspace workload verifies 305 own
  bodies and 36 complete large-body displays, exact badges and clean shutdown
  (three descriptors, one thread, zero SQLite allocator bytes). No private
  config/cache or polling cadence is changed. Native Ghostty remains unverified.

The prototype failures and generated reports remain in the isolated phase;
no failed candidate was promoted. Impeccable Optimize kept the incumbent
layout/theme and required measured loading/ready/error evidence. Native media,
live-provider coverage, low-noise curation and sustained resource verification
remain part of the active broader goal. No commit, push, dependency, paid API,
daemon, provider activation or private-configuration change is included.

## Public source-health recheck — October 16, 2026

- [x] Verify that the private configuration still has 48 sources, with all 47
  remote sources at 360 minutes. Preserve startup checks, failure backoff,
  immediate selected-source/group manual refresh and while-open-only syncing.
  Do not change the public defaults, Gmail, credentials or private cache.
- [x] Check the four free expert feeds through the production transport and
  parser with isolated in-memory cache round trips. Boris, Thariq, Pete and
  Mollick each supply 20 readable dated posts. Their observed windows span
  9.148, 8.191, 5.984 and 1.726 days respectively. This snapshot does not justify
  larger limits, but is not a complete timeline or future-burst guarantee.
- [x] Run the existing opt-in model-notes diagnostic for Mistral, DeepSeek,
  Claude, Cohere and MiniMax models. All 320 supplied entries match independent
  publisher inventories and pass complete cache round trips. Preserve the
  three MiniMax month-only dates without inventing publication days. No parser
  repair is justified by this check. Keep its report under the owned temporary
  `signal-dash-source-check.udmlgu` directory, not in the repository.
- [x] Disprove a potential NVIDIA coverage gap before changing sources: the
  configured `releases.xml` snapshot includes both press and blog entries,
  including the October 15 Nemotron Super VL/Bolt announcement. Do not assume
  a feed's URL limits its contents, add a duplicate blog feed, or replace it
  with a narrower tag archive that currently omits that announcement.
- [x] Fetch one snapshot each from Simon's agentic-engineering Atom and
  claude.dev RSS. Independently compare every supplied title, link and date
  with production output; all 30 and 16 entries match. All have nonempty,
  distinct bodies and preserve every field through an isolated cache round
  trip. Newest supplied timestamps are October 16 and October 15 respectively.
- [x] Pass 50 affected refresh/curation/expert/model contracts on Python 3.14.8
  with inherited ResourceWarning errors. No runtime or source settings change
  in this phase; the previously verified 2,421-test runtime remains intact.

The measured public calls in this phase take roughly 0.2–1.6 seconds per source;
this is a finite network/parser/in-memory-cache observation, not manual-refresh
UI completion, a group-wide deadline, native responsiveness or a future SLA.
Worker admission, multiple fetches and disk writes can add time. Public HTTP
fetches retain their individual 20-second elapsed deadlines. Healthy supplied
inventories do not prove all-topic coverage or that no major release can be
missed. No paid X, Oracle, installed service, account, media download, commit or
push is involved. The broader goal remains active.

## Verify indirect financial-headline omissions — October 16, 2026

- [x] Classify the preceding source-health pass as progress: it completes twelve
  public checks and disproves the duplicate-NVIDIA-feed hypothesis. Check the
  next coverage risk rather than repeat the same healthy requests.
- [x] Compare current primary announcements with the literal financial rules.
  Mistral's [Emmi acquisition](https://mistral.ai/news/accelerate-ai-native-industry/)
  and Cohere's [Aleph Alpha business combination](https://cohere.com/blog/cohere-and-aleph-alpha-sign-agreement)
  have indirect headlines without the current financial trigger words. These
  are Finance-queue omissions, not failures to ingest either AI announcement.
- [x] Force one production metadata refresh for each source with no private
  cache: Mistral supplies 90 posts in one request; the existing Cohere composite
  supplies 31 in two requests. Both indirect headlines are present but get no
  financial label. Cohere's explicit AISLE acquisition headline is a positive
  control and receives the existing acquisition label.
- [x] Test the excerpt-only hypothesis before implementing it. Mistral supplies
  no text field at all for the Emmi item; Cohere's supplied excerpt lacks the
  business-combination language in its article. Merely scanning those excerpts
  cannot fix these two cases. Correct the earlier recommendation and replace
  the pending question; do not present an excerpt feature as verified coverage.
- [x] Reproduce all three queue memberships in an isolated in-memory cache on
  Python 3.14.8, with exact verified headlines and explicit diagnostic bodies.
  Both list and native-SQL paths include all three in AI updates and only the
  explicit acquisition in Finance. Body reads remain zero and original
  contents/read/save/hide flags remain unchanged. Keep this characterization
  under `signal-dash-finance-context.ZEyH2V`, not as a passing coverage contract
  or a root test that requires the omission to persist.
- [ ] Resolve the collection policy: capped, cached follow-up text checks on
  official announcement pages can inspect missing context, but add article-HTML
  requests. Headline/excerpt-only collection keeps the current request scope
  and cannot cover these cases. Broad company-news feeds also include marketing
  and merchandise; moving them wholesale into Finance would add noise.

No runtime, private source configuration, polling interval, schema or user flags
change in this diagnostic phase. The existing runtime remains unchanged; the
new evidence changes the next implementation decision. No paid API, media,
Oracle, service, commit or push is involved. The broader goal remains active.

## Lossless inline-video transport — October 16, 2026

- [x] Classify the preceding financial audit as progress: verify two indirect
  headline omissions, disprove the excerpt-only remedy and leave the expanded
  collection policy awaiting user choice. Keep that policy, six-hour source
  cadence, private config/cache, Gmail and paid X unchanged in this phase.
- [x] Inspect the current mpv options and installed Ghostty 1.3.1 version;
  compare the primary Kitty compression/chunking contract and matching tagged
  Ghostty decoder source. This establishes format support, not native playback.
  The old exact Downloads clip path no longer exists; do not search unrelated
  personal files or substitute a claim of testing that clip. Use generated RGB
  and silent mpv clips under `signal-dash-video-compress.Y3dGXW` instead.
- [x] Compress only large direct RGB uploads selected for dispatch, using
  independent level-one ZLIB streams and standard `o=z` chunk headers. Retain
  exact pixels, first-header metadata, one-axis aspect placement, cursors,
  control ordering, source cadence/resolution and the two scoped image slots.
  Never compress obsolete queued frames, add frame history, change modes,
  use shared memory, install a dependency or persist a video cache.
- [x] Sample spread-out chunks before full raster work. Keep tiny, already
  compressed, indirect and usually incompressible uploads unchanged; require
  at least 10% real payload savings. A favorable sample is not sufficient.
  After an ineffective full trial, keep only a playback-local one-second retry
  deadline and immediately forward original frames; never sleep or retain
  pixels for that retry. A noisy or misleading sample cannot enlarge output.
- [x] Add fourteen contracts for exact RGB/metadata parity on both placement
  axes, chunk/base64 boundaries, single-packet uploads, sample misses, local
  nonblocking retry state, malformed RGB, header bounds, deferred compression,
  immutable active uploads, two-slot cleanup and finite tracked allocation.
  Extend three existing independent decoders to understand compressed streams
  while retaining complete RGB-size, no-interleaving, no-raster-leak and
  cleanup checks. Real mpv before/after frames have identical RGB hashes.
- [x] Correct two new fixture mistakes before promotion: use an exact 256-byte
  header rather than an insufficient padding guess, and `0.2` rather than the
  duration spelling rejected by installed ffmpeg. Rerun both failed cases;
  preserve the subsequent passing pixel/ownership/control checks. Do not print
  full megabyte frame values when an identity assertion fails.
- [x] Run five serial mixed-order before/after pairs on each generated input.
  Grid/pattern upload bytes fall about 99%/95%; random RGB stays unchanged.
  Moving-pattern parser/handoff/hash CPU rises from 4.580 to 8.120 ms/frame;
  noisy input rises from 4.610 to 6.112 ms. The deliberately misleading sample
  is 4.643/5.155 ms/frame with the retry guard. This is a CPU-for-transfer trade,
  not a lower-total-CPU claim. Decoding/painting in Ghostty is not measured.
- [x] Run three serial real-mpv pairs on the same two-second generated clip
  through a 3-MiB/s owned pipe. All pairs complete 9/60 image uploads, with
  8,313,548/3,521,586 output bytes, the same 1,382,400-byte peak decoded-RGB
  reference storage and clean deletion of both slots. First complete upload is
  about 293/217–225 ms from launch. These are transfer completions under an
  artificial sink budget, not native FPS, input-to-paint or audio-sync results.
- [x] Inspect both actual-mpv decoded pixel previews: identical 640×360 RGB
  SHA-256, the same 106-column constraint and no extra row constraint. There is
  no layout, theme, copy or control redesign. Over 20/120 generated frames,
  tracked retained Python bytes are 46,853/47,165, with a 3.55-MB peak. Inputs,
  imports, mpv and terminal/GPU memory are excluded; this is not all-day proof.
- [x] Finish the exact final source-fenced full suite after strengthening the
  portrait/landscape metadata assertion: 2,435 tests pass on Python 3.14.8 /
  SQLite 3.53.4 in 133.944 seconds. All 116 affected checks pass on Python
  3.12.9 / SQLite 3.47.1 in 18.640 seconds. Both runs have zero skips, failures
  or errors, inherited ResourceWarning errors and identical public source
  fences. The candidate self-test and whitespace checks pass.
- [x] Promote only the seven reviewed files. All 278 public Python/shared-config
  hashes match the final full/cross-runtime gates in the working checkout.
  Its 116 affected checks pass in 21.314 seconds with no skips/errors/failures;
  its self-test and whitespace checks pass. Shared source settings and every
  unrelated public file remain byte-identical to the pre-change snapshot.

Impeccable Optimize kept the change tied to the measured terminal-transfer
bottleneck and required lossless/control/resource evidence before promotion.
No failed candidate is promoted. Native Ghostty smoothness/audio and long-session
resources remain unverified, and the broader goal stays active. No external
source request, account, daemon, private-setting change, commit or push is added.

## Linear duplicate-group aggregation — October 16, 2026

- [x] Classify the preceding lossless video pass as progress and leave it
  unchanged for native review. Inspect the next backend cost in an isolated
  public-source copy under `signal-dash-dedup-cost.DX2EPv`; never read a private
  cache or add source/media requests for this experiment.
- [x] Verify that duplicate aggregation repeatedly copies and serializes all
  prior members on each arrival. Accumulate members and the last destination,
  then build each group's aggregate metadata once. Copy an already-grouped
  leading membership once, without flattening later grouped inputs. Preserve
  every eligible member, first-result order/content/media precedence, source
  link order, complete flags and ungrouped object identity. No row is dropped,
  truncated, cached in a new persistent structure or assigned a new identity.
- [x] Add eleven regression contracts, including 150 seeded reference-parity
  cases, repeated aliases, empty/pre-grouped leads, full source links, release
  revisions, shared entry keys, mail exclusions, input immutability and exact
  serialization counts. A deterministic metadata-access budget enforces linear
  work without timing assertions. The lazy SQL-backed case keeps 240 eligible
  members, reads no bodies during grouping and confirms view-scoped
  read/save/hide changes without touching the browse-only source or originals.
- [x] Correct the new queue fixture's lowercase boolean strings to the exact
  `True`/`False` strings produced by the validated config loader. Rerun that
  failed case and all eleven contracts; no production policy is changed to
  accommodate the fixture. Correct a mistyped existing unittest class name.
- [x] Run five serial mixed-order before/after pairs per fixture on Python
  3.14.8. The final 50/500/1,500/3,000-member group medians are respectively
  1.045/0.176, 74.002/1.800, 667.032/5.391 and 2,575.797/10.097 ms of thread CPU.
  Every complete output hash matches and every input remains unchanged.
  At 1,500 members, traced Python peak falls from 534,364 to 419,106 bytes;
  retained output is 130,603/126,971 bytes. Inputs and imports are excluded.
- [x] Measure common-case tradeoffs instead of extrapolating large-group wins:
  4,000 distinct posts are 18.504/18.205 ms; 2,000 pairs are 24.684/24.410 ms.
  Treat both as approximately unchanged, not guaranteed speedups. Pair-heavy
  peak grows from 2,149,136 to 2,222,896 bytes; retained output is effectively
  unchanged at 1,907,262/1,907,142 bytes. Remove a first candidate's per-group
  tuples, which had retained an extra roughly 128 KB in this measurement.
  Keep both measurement reports; only the final candidate is eligible to ship.
- [x] Compare actual before/after draw cells, styles and line counts across
  twelve 96/180-column cases; all are identical. This is a reference text
  surface, not native terminal painting or media-raster proof. Run 2,446 full
  tests on Python 3.14.8 / SQLite 3.53.4 in 135.818 seconds and 237 affected
  checks on Python 3.12.9 / SQLite 3.47.1 in 7.939 seconds. Both gates have zero
  failures, errors or skips, inherited ResourceWarning errors and the exact
  same 279 public Python/shared-config hashes as the measurements and rendering
  comparison. Candidate self-test and four-file whitespace checks pass.
- [x] Promote only the four reviewed files. The working checkout passes all
  237 affected tests in 6.945 seconds with zero failures, errors or skips and
  inherited ResourceWarning errors. Its self-test and whitespace checks pass.
  All 279 public Python/shared-config hashes match the full/cross-runtime
  candidate gates; unrelated original public files remain unchanged.
- [ ] Follow up separately on URL identity: globally removing generic `source`
  and `ref` query parameters can merge distinct generated destinations.
  This is a demonstrated rule-level risk, not an observed user-cache merge.
  Changing only the helper leaves stored `_story_url` and queue keys stale;
  a safe derived-metadata migration and startup-I/O checks are required.
  No canonicalization or cache/schema version changes are mixed into this pass.

These measurements cover generated in-process metadata aggregation and traced
Python allocations, not native input-to-paint, provider refresh duration,
process/GPU RSS or all-day leak behavior. No UI layout, polling cadence,
private config, finance collection policy, account, service, commit or push is
changed. The broader goal remains active.

## Cancellable legacy-summary startup — October 16, 2026

- [x] Classify the previous duplicate-group change as progress: faster complete
  aggregation, eleven new contracts and exact 2,446-test public-byte gates.
  Trace the remaining URL-identity migration prerequisite rather than silently
  changing cached canonical keys. Verify that the current normal disk startup
  repairs legacy summaries before curses opens, on the input owner.
- [x] Reproduce that ownership violation with a new failing test, then defer
  normal writable-disk summary repair to the existing leased cache writer.
  Capture only immutable physical source IDs from its frozen catalog. Finish
  repair before starting the writer session or collecting its first snapshot;
  never display incomplete queue membership or certify partial counts.
- [x] Add cooperative checks at entry, between rows and before each source's
  final commit. Closing the writer signals cancellation and interrupts its
  current SQLite statement. Observed cancellation rolls back the current
  source's derived updates; already completed sources may retain valid derived
  repairs. Original JSON, item IDs, ordering, flags and HTTP state do not change.
  Keep bounded-memory streaming, existing durability and the cache lease until
  the actual writer connection closes. No extra worker or persistent cache.
- [x] Preserve the first pre-view navigation key but keep quit readable while
  the initial snapshot is absent and no item action has been accepted. Do not
  bypass pending accepted user writes in an established session. Keep the
  existing loading copy, layout, source configuration, colors and key mapping.
- [x] Add fourteen contracts for initial/mid-source/pre-commit cancellation,
  warm zero-body/zero-write checks, correct-thread repair, complete snapshot
  publication, unchanged originals/flags/source state, frozen source IDs,
  query-only/private-memory fallbacks, safe failure and retry, SQLite interrupt
  and live lease retention after zero-timeout close. One owned PTY process
  sends Right then q during a held repair and verifies normal exit, closed
  connection, stopped writer, no warnings and unchanged cache rows.
- [x] Catch an unadmitted-pin leak in the candidate's new invalid-callback
  validation. Its regression fails before moving validation into the existing
  guarded admission path; the failed case then passes with no writer started
  and exactly one pin release. No failed candidate is promoted.
- [x] Run five serial mixed-order before/after pairs with generated 250/2,000
  post caches (about 2.5/19.4 MB). For immediate quit, first-input medians are
  315.547/12.957 and 2,423.778/13.293 ms; exit is 396.167/15.101 and
  2,512.764/15.155 ms. The candidate can cancel unfinished derived work; these
  are not equal-complete-work CPU comparisons or native input-to-paint times.
- [x] Also wait for complete views, preserving all source data/state. The
  250-post ready median is 332.457/340.465 ms and 2,000 is
  2,452.525/2,557.561 ms. Total readiness is slightly slower, not faster;
  the improvement is input availability/cancellation during that work. In the
  separate 250-post allocation sample, traced Python peak is
  7,466,360/7,500,898 bytes and post-GC retained is 629,997/624,424 bytes.
  That includes reference frames/closed handles but excludes imports and input
  cache; it is not process/GPU RSS or a sustained-leak result.
- [x] Correct the diagnostic reference window to honor requested input timeouts
  rather than waking every millisecond. The earlier allocation attempt exceeded
  its tracing deadline, so profile a separate smaller fixture instead of
  weakening a production test. Keep the earlier samples separate and rely only
  on the final complete measurement report and its 280-file source fence.
- [x] Rasterize and inspect actual loading/ready text cells at 96 and 180
  columns. Ready cells, styles and reference PNG bytes match before/after,
  including the selected post's own complete body. Loading shows q Quit and
  no partial rows/counts. The font/palette are explicitly reference rendering,
  not native Ghostty pixels. Bundled Pillow produces only local review PNGs;
  no dependency is installed or added to the app.
- [x] Pass 2,460 full tests on Python 3.14.8 / SQLite 3.53.4 in 140.248 seconds
  and 116 affected checks on Python 3.12.9 / SQLite 3.47.1 in 4.106 seconds.
  Both have zero failures, errors or skips, inherited ResourceWarning errors
  and exact 280-file public source fences matching the final measurements and
  reference renders. Candidate self-test and five-file whitespace checks pass.
- [x] Promote only the five reviewed files. The working checkout passes all
  116 affected checks in 3.865 seconds with zero failures, errors or skips and
  inherited ResourceWarning errors; its self-test and whitespace checks pass.
  All 280 public Python/shared-config hashes match the full/cross-runtime
  candidate gates and the final measurements/renders. Other original public
  files remain byte-identical to the pre-change snapshot.
- [x] Follow up with the actual conservative URL-identity rule and derived-key
  migration, completed in the following phase. This prerequisite changes neither
  canonicalization nor schema or summary/projection versions. Initial
  schema/index setup and small startup preference/state queries still precede
  the UI; this is not a claim that every
  possible startup cost or native device behavior is solved.

Impeccable Optimize/Polish kept the work tied to measured input blocking and
required cancellation, loading/failure/recovery and rendered-state evidence.
No private cache/config, provider request, source cadence, finance collection
policy, paid API, account, service, commit or push is changed. The broader goal
remains active.

## Preserve destination distinctions and migrate real caches — October 16, 2026

- [x] Classify the preceding refresh-choice turn as progress: confirm all 47
  private remote sources already use six hours, pass five cadence contracts,
  and measure one free public Techmeme refresh at 0.231 seconds for fifteen
  posts including an owned temporary-cache import. That is not private archive
  or native-paint timing. This identity phase changes no source or cadence.
- [x] Verify the actual 280-file public baseline before working in the isolated
  `signal-dash-story-policy.4KUcoM` candidate. Keep the user's dirty/untracked
  checkout, private cache/config, credentials and unrelated files unchanged.
- [x] Replace lossy URL guesses with a pure destination-key helper. Preserve
  generic source/ref fields, HTTP versus HTTPS, www, trailing slash, ordinary
  fragments, query order/repeats/encoding and empty delimiters. Retain only a
  small tracking-key removal convention and scheme-specific normalizations.
  Reject malformed ports, userinfo, controls and whitespace from grouping.
  Consult RFC 3986 comparison guidance and Python's parser limitations; do not
  add redirects, network probes, publisher rules, caches or dependencies.
- [x] Keep complete duplicate membership, source links, flag rules and linear
  aggregation. Open Original and Copy Link use the leading displayed record's
  exact original URL, not a normalized key or the last duplicate's URL. Keep
  revision fingerprints and explicit shared-page publisher IDs independent.
- [x] Migrate summary v1 to v2 and queue projection v2/v3 to v4. Recognize only
  known owned index shapes; retain custom indexes. Valid direct destinations
  use compact metadata; platform external targets recover their cached
  originals once. Bad/unknown summaries use the existing complete repair.
  Retain valid date/media/filter projections when compatible. Stream one record
  at a time and retain cancellation/rollback on the existing leased writer.
  Standalone derived repair leaves original JSON, addresses, positions, flags,
  timestamps and HTTP state unchanged, including saved/hidden rows.
- [x] Reject an early candidate that eagerly repaired every old source during
  refresh. The first full run exposes nine failures and two errors: corrupt
  original replacement, protected legacy metadata, bounded history work,
  fingerprint restoration and old alias expectations. Remove the eager scan;
  use an indexed compatible v1/v2 publisher-ID predicate instead. Existing
  shared-page splitting can annotate its internal entry key, but retained old
  destination metadata stays explicitly pending, not falsely certified as v4.
  All eleven exact failed cases then pass. Do not weaken corruption, old-body
  preservation or protected-history work limits to accommodate the prototype.
- [x] Freeze a fixed-size destination hash for reads from cached metadata and
  compare it against the current queue key/version on the writer. Reject a
  changed or missing member atomically before acknowledging a grouped read.
  Capture needs no SQL/body access; packets contain no raw private URL. Keep
  Save/Hide/manual-Unread semantics and confirmation-after-commit unchanged.
- [x] Add twenty-four focused contracts: URL positive/negative distinctions,
  original Open/Copy targets, real old index/summary shapes, metadata-only and
  platform repair, saved/hidden flags, corrupt fallback, source-atomic cancel,
  bounded headless identity/split behavior and stale/fresh grouped receipts.
  The owned PTY case runs the real cached controller, moves between formerly
  merged posts, checks each displayed own body, activates both arrow-selected
  original-link actions without external side effects, and verifies only the
  departed post is marked read. Its first bootstrap had an escaped-newline
  syntax error; correct the fixture and rerun the exact case, which passes.
- [x] Catch a copied-suite import boundary: two CLI subprocess tests launch
  from the working checkout and import its old runtime against candidate
  indexes. Pin all five child launches in that test file to the tested module's
  directory. Both failed cases then pass from the original checkout, and the
  final verifier explicitly inherits and records the candidate working
  directory for child imports. Do not call the mixed-version run clean.
- [x] Investigate one Python 3.12 rapid-navigation observation failure rather
  than silently retrying the suite. Eight serial paired runs reproduce it
  twice on the unchanged baseline and never in the candidate. A bounded trace
  captures all forty j/twenty k events and final requested row 20, while q
  cancels its pending metadata page and the old statistic still says the last
  painted row 35. Make that test record the current requested ordinal and
  empty/loading frame instead of a stale last-painted title. Retain exact
  final destination, read-count and rebuild limits. The exact corrected case
  passes; no application navigation behavior changes for this test repair.
- [x] Finish 2,484 tests on Python 3.14.8 / SQLite 3.53.4 in 131.547 seconds
  and all 416 affected checks on Python 3.12.9 / SQLite 3.47.1 in 18.519
  seconds. Both have zero failures, errors or skips, inherited ResourceWarning
  errors, the tested working directory inherited by children and the same
  283-file public source fence as final serial measurements/reference renders.
  Candidate self-test and whitespace checks for all 21 reviewed files pass.
- [x] Repeat five serial mixed-order pairs per mode over authentic generated
  250/2,000/8,000-record old caches (about 2.7/21.7/87.0 MB). Full-view medians
  are 40.797/93.577, 51.213/500.443 and 155.768/1,994.718 ms before/after.
  This is a one-time correctness cost: the old build does not migrate and
  incorrectly merges these distinct destinations. In the 8,000-record ready
  case, first input is 41.304/173.604 ms including 0.847/153.415 ms schema
  setup; immediate-quit exit is 42.927/181.600 ms. Quit cancels the remaining
  repair, with source-atomic rollback. All original data/flags/state hashes
  stay equal, and every writer stops with its real connection closed.
  Preserve earlier timing attempts separately; a short self-test overlaps the
  setup of one diagnostic series. Only the final `serial-*` series, without
  co-running checks, supplies these figures and the source-fenced gates.
- [x] In separate 250-record traced/narrow samples, Python peak is
  1,331,838/1,374,169 bytes and post-GC retained is 559,927/632,790 bytes.
  That includes fixture frames/closed handles but excludes imports and the
  input cache; it is not process/GPU RSS or a sustained-leak result. Paired
  immutable read captures over 1/50/500 identical target sets take
  0.0019/0.0049, 0.0509/0.1995 and 0.5066/1.9815 ms; committed 500-member
  flags take 3.6057/5.0736 ms. The guarded packet is 60,161 bytes, with one
  indexed point read per target, no raw private URL and body/summary access
  denied. This is the writer's callable cost, not queue-to-native-confirm time.
- [x] Rasterize actual loading/ready draw cells at 96/180 columns and inspect
  the reference PNGs. The newly independent second destination is visible,
  counts reflect all distinct records, and the selected own complete body is
  intact. Loading has q Quit with no partial item list. The font/palette are
  explicitly reference rendering, not native Ghostty screenshots. No visual
  layout, theme, mouse or key mapping is changed by this phase.
- [x] Promote only the 21 reviewed files after checking the exact baseline for
  conflicts. All 416 affected checks pass in the working checkout in 19.337
  seconds on Python 3.14.8 / SQLite 3.53.4 with inherited ResourceWarning errors
  and zero failures, errors or skips; its self-test passes. All 283 public
  Python/shared-config hashes match the full/cross-runtime gates, final serial
  measurements and reference renders. The other 264 original public files
  remain byte-identical to the saved baseline; both reviewed docs agree.

The conservative policy can leave repeats behind unverified aliases. It cannot
undo earlier overwritten content or infer which historical read flags were
wrong; no automatic flag reset is attempted. Schema/index setup still precedes
the UI. Native Ghostty input/graphics/audio, the real private archive and
sustained process-memory behavior are not established by generated fixtures.
The broader goal remains active; finance article-text collection still awaits
the existing policy choice. No daemon, paid call, account, commit or push is
added, and no denied native automation or OS-resource probe is retried.

## Attribute browsing waits before changing imports — October 16, 2026

- [x] Classify the destination-identity phase as progress, not completion of
  the broader goal. Verify its 283 public Python/shared-config hashes against
  the 2,484-test full gate and 416-test working-checkout gate before taking a
  fresh public-only snapshot. Preserve the dirty/untracked checkout.
- [x] Exercise the normal leased queued writer with generated 5,000- and
  15,000-record archives, eight sources, 50 ms adaptive action pacing and sparse
  512 Ki-character articles. Separate thirty-second runs complete 22 imports
  each, 449/876 own-body checks and 49/83 complete large-body checks, with no
  unreadable reader outcomes. Key-to-first-draw p95/max are 15.678/51.690 and
  14.010/290.924 ms; draw maxima are 18.670/10.155 ms. These are instrumented
  controller diagnostics, not independent native input/paint measurements.
- [x] Trace a separate 15,000-record run without retaining payloads. Its
  215.156 ms filter-change window uses 4.714 ms of UI-thread CPU. It overlaps
  a queued Refresh operation (200.405 ms), its flags collection (14.152 ms)
  and a subsequent view snapshot collection (60.578 ms, including 59.974 ms
  of count work). The upsert span is 173.563 ms inside the Refresh operation.
  These spans overlap or start before the key window: do not add their whole
  durations or nested CPU samples. Snapshot availability waits behind source
  writes; drawing alone does not explain this observed delay.
- [x] Reject, rather than promote, an isolated guarded UPDATE-FROM shortcut
  for large existing-row imports. Fourteen prototype contracts cover native
  fields, flags, duplicate packets, fallback paths, triggers, bind/statement
  bounds and source-atomic rollback. A failing late-error contract catches
  the prototype's CTE-first implicit-transaction mistake before correction;
  the corrected prototype passes. No such prototype defect reached the app.
  Three serial mixed-order pairs over 1,875 generated rows retain identical
  complete data/state hashes, but median import CPU worsens from 74.670 to
  78.525 ms for body changes, 80.569 to 87.936 ms for membership changes and
  70.621 to 78.230 ms for new rows. Extra complexity brings no measured gain.
  Retain the rejected source and reports outside the repository.
- [x] Add only whole-key UI-thread CPU attribution to the opt-in session
  diagnostic. Include unwrapped owner-thread work, keep the sample tail bounded,
  retain the session maximum and do not sum inclusive operation spans. Six
  contracts cover wall/CPU separation, nested spans, idle/stopped windows,
  replaced packets, bounded retention and worker exclusion. Extend the actual
  generated-controller contract to match CPU/wall sample counts. Normal app
  runtime, input pacing, write/acknowledgement rules and UI remain unchanged.
- [x] Verify the final metric in a separate thirty-second 15,000-record run:
  541 actions, 28 searches, 21 imports, 122 silent image placements, 478 own-body
  checks and 83 complete large-body checks. All seventy reader jobs settle
  (33 complete, 37 cancelled, zero unreadable). Its worst filter turn is
  272.527 ms wall, 5.033 ms UI-thread CPU and 0.986 ms drawing; the 528 paired
  CPU/wall samples agree. All workers and the writer close; final badge parity
  holds. Cleanup leaves three descriptors, one thread and zero reported SQLite
  allocation. OS RSS and child CPU sampling stay off. This is not a speedup,
  native-media validation or sustained-leak guarantee.
- [x] Pass 2,490 full tests on Python 3.14.8 / SQLite 3.53.4 in 133.943
  seconds and 44 affected checks on Python 3.12.9 / SQLite 3.47.1 in 9.615
  seconds. Both have zero failures, errors or skips, inherited ResourceWarning
  errors and the same 283 public source hashes as the final metric diagnostic.
  Candidate self-test and all four reviewed-file whitespace checks pass.
- [x] Promote only the four reviewed files after checking the unchanged root
  baseline. All 44 affected checks pass in the working checkout in 9.474
  seconds on Python 3.14.8 / SQLite 3.53.4, with zero failures, errors or skips
  and inherited ResourceWarning errors; the root self-test passes. All 283
  public source hashes match the candidate gates and final metric run. The
  other 282 original source/config/document corpus files stay byte-identical;
  rejected SQL helpers are absent. Final whitespace checks pass.

Impeccable Optimize required measurement and rejection of the slower prototype.
The next runtime target is view-snapshot availability during long source commits,
not a claimed rendering fix. No private cache/config, provider request, refresh
cadence, finance article-text policy, daemon, paid call, account, commit or push
changes. Native Ghostty/video and long-session memory behavior remain unverified;
no previously denied native or OS-resource probe is retried. The goal stays active.

## Prepare both filter modes on the existing writer — October 17, 2026

- [x] Classify the preceding diagnostic turn as progress. Revalidate its exact
  283-file root public-byte fence, 2,490-test full gate and 44-test affected gate
  before working in owned public-only snapshots. Preserve private data and the
  user's large dirty/untracked checkout. Root remains unchanged through the
  rejected experiments and candidate checks.
- [x] Reject a separate bounded read-only count owner. It passes the held-write
  regression and 137 affected checks, including cancellation, real handle/pin
  closure and no early flag acknowledgements. But the broader three-pair
  generated comparison worsens filter median/p95 from 12.312/211.442 ms to
  17.021/256.812 ms, with a 256.812 ms first-filter median. Independent counts
  still hand off to separately versioned metadata under commit churn. Keep
  those sources and reports in `signal-dash-view-reads.PHjrPY`, explicitly
  rejected; do not promote the extra owner or its generic worker machinery.
- [x] Carry normal and All Posts counts in the existing writer's immutable
  snapshot. Select a still-valid mode locally in `Writes.want` and when applying
  a matched committed receipt. Preserve the exact session/item/content epoch,
  configured rules, author preferences and Today forecasts. No new connection,
  thread, table, network call, durability rule or optimistic flag edit is needed.
  Each mode keeps the existing 1 MiB count-metadata cap; this is not a total
  process-memory or native-statement allocation limit.
- [x] Keep one source-filter projection and story-group pass for the paired
  native count query. Maintain both modes through targeted flag deltas and
  complete body/order-only source proofs. Retain per-mode date boundaries and
  full fallback on expired clocks, policy/membership changes or failed proofs.
  Do not reuse an absent/expired alternate or merge an unconfirmed data epoch.
  The UI still pins its exact read frame and releases it before output/input.
- [x] Let the existing work-limit contracts reject an early two-scan draft.
  Its 35 failures include duplicate count/forecast work and a new unrelated-
  history scan. Share the paired count/forecast collections and preserve every
  original query-count, native-work and fallback assertion. Extend only three
  forecast spies to forward the batch keyword. The injected second targeted
  failure remains post-commit: acknowledge the real save, discard its failed
  snapshot and recover by observing, never by replaying the write.
- [x] Return paired expiry times in native SQLite columns, not JSON REAL
  round-trips. This avoids introducing fractional-timestamp rounding into a
  previously native path. Integer-only badge encoding stays bounded. The new
  precision contract matches the original native oracle exactly.
- [x] Add thirteen contracts: local no-query/no-admission switches, delayed
  background refreshes in WAL and rollback journals, pending Save semantics,
  actual f/Right controller flow at 96/180 columns, full opposite-mode count
  and boundary oracles across flags/duplicates/source changes/mutes, quoted
  bindings, body/summary read denial, independent expiry/backward-clock/policy
  rejection and native fractional boundaries. The exact held-write test fails
  against unchanged original source and passes on the candidate. Preserve that
  red report rather than assuming the old path was slow from inspection alone.
- [x] Compare three serial mixed-order pairs with 15,000 generated records,
  eight sources, sparse 512 Ki-character articles and 50 ms adaptive raw-key
  pacing. Completed filter median/p95 fall from 15.785/259.669 ms to
  2.1155/5.107 ms; the first-filter median falls from 2.808 to 1.143 ms.
  Median run-wide p95/max fall from 19.033/259.669 to 10.913/85.330 ms. One
  candidate run still reaches 153.357 ms overall, and its worst filter reaches
  24.194 ms. Adaptive completed filter draws are 29 before and 54 after: these
  are instrumented packet-at-getch-to-first-draw results, not independent
  arrival-rate, native-paint or fixed-work throughput measurements.
- [x] Across candidate runs, check 51 imports, 298 silent image placements,
  1,046 own-body displays and 184 complete large bodies, with zero unreadable
  reader outcomes. Final badges match full committed counts; all workers/writer
  close. Every cleanup reports three descriptors, one thread and zero SQLite
  allocation. Sampled SQLite allocation maxima are 7,313,776 before and
  10,980,768 bytes after: the paired aggregation trades temporary native memory
  for response time. These samples are not allocator high-water marks or
  process/GPU RSS. OS RSS/child CPU sampling remain off; no all-day leak claim.
- [x] Pass 2,503 full tests on Python 3.14.8 / SQLite 3.53.4 in 136.576 seconds
  and 268 affected checks on Python 3.12.9 / SQLite 3.47.1 in 14.550 seconds.
  Both have zero failures, errors or skips, inherited ResourceWarning errors
  and exact 284-file public-byte fences matching the final measurements.
  Candidate self-test passes. Rasterize and inspect actual 96/180-column
  controller cells with the selected own body, All Posts mode, item focus and
  bottom actions intact before the held refresh commits. Font/palette are
  reference rendering, not native Ghostty screenshots; no visual theme or
  control mapping is changed.
- [x] Catch and remove one added EOF blank line in the new test file before
  promotion. Preserve the first successful gates/timings separately; repeat
  the full/cross-runtime checks, original red contract, serial comparisons and
  reference renders on the final exact 284-file source. Use only the final
  reports/`final-pairs` series for the figures above. Reference PNG bytes stay
  identical. Final self-test and seven-file whitespace checks pass.
- [x] Promote only the seven reviewed files after checking the exact preimage.
  The working checkout passes all 268 affected checks in 11.409 seconds on
  Python 3.14.8 / SQLite 3.53.4, with zero failures, errors or skips and inherited
  ResourceWarning errors. Its self-test and seven-file whitespace checks pass.
  All 284 public source hashes match the final full/cross-runtime gates,
  measurements and reference renders; the other 280 original source/config/
  documentation corpus files remain byte-identical. Rejected read-owner code
  is absent. Only the reviewed changes are applied; no commit or push follows.

Impeccable Optimize rejected the slower owner; Polish kept the existing layout,
focus and complete-content states intact. Broader native input/video/audio and
long-session process-memory behavior remain unproven. Private cache/config,
source cadence, finance article-text policy, accounts/services and denied native
or OS-resource permissions stay unchanged. No commit or push is made. The broader
goal remains active.

## Bound final video output after the player exits — October 17, 2026

- [x] Preserve the completed filter-mode work and six-hour while-open source
  cadence. Recheck all five refresh scheduling contracts; manual `r` still
  bypasses the periodic interval for the selected source or collection.
- [x] Reproduce a remaining stop-delay bug with generated noisy RGB and real
  mpv 0.41.0 through an owned 100-KiB/s sink. The player exits within 100 ms
  after `q`, but the original relay flushes obsolete frame data for over three
  seconds. The fixture releases its slow sink after three seconds to bound
  the counterfactual; this is not native terminal repaint or audio timing.
- [x] Give final output a 100 ms grace period after player EOF. Then finish the
  current Kitty APC packet and cancel the unfinished upload with the existing
  two scoped image deletions, as allowed by Kitty's deletion protocol. Do not
  send a queued replacement or truncate a packet to return early. Preserve
  full normal-playback writes, pixels, rate, placement and raw input controls.
- [x] Keep a one-second final-packet deadline as well as the existing inactivity
  deadline. A sink making continual but negligible progress must not keep the
  UI waiting indefinitely. Stalled cleanup retains the existing visible retry
  guidance and terminal/child ownership rules. No socket, thread, persistent
  cache, frame queue or dependency is added to the application.
- [x] Add seven regression tests: fast EOF pixel/hash/placement preservation;
  bounded slow drain; ST split between ESC and backslash; continually advancing
  unusable output; unaffected ongoing playback; owned-writer `q`; and real-mpv
  `q`. Reference accounting requires valid complete packets, cancellation rather
  than a falsely complete image, no raster text, freed owned slots and an
  unrelated image left intact. Owned fixtures check sink mode restoration,
  closed reader thread and reaped player. Five cases fail against the original
  relay, with no errors or skips, and all seven pass with the fix.
- [x] Compare three serial mixed-order pairs with the same generated noisy
  clip, real mpv and slow owned pipe. Median `q`-to-return changes from
  3,040.153 to 164.138 ms; maxima change from 3,073.791 to 165.946 ms. Every
  player is reaped and reference accounting ends with no partial packet,
  active upload or owned image/placement. The new relay cancels one obsolete
  upload per run instead of falsely marking it complete. These results do not
  measure bytes already in a native terminal, Ghostty FPS or audio sync.
- [x] Pass 2,510 full tests on Python 3.14.8 / SQLite 3.53.4 and 128 video/cadence
  checks on Python 3.12.14 / SQLite 3.53.1. Both gates have zero failures, errors
  or skips, inherited ResourceWarning errors and exact public-source fences.
  Four socket-based checks initially lacked sandbox access; rerunning only
  those cases with owned-local-socket permission passes without weakening tests.

The eligible patch is limited to terminal_video.py, test_video_stop.py, README.md
and this log. Exact public-source fences cover 285 files; the 283 other original
source/config/documentation files must remain unchanged on promotion.

Impeccable Optimize kept this change tied to measured stop latency; Polish
preserved the existing interface and checks packet boundaries and return paths.
Native Ghostty smoothness, audio sync, native repaint latency and all-day
process/GPU memory remain unverified. Private cache/config, source settings,
credentials, finance article-text policy and denied native/OS-resource probes
are unchanged. No commit or push is made. The broader goal remains active.

## Verify supplied financial and release headlines — October 17, 2026

- [x] Revalidate the applied video-stop phase: all 285 public source/config
  hashes still match its 2,510-test build. Classify that turn as progress, not
  completion of the broader goal. Do not repeat denied native or OS probes.
- [x] Make one production MiniMax news-metadata request. It supplies nine
  records, including its August 26 first-half financial-results announcement,
  which receives the existing earnings label. A sandbox DNS failure precedes
  the permitted public read; it is not an upstream feed outage.
- [x] Replay those supplied public titles/dates/URLs with generated diagnostic
  bodies in an owned in-memory cache. The list and native Finance queues both
  contain that earnings item, while AI updates contains all nine. Native counts
  succeed with original-data reads denied; the BodyStore has zero misses.
  Viewing leaves original rows unchanged, and a read flag survives an identical
  replay. This does not verify publisher article bodies or archive completeness.
- [x] Run the existing opt-in Grok news diagnostic against its current official
  index. One 279,869-byte request supplies 87 entries dated November 3, 2023
  through October 14, 2026. The independent publisher-card inventory matches
  production titles, links, dates and excerpts, and every field survives the
  isolated cache round trip. The finite HTTP/parser/cache check takes 0.310
  seconds, not a manual-refresh UI deadline or a continuity guarantee.
- [x] Pass 112 related source, financial-rule, unread-retention, expert-window
  and six-hour-cadence checks on Python 3.14.8 / SQLite 3.53.4, with inherited
  ResourceWarning errors and zero failures, errors or skips. Their exact public
  source hashes match the last full gate. No runtime repair is warranted by
  these supplied snapshots; preserve the current request scope and source list.

Evidence is under the owned `signal-dash-finance-headlines.OcgwcA` phase. The
previously established indirect-headline omissions still await the existing
article-collection policy choice; this pass does not resolve or bypass it.
Healthy supplied inventories are not proof of complete financial/model coverage.
Native Ghostty/video/audio and sustained process/GPU memory remain unverified.
Only this evidence log changes. Private config/cache, credentials, six-hour
polling, source activation, article/media reads, accounts and services remain
unchanged. No commit or push is made. The full goal remains active.

## Ten-minute owned-controller resource check — October 17, 2026

- [x] Classify the preceding public-source audit as progress and verify its
  exact current tree before starting. Freeze all 285 public source/config
  files and the documentation in an owned temporary checkout. No production
  source, private configuration, account or provider request is changed.
- [x] Run the existing controller workload for 600.2 seconds with 5,000 generated
  posts, eight sources, 250 ms adaptive packet pacing and twenty-four sparse
  512-Ki-character articles. Use real workers, search, imports, SQLite and sips;
  GridWindow and silent image placement do not render native Ghostty pixels.
  The fixture's five-minute cadence is not the user's six-hour source setting.
- [x] Keep Python allocation tracing and owner-work attribution enabled; leave
  OS RSS and child-resource sampling off. Guard the RSS helper against calls,
  retain full ten-second samples and use the harness's network prohibition.
  An initial attempt stops because the temporary progress reporter lacks
  fileno(); correct only that helper and delegate the existing output fd.
  Preserve the failed attempt separately; it is not a dashboard regression.
- [x] Exercise 2,334 actions, 118 searches, 58 manual refresh gestures, 73 imports
  and 900 silent image placements. Verify 2,767 own-content displays and 593
  complete large-reader displays. All 413 reader jobs settle: 348 complete,
  65 cancel, zero unreadable. Every sampled derived/image/queue/worker bound
  holds and final incremental badge counts equal the full committed oracle.
- [x] Verify clean writer/worker shutdown: no pending or fatal writer state,
  stopped writer with its connection closed, one remaining Python thread and
  zero reported SQLite allocator bytes. Four descriptors remain at the
  harness checkpoint, including the still-open measurement log. The owned
  fixture directory is removed; native terminal/GPU handles are not measured.
- [x] Record sixty samples: traced Python allocations range from 7,894,626 to
  19,152,224 bytes, and sampled SQLite allocations from 4,403,760 to 13,556,480
  bytes. Post-resource-close forced-GC traced allocations are 2,457,035 bytes,
  predominantly retained grid cells/timing buffers and other harness data.
  Tracing starts after seeding; these are not total RAM, allocator peaks or a
  proof of zero leaks. Snapshot reports themselves retain measurement data.
- [x] Record instrumented generated-key-to-first-draw median/p95/max of
  15.944/22.456/79.335 ms. Parent CPU is 174.238 seconds, excluding helper CPU.
  Tracing and assertions add overhead; this is neither an untraced speedup nor
  independent-arrival/native-paint/video timing or normal production CPU usage.
- [x] Confirm that the frozen and working public bytes stay identical to the
  latest 2,510-test build through the run. Pass all 33 workload-tool contracts
  with ResourceWarning errors enabled. No dashboard defect is established by
  this finite fixed-working-set run, so no runtime patch follows it.

Evidence is under `signal-dash-long-session.KReF1Z/attempt-2`. Impeccable Optimize
keeps this pass measurement-led; no layout, theme or controls are changed.
The native generated-video demo question is asked once and remains separate
from this non-native workload. The existing article-collection policy choice
is still unresolved. Native gestures/video/audio, whole-process/GPU memory,
all-day behavior and complete future source coverage remain unproven. No
denied native or OS-resource probe is retried. Only this log changes; no
private data/settings, service, paid API, commit or push is involved. The full
goal remains active.

## Capped official financial-article context — October 17, 2026

- [x] Record the user's approval for capped, cached official-article reads.
  Start with the two demonstrated omissions: Mistral News's exact official RSS
  identity and Cohere Blog's official composite index, only in AI labs & APIs.
  Other sources remain headline-only; a per-source `financial_articles = false`
  disables these optional reads without changing polling settings or groups.
- [x] Allow at most two new article attempts per supported source refresh,
  512 KiB decoded HTML per page, two seconds per request and a four-second
  optional-work budget. Reuse the existing cancellable source transport/owner;
  no new background thread, service, account, paid API or classifier is added.
  Exact HTTPS publisher routes reject foreign hosts, credentials, ports,
  query strings and redirects. No linked image/video/report/script is fetched.
- [x] Inspect only the first article's first 4,000 text characters, excluding
  navigation, scripts, sidebars, footers and recognized related-story regions.
  Use the existing financial rules plus explicit merger/business-combination
  language. These remain explainable hints, not verified financial events.
- [x] Persist compact URL/title/version-bound results in the existing source
  state: seven-day successful/no-match reuse, six-hour minimum failure retry,
  maximum 64 entries and 64 KiB per supported source. Do not store fetched HTML
  or extracted text. Preserve feed bodies, source membership and user flags.
  Commit the cache through the normal serial writer, including unchanged
  snapshots; failure/rollback cannot acknowledge an uncommitted result.
- [x] Test retry fairness at the actual six-hour boundary: unchecked entries
  precede expired attempts, so two permanently failing pages cannot consume
  every refresh. Retain bounded expired check metadata for scheduling, not as
  a fresh label. Duplicate candidate addresses consume only one request.
- [x] Add a versioned compact queue projection and extend the two covering
  indexes without rewriting original item rows. Finance badges/pages use native
  metadata SQL, not body reads. Preserve exact known-index upgrade/rollback
  safety; old v4 rows get the already-correct empty default without a reproject.
- [x] Distinguish Article match from Headline match in the existing reader.
  Impeccable Clarify keeps the meaning explicit without layout/control changes.
  Inspect generated 96- and 180-column reader images with distinct original
  bodies; these are offline draw-cell renders, not native Ghostty screenshots.
- [x] Verify the two previously missed official pages live: neither title
  matches, while both article leads produce acquisition hints with original
  bodies unchanged. These bounded reads take 0.574 and 0.766 seconds in one
  finite run; this is not a network-latency or complete-coverage guarantee.
- [x] Verify one production cold metadata/prepare/cache refresh per source in
  an owned in-memory database. Mistral supplies 90 items and Cohere 31; each
  follows exactly two permitted article links, all within the page caps, with
  zero article failures and native/list Finance parity without queue body reads.
  The latest checked articles are technical and add no extra financial labels;
  older indirect announcements advance only as the capped checks progress.
- [x] Pass the initial 2,545-test full gate and self-test on Python 3.14.8,
  with ResourceWarning errors and no failures/errors/skips. Then add the retry
  fairness/duplicate-address regressions; pass all 102 related checks on Python
  3.14.8 and bundled Python 3.12.14 before the final complete gate below.
- [x] Retain an independent 5,000-record/28-source generated queue probe:
  native/list membership agrees, count/page membership reads zero bodies,
  warm badges issue zero SQL, and bounded metadata caches stay within limits.
  Its timing is synthetic queue work, not native input or all-day RAM evidence.
- [x] Reproduce an expired fixed-date Today fixture on the untouched previous
  build before changing its test clock. No production Today/date logic changes.
  Earlier headless player-socket failures pass with owned-local-socket permission;
  do not weaken their assertions or retry native UI/OS-resource probes.
- [x] Pass the final 2,547-test complete regression gate after the fairness
  change on Python 3.14.8 / SQLite 3.53.4 in 148.946 seconds, with inherited
  ResourceWarning errors and zero failures, errors or skips. All 102 related
  checks also pass on Python 3.12.14. No runtime source changes during that gate.

The user reports that the generated video demo looked good. Record that native
playback feedback without claiming measured FPS, all controls/audio modes or
all-day GPU/process memory; playback code is unchanged. Evidence is under the
owned `signal-dash-financial-articles.tubEnB` phase. Only the intended runtime,
tests and documentation differ from the last verified public-source corpus.
Private configuration/cache/credentials, source activation and six-hour polling
are not edited; no service, paid API, commit or push is made. The expanded
article policy is resolved for this phase, not a guarantee of complete future
financial/model coverage or completion of the broader improvement objective.

## Embedded-media controls and gallery prefetch — October 18, 2026

- [x] Preserve the working Kitty/TCT/GPU video player and the image-file transport.
  Add a reader toolbar whose Play button dispatches through the existing video
  action, not another player or automatic playback. No source/polling changes.
- [x] Share toolbar ordering and complete hitboxes between text, styles and
  mouse input. Show Prev / position / Next for galleries; dim and ignore the
  impossible end action. Keep Left/Right for panes and bottom Open/Copy actions;
  bracket shortcuts remain scoped to post content. Freeze deferred media clicks
  against the seen item, including while writer/metadata work is pending.
- [x] Add Expand/Fit (`e` in the post reader) without changing the compact
  52-column/16-row default. Use the reader's actual width/height, reserve context
  and footer space, and constrain only one image axis. Reuse the same prepared
  PNG and active article body: enlargement adds no request, conversion or body
  reload. Reset enlargement on a different post or Comments; retain it while
  advancing through that post's gallery. Scrolling still clears graphics.
- [x] Prioritize the selected gallery image and its immediate next/previous
  neighbours, then nearby post thumbnails. Keep the three-job/two-active-worker
  and eight-entry/24-MiB prepared-cache limits. Derive one stable three-image
  interest window before filtering cache hits or free slots, so admitted work
  is neither cancelled on the next frame nor backfilled across a whole gallery.
- [x] Retain failure isolation: a bad image collapses its reserved slot and
  disables enlargement without disabling context, other gallery images, Play
  or navigation. Do not introduce retries, terminal queries or network I/O on
  the input/render thread.
- [x] Add a disposable generated media demo with landscape/portrait/square
  previews, a silent six-second clip and an intentionally missing image. It
  uses temporary fixtures and an in-memory cache; no accounts, feeds or usual
  cache are opened. `python3 benchmarks/embedded_media.py` runs it.
- [x] Pass 21 new regressions covering actual controller mouse/keyboard paths,
  flag preservation, source/Comments isolation, cached-body reuse, gallery
  bounds, failed/short previews, complete hitboxes and aspect-preserving
  geometry. An owned curses PTY also exercises the real disk writer, SGR
  press/release, gallery prefetch, sips conversion, enlargement without another
  conversion, scrolling, resize and footer navigation.
- [x] Use the visual review to catch a no-op enlargement in short/narrow
  readers. Disable Expand unless the reader offers a larger row/column budget;
  keep Fit active after an expanded reader becomes short or fails. Cover the
  keyboard path, disabled styling and a real PTY resize/collapse. Fix the old
  toolbar-style fixture's enabled expectation without weakening its style check.
- [x] Inspect generated 96/180-column compact, expanded, short, failed, video,
  Comments and text-only layouts. Impeccable Harden/Polish informs clear labels,
  disabled states and failure recovery while retaining the terminal's inherited
  theme. These draw-cell/protocol reference images are not native screenshots.
- [x] Pass all 2,566 tests on Python 3.14.8 in 138.942 seconds with inherited
  ResourceWarning errors and no failures/errors/skips; the self-test also passes.
  All 65 focused media/reader/feed regressions pass on bundled Python 3.12.14.
- [x] Pass the final 2,568-test gate after the no-room enlargement fix on
  Python 3.14.8 in 138.427 seconds, with inherited ResourceWarning errors and
  zero failures/errors/skips. All 67 focused checks also pass on Python 3.12.14.
  No runtime/test changes occur during this final complete gate.
- [x] Run the actual generated demo with ffmpeg, sips and mpv in an owned PTY:
  exercise gallery selection/enlargement, click Play, observe an actual Kitty
  RGB frame, stop with q, and reach the failed-image context without exiting.
  The successful run removes its temporary fixtures on normal exit. Two earlier
  recorder/harness attempts fail before product assertions and are retained
  separately; they are not native UI or product-error findings.
- [x] Compare the public-source corpus with the last verified phase: only
  this media runtime, tests, demo and documentation change. The video relay,
  image helper/transport, shared source config and finance work are unchanged.

The evidence directory is `signal-dash-embedded-media.faxyeV`. This phase does
not add a browser, generic embed scraping, high-resolution video prefetch,
another background service or a new persistent cache. Actual native Ghostty
painting and the new controls' physical mouse/keyboard feel still require user
review; the user's existing positive video feedback is not a new FPS test.

## Retain conflicting publisher-ID records before consolidation — October 18, 2026

- [x] Respect the source-expansion freeze. Use only generated fixtures and an
  already captured public Bedrock XML response; do not open the private cache,
  enable a source, change polling or introduce a grouped/ranked UI.
- [x] Reproduce two lost notices: 276 XML records contain 275 distinct complete
  records, but the old ID policy retains only 273. The Llama 4 and Writer
  Palmyra notices reuse a GUID, page, title and date while differing in body.
- [x] Detect conflicting records within a complete RSS/Atom snapshot and keep
  fixed-size version evidence. Retain exact-duplicate coalescing and ordinary
  single-ID edit identity. Detect the same conflict in identified JSON inputs
  during source-worker preparation, before handing off immutable cache packets.
- [x] Resolve known collision families by indexed complete-record evidence.
  Preserve IDs and independent flags through reordering, narrower windows and
  feed-query changes. Do not infer an independent event from a record version.
  Retain unknown historical state separately rather than guessing its flags.
- [x] Keep the input path's existing exact cached addresses. Synchronous raw
  actions resolve the requested variant, reject unseen variants and require
  complete version evidence for ambiguous IDs. Stale pre-split read receipts
  cannot acknowledge newly discovered records.
- [x] Catch an additional cache-reference case after the first green complete
  run: re-caching an explicit unmatched historical row could update a sibling
  variant instead. Exact current-source cache addresses now bypass publisher
  inference. Test both full-body and lazy-body-reference paths, including which
  row actually receives the write and preservation of its saved state.
- [x] Upgrade only the known dashboard-owned identity-index shapes using
  metadata, not original article reads. Keep bounded lookup outputs, immutable
  sidecars, atomic rollback on metadata rejection and the no-Python-article-
  decode cache-owner boundary. Normal summaries gain only fixed-size evidence,
  not another body copy or a background service.
- [x] Catch an image-only regression in the new tests: media enrichment consumes
  a temporary preview field, so retain a fixed-size image-evidence hash instead
  of losing the distinction during preparation. Rebind known variants after
  existing Reddit body cleanup; media fetching and rendering are unchanged.
- [x] Replay the real captured public XML through fresh and simulated
  pre-upgrade caches. Both retain 275 records, including both model notices.
  The migrated read/saved Writer record keeps its old ID and flags; the recovered
  Llama notice remains unread in the actual AI-updates queue. Its 274 unread
  rows correctly exclude the one already reviewed notice.
- [x] Exercise dense generated families of 100, 1,000 and 5,000 records sharing
  one publisher ID. All survive; seven narrow-refresh medians are about
  0.16–0.17 ms at each size in this local probe. These are cache-subsystem
  timings, not process RAM, native terminal latency or provider measurements.
- [x] Pass the final 2,591-test suite on Python 3.14.8 in 138.113 seconds with
  inherited ResourceWarning errors and zero failures/errors/skips. The self-test
  and diff checks pass. All 87 focused collision, identity, shared-link and
  feed-media checks also pass on bundled Python 3.12.14. No runtime/test files
  change during this final complete gate; the new file has 22 regression cases.

Evidence is in `signal-dash-feed-collisions.ATvzwu`. The standalone consolidation
prototype remains experimental. Metadata grouping quality, historical overlap,
private-cache validation and native Ghostty behavior are not established by
this ingestion fix. No new network requests or paid services are used.
