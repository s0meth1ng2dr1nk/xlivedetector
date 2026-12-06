# Build the X account watcher (polling, Discord notification)

## Goal
Implement a polling watcher that checks the latest posts of two X (Twitter)
accounts and sends a Discord notification when a post looks like a live-event
ticket application / sales announcement.

Target accounts:
- `gkmas_official`
- `ikizulive_staff`

## Deliverables (create these files)

### 1. `watcher/fetch.py`
- Function `fetch_latest(screen_name: str, limit: int = 20) -> list[dict]`.
- Primary fetch method (no auth, no paid API): FxTwitter RSS —
  GET `https://fxtwitter.com/<screen_name>/feed.xml` with a browser-like
  User-Agent. Parse the RSS 2.0 XML with `xml.etree.ElementTree`.
  For each item: the post text is in `description` (may contain HTML — strip
  tags and unescape entities), the post URL is in `link`, the status ID is
  the numeric part of the link path, the date is `pubDate` (RFC 822 — convert
  to ISO 8601 UTC).
- The feed also contains posts by OTHER accounts (retweet equivalents).
  Keep only items authored by `<screen_name>` itself (check the item's
  `dc:creator` / author field); drop the rest. Also skip replies.
- Fallback (only if the RSS fetch fails): GET
  `https://syndication.twitter.com/srv/timeline-profile/screen-name/<screen_name>`,
  parse the embedded `__NEXT_DATA__` JSON. This endpoint is strictly
  rate-limited: if it returns 429, do NOT retry — raise immediately.
- Each returned item: `{"id": str, "text": str, "created_at": str (ISO 8601),
  "url": str}`.
- On HTTP or parse failure of BOTH methods, raise an exception (the caller
  handles reporting).
- Include a `__main__` block: `python3 watcher/fetch.py [screen_name]`
  (default `gkmas_official`) fetches and prints the items as JSON lines.
- Python standard library only (urllib, json, re, html, xml.etree).

### 2. `watcher/filter.py`
- Function `is_target_post(text: str) -> bool`.
- Returns True when the text suggests a ticket application or sales start for
  a live event. Keyword groups (Japanese):
  - Strong signals (any one is enough): `申込開始`, `申し込み開始`, `受付開始`,
    `販売開始`, `発売開始`, `チケット先行`, `先行受付`, `一般発売`, `一般販売`
  - Weak signals (need at least two, or one weak + a date/time expression):
    `チケット`, `申込`, `申し込み`, `受付`, `先行`, `ライブ`, `公演`
- Include a small set of unit-testable example strings in a `__main__` self-test.

### 3. `watcher/main.py`
- Reads config from environment:
  - `WATCH_ACCOUNTS` (comma-separated, default `gkmas_official,ikizulive_staff`)
  - `DISCORD_WEBHOOK_URL` (required; exit non-zero if missing)
  - `WATCH_WINDOW_HOURS` (default `48`): only notify posts whose `created_at`
    is within this many hours from now. The watcher runs once a day at
    09:00 UTC (18:00 JST); the 48-hour window covers a full missed day
    (e.g. a transient fetch failure), and the seen-state dedup prevents
    double notifications.
- State file: `state/seen.json` — `{"<screen_name>": ["<tweet id>", ...]}`,
  keep at most the latest 200 IDs per account. If the file does not exist,
  treat this as the first run: record current posts as seen WITHOUT notifying
  (no notification flood on first run).
- For each account: fetch latest posts; for posts not in seen, within the
  `WATCH_WINDOW_HOURS` window, and `is_target_post(text)` is True, send one Discord message per post via the
  webhook (JSON body `{"content": ...}`) containing: account name, post text
  (truncated to 500 chars), post URL, and posted time in JST.
- Always update `state/seen.json` with all fetched IDs (matched or not).
- If fetching an account fails (including a transient 404 from the RSS
  endpoint), print the error to stderr and continue with the other account;
  exit non-zero only if ALL accounts failed.
- Wait at least 60 seconds between fetching different accounts (rate-limit
  politeness toward the fetch endpoints).
- Standard library only.

### 4. `watcher/README.md`
- Short doc (in Japanese): what this watcher does, the fetch method, how
  state works, required secret `DISCORD_WEBHOOK_URL`, and known limitations
  (polling delay, syndication endpoint may change).

## Out of scope
- Do NOT create or modify anything under `.github/` (the workflow file is
  added separately by the owner).
- Do NOT modify `tasks/` or the existing `SMOKE_TEST.md`.
- No external packages (no pip installs); standard library only.

## Acceptance criteria
- All four files exist with the behavior above.
- `python3 -m py_compile watcher/*.py` passes.
- Running `python3 watcher/filter.py` executes the self-test and passes.
- Running `python3 watcher/fetch.py` (live network test) returns at least
  one post by `gkmas_official` itself. If the live test cannot run in the
  sandbox, say so explicitly in the summary instead of claiming success.
