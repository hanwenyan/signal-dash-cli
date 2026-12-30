# Signal Dash CLI

A local-first, three-pane feed reader for Ghostty. It combines RSS/Atom feeds,
publisher news and API changelogs, optional read-only Gmail, images and local
media, using your terminal's existing theme.

## Quick start

You need Ghostty and Python 3.11 or newer, with Expat 2.6.0 or newer. There are
no Python packages to install.

```bash
git clone https://github.com/hanwenyan/signal-dash-cli.git
cd signal-dash-cli
./dashboard.py
```

The first launch needs no accounts or keys. The shared configuration covers AI
labs, API release notes, developer blogs, Hacker News, Techmeme and investor
news. Posts and your read, saved and hidden marks stay on your computer, in
`dashboard.sqlite3`.

## Controls

| Key | Action |
|---|---|
| `Tab`, `←` `→` | Move between panes |
| `↑` `↓`, `j` `k` | Select or scroll |
| `Enter` | Open the item, run a reader action or play video |
| `/` | Search this view. `Esc` cancels, an empty search clears it |
| `n` | Next unread post, also from the reader |
| `m` | Mark read or unread |
| `c` | Caught up: mark this post and everything above it read. Asks first if new posts arrived above |
| `M` | Mark everything in this view read. Press `M` again to confirm |
| `s`, `x` | Save, hide |
| `z` | Undo the last hide, `c` or `M` of this session |
| `o`, `y` | Open the original link, copy it |
| `f` | Show or hide posts matched by your filters |
| `i` | Source health |
| `r` | Refresh |
| `?`, `q` | All controls, quit |

Each post takes two lines: the headline, then the rest of it with the source and
age. The mouse works too. Moving to another item marks the previous one read.
Windows narrower than 96 columns, such as a phone terminal, show one pane at a
time: tap a source or post to open it, and tap `‹` to go back. The smallest size
is 30×8.

## On your phone

`phone_server.py` serves the same posts as a web page made for a phone: the top
stories of the day first, then everything else. Swipe right to mark read, swipe
left to save, pull down to update. In an open post, swipe right to go back.
**Look** switches between a calm and a terminal style.

```bash
./phone_server.py             # http://127.0.0.1:8787, this computer only
tailscale serve --bg 8787     # HTTPS, your own Tailscale devices only
```

On the phone, open the `https://` address it prints in Safari, then Share, then
Add to Home Screen. It runs beside the dashboard or without it, and updates the
feeds while the dashboard is closed. Mail and local media are never served. See
[the reference](docs/REFERENCE.md#phone-page).

## Add your own sources

```bash
cp dashboard.toml dashboard.local.toml
```

`dashboard.local.toml` is ignored by Git and replaces the shared file, so later
changes to `dashboard.toml` are not picked up automatically.
`./dashboard.py --check-sources` lists shared sources you do not have. Restart
the dashboard after editing.

```toml
[[sources]]
id = "example"            # Keep it stable: read and saved marks use it.
title = "Example blog"
type = "rss"
url = "https://example.com/feed.xml"
group = "Daily brief"
refresh_minutes = 60
```

Useful options for a source:

- `paused = true` stops fetching but keeps its cached posts readable.
- `include_in_overview = false` keeps it out of Today and Unread.
- `unread_days = 30` marks unread posts read this many days after publication. 30 is the default; `0` keeps them until you read them. Saved posts are never touched.

The [reference](docs/REFERENCE.md) covers filters, topic collections, Gmail,
local media, SEC filings and each built-in source.

## When a source stops updating

`!` marks a failing source, and the status line names the one that has been
silent longest. Press `i` for its last success and last error. A source that has
failed for days usually means the publisher changed or closed the page, so
retrying does not help. Cached posts stay readable.

Reddit ended its RSS feeds in November 2026, so the shared Reddit source is
paused.

## Other commands

```bash
./dashboard.py --feed 'https://example.com/feed.xml'   # Read a feed without configuring it.
./dashboard.py --json items.json                       # Read local {source,title,body,url} objects.
./dashboard.py --refresh-once                          # Collect feeds without opening the UI.
```

## Develop

```bash
./dashboard.py --self-test
python3 -m unittest
```

[docs/REFERENCE.md](docs/REFERENCE.md) describes caching, paging, refresh limits
and measurements. [CHANGELOG.md](CHANGELOG.md) lists what changed and what is still missing.

## License

[MIT](LICENSE)
