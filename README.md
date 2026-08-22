# Ghostty dashboard spike

This opens a local-first, three-pane feed reader that inherits Ghostty's
foreground/background colors. Sources come from `dashboard.toml`; item read,
saved, and hidden state persists in `dashboard.sqlite3`.

```bash
cd /Users/hanwenyan/Claude/Projects/HWYLMT/ghostty-dashboard
python3 dashboard.py
```

`mpv` is installed. Press `v` on the **AI bubble — video test**
item to play it through Kitty graphics.

Controls:

- Click to focus/select or activate the reader's explicit action buttons
- Double-click an item to read it
- Mouse wheel: navigate or scroll the pane under the pointer
- `Shift`-drag: use Ghostty's native text selection
- `Tab`/`Shift-Tab`: move forward/backward through Sources, Items, Post, and Comments
- `←`/`→` or `h`/`l`: move directly between Sources, Items, and Reader
- `↑`/`↓` or `j`/`k`: move within the focused pane
- `u`/`d`: page the post preview up/down
- `Enter`: read the selected item in-app or play its video
- `m`: toggle read/unread
- `s`: toggle saved
- `x`: hide the selected item from dashboard feeds
- `o`: always open the selected link
- `y`: copy the complete original URL
- `v`: play an item's video
- `t`: toggle Kitty/TCT video
- `1`: select Kitty raster video
- `2`: select TCT half-block character video
- `g`/`G`: jump to first/last item
- `r`: refresh the selected source
- `q`: quit
- `?`: show all controls

During video playback, `Space` pauses, arrows seek, and `q` stops playback and
returns to the dashboard. Kitty video stays inside the right preview pane. mpv's
TCT driver always takes over the terminal, so TCT remains full-screen.

Reddit image posts show a `▣` marker and render automatically inside a padded
52×16-cell maximum while preserving aspect ratio. `OPEN ORIGINAL` and `COPY LINK` stay together
at the bottom; press Right from the reader to select them and Enter to activate.

Reddit comments are loaded on demand from the thread's Atom feed and cached for
the current session. If Reddit blocks anonymous comment feeds, configure a
read-only Reddit app for full nested threads and scores:

```bash
export REDDIT_CLIENT_ID='...'
export REDDIT_CLIENT_SECRET='...'
export REDDIT_USER_AGENT='ghostty-dashboard/0.1 by u/your_username'
python3 dashboard.py
```

Reddit voting, account-level saving, and other account actions are not implemented.

Gmail is an intentionally read-only attention feed. It uses the installed `gog`
client and defaults to unread inbox messages from the last 14 days, excluding
Promotions, Social, and Forums. Authenticate once with read-only Gmail access:

```bash
gog auth credentials ~/Downloads/client_secret_*.json
gog auth add you@gmail.com --services gmail --readonly
```

The dashboard never sends, deletes, archives, or marks Gmail messages read.

The **Today** source combines the last 24 hours of Reddit, Gmail, and Techmeme
items. It is a live view over the source caches, so it does not duplicate data.

Configure sources in `dashboard.toml` using only Python's standard library:

```toml
[[sources]]
id = "accelerate"
title = "r/accelerate"
type = "rss"
url = "https://www.reddit.com/r/accelerate/.rss"

[[sources]]
id = "techmeme"
title = "Techmeme"
type = "rss"
url = "https://www.techmeme.com/feed.xml"

[[sources]]
id = "local-media"
title = "Local media"
type = "local"
item_title = "AI bubble — video test"
video = "/Users/hanwenyan/Downloads/ai_bubble.mp4"

[[sources]]
id = "gmail-attention"
title = "Gmail"
type = "gmail"
query = "in:inbox is:unread newer_than:14d -category:promotions -category:social -category:forums"
max_items = 20
```

Cached content appears immediately on launch. Press `r` when you want to fetch
fresh content; a failed source retains its last cached items. RSS publication
times are shown as relative labels such as `12m`, `1h`, and `1d`.

Load an RSS/Atom feed:

```bash
python3 dashboard.py --feed 'https://example.com/feed.xml'
```

Load local items, including media:

```json
[
  {
    "source": "Gmail",
    "title": "Newsletter subject",
    "body": "<h1>HTML body</h1><p>Readable text.</p>",
    "url": "https://example.com",
    "image": "/absolute/path/to/image.jpg",
    "video": "/absolute/path/to/video.mp4"
  }
]
```

```bash
python3 dashboard.py --json items.json
python3 dashboard.py --self-test
python3 -m unittest -v test_dashboard.py
python3 dashboard.py --diagnose-input  # inspect raw scroll/click events
```
