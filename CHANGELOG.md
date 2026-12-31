# Changelog

## December 2026

- **Phone page:** `phone_server.py` serves your posts to your own devices over Tailscale, with the day's top stories first.
- **Working through a list:** posts take two lines. `n` opens the next unread post, `c` marks everything down to the selected post read, and `M` marks the whole view read. `z` undoes `c` and `M`.
- **Narrow windows:** one pane at a time down to 30×8, with taps for opening, going back and the footer labels.
- **Unread posts expire** 30 days after publication unless `unread_days` says otherwise. Saved posts are never touched.
- **Failing sources:** the status line names the one that has been silent longest.
- **Fixed:** seven publishers had redesigned their pages (Cohere, MiniMax, Gemini, Z.ai, OpenAI API, Mistral API and xAI News), and Hacker News stories were stored twice.
- **Fixed again on December 30:** Codex, Claude (product and API), Cohere, MiniMax models and Alibaba Model Studio. Claude product news now comes from the public changelog, with its feed as a backup.
- **Codex feed:** when it outgrows the 8 MB limit, the newest updates still load and only the oldest are left out.
- **Safer with bad feeds:** an odd date, a broken link, a huge image size or a server's error text can no longer stop the dashboard. Only web addresses open in the browser, and XML that expands to an enormous size is refused.
- **Safer marking:** `c` never marks posts you have not been shown without asking. A dashboard opened with other sources no longer discards marks made on the phone.
- **Reddit** ended its RSS feeds in November, so the shared Reddit source is paused.
- `dashboard.py` was split up: item text, source health and the cache have their own modules, and the main loop is a class.

## August to October 2026

- **Sources:** AI lab announcements, API and model release notes, investor news, SEC filings, Hacker News, expert feeds and developer blogs, grouped into topic collections.
- **Finance and model hints:** headlines about earnings, funding and model releases are recognised with local rules.
- **Filters:** muted Reddit authors and literal word filters, with a key to show what they hid.
- **Reading:** images, galleries and video in the terminal, or video in a separate GPU window.
- **Speed:** lists are paged from SQLite, one background thread owns every write, and slow feeds cannot block the keyboard.
- `--refresh-once` collects feeds without opening the dashboard.

## Known gaps

- Feeds only cover what publishers list. Posts that appear and leave a feed while nothing is running are missed.
- Posts from X come through a free third-party service that can stop without notice.
- Speed and memory were measured on generated posts, not over days of real use in Ghostty.
- A post you already read does not come back when it is later recognised as financial news.

The full work log up to October 2026 is `IMPROVEMENTS.md` in commit `fcde73f`.
