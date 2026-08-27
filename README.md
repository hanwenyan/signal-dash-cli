# Signal Dash CLI

A local-first, three-pane feed reader for Ghostty. It combines RSS/Atom feeds,
optional read-only Gmail, Reddit comments, images, and local media while using
your terminal's existing theme.

## Quick start

Requirements: Ghostty and Python 3.11 or newer. There are no required Python
packages.

```bash
git clone https://github.com/hanwenyan/signal-dash-cli.git
cd signal-dash-cli
./dashboard.py
```

The shared configuration starts with public Reddit and Techmeme feeds, so the
first launch needs no accounts or credentials. Content and read/save/hide state
are cached locally in `dashboard.sqlite3`.

## Add your own sources

Create a private local configuration before editing sources:

```bash
cp dashboard.toml dashboard.local.toml
```

`dashboard.local.toml` is ignored by Git and automatically takes precedence.
Add as many source blocks as you want, then restart the dashboard.

### RSS or Atom

```toml
[[sources]]
id = "example"
title = "Example feed"
type = "rss"
url = "https://example.com/feed.xml"
```

Reddit communities work without OAuth through their public feeds:

```toml
[[sources]]
id = "local-first"
title = "r/LocalLLaMA"
type = "rss"
url = "https://www.reddit.com/r/LocalLLaMA/.rss"
```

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
poster thumbnails for compatible video links.

### Let an agent configure it

Give a coding agent this repository and the feeds you want with this prompt:

> Create or update `dashboard.local.toml`. Start from `dashboard.toml` if the
> local file does not exist. Add the RSS or Atom sources I name using short,
> stable IDs. Never write credentials, tokens, or OAuth client secrets into the
> repository. Run `./dashboard.py --self-test` when finished.

Use `./dashboard.py --config /path/to/config.toml` when you want a separate
configuration instead of the automatic local override.

## Controls

- Click or use `Tab`/`Shift-Tab` to move between Sources, Items, Post, and Comments
- `←`/`→` or `h`/`l`: move between panes and reader actions
- `↑`/`↓` or `j`/`k`: select or scroll within the focused pane
- `Enter`: focus an item, activate a reader action, or play video
- Mouse wheel: navigate or scroll the pane under the pointer
- `/`: filter the selected source or view; submit an empty search to clear it
- `s`: toggle saved; `m`: toggle read; `x`: hide
- `o`: open the original link; `y`: copy its complete URL
- `v`: play video; `1`/`2`: select Kitty raster or TCT character video
- `r`: refresh; `?`: full help; `q`: quit

Moving to another item marks the previous item read. Item rows use fixed status
columns: `●` unread / `·` read, `★` saved, and `▣` image / `▶` video.

During video playback, `Space` pauses, arrows seek, and `q` stops playback and
returns to the dashboard. Kitty video stays in the preview pane; mpv's TCT
driver takes over the terminal.

## How content works

- **Today**, **Unread**, **Saved**, **Media**, and **Mail** are live views over
  source caches rather than duplicate data.
- Exact destination URLs are deduplicated across feeds after common tracking
  parameters are removed. Fuzzy headline matching is intentionally excluded.
- Images render automatically through Ghostty's Kitty graphics support. Gallery
  posts show `GALLERY 1/N`; use Left/Right in the reader to change images.
- Video posts fetch only a poster thumbnail and play on demand.
- Reddit comments load on demand from the thread's Atom feed and remain cached
  for the session.
- Failed sources retain their last cached items.

Optional Reddit OAuth can improve comment access when anonymous feeds are
blocked:

```bash
export REDDIT_CLIENT_ID='...'
export REDDIT_CLIENT_SECRET='...'
export REDDIT_USER_AGENT='signal-dash-cli/0.1 by u/your_username'
./dashboard.py
```

## Other inputs

Load one or more feeds without changing the configuration:

```bash
./dashboard.py --feed 'https://example.com/feed.xml'
```

Load local JSON containing `{source,title,body,url,image,video}` objects:

```bash
./dashboard.py --json items.json
```

## Verify

```bash
./dashboard.py --self-test
python3 -m unittest -v test_dashboard.py
python3 dashboard.py --diagnose-input  # inspect raw scroll/click events
```
