# Fix watcher review findings (retry, empty-feed fallback, seen-on-success)

## Context
Follow-up fixes for the watcher implemented in `watcher/` (PR #4).
Apply these three changes. Do not change unrelated behavior.

## Change 1 — `watcher/fetch.py`: retry FxTwitter RSS before falling back
- When the FxTwitter RSS fetch fails (HTTP error or parse error), retry it
  up to 3 total attempts, waiting about 30 seconds between attempts.
  FxTwitter failures are usually transient (e.g. a one-off 404), so retrying
  the primary source is preferred over jumping to the fallback.
- If all RSS attempts fail, OR the RSS result is an EMPTY list (every item
  filtered out as another account's post / a reply — suspicious for these
  accounts, treat as a fetch failure), then try the syndication fallback
  once, as currently implemented (429 = raise immediately, no retry).
- Keep the existing return format and the `__main__` live-test block.

## Change 2 — `watcher/main.py`: mark seen only after successful notification
- Currently a post is added to the seen set BEFORE its Discord notification
  is attempted, so a failed send permanently loses that notification.
- Change: for posts that match the filter and are inside the window, add the
  post ID to seen ONLY after `_send_discord_notification` succeeds.
  If the send raises, do NOT mark it seen (so the next daily run retries it
  while it is still inside the window), and log the error to stderr as now.
- Posts that do not match the filter, or are outside the window, are still
  marked seen immediately, as now.
- First-run behavior is unchanged (record all as seen, notify nothing).

## Out of scope
- Do not modify `watcher/filter.py` or `watcher/README.md` unless a change
  above forces a doc touch-up (a one-line note in README about retries and
  seen-on-success is welcome but optional).
- Do not touch `.github/` or `tasks/`.

## Acceptance criteria
- `python3 -m py_compile watcher/*.py` passes.
- `python3 watcher/filter.py` self-test still passes.
- `python3 watcher/fetch.py` live test still returns at least one post by
  `gkmas_official`.
- Verify with mocks (in-memory, no real network/Discord) and report results:
  1. RSS fails once then succeeds -> posts returned, no fallback used.
  2. RSS returns a feed whose items are all other accounts' posts ->
     syndication fallback is attempted.
  3. Discord send raises for a matched post -> that post ID is NOT in the
     saved seen state; a non-matching post from the same run IS saved.
