# Remove syndication fallback and log each RSS retry (X watcher)

## Goal
Remove the dead syndication fallback from the X watcher and make FxTwitter
RSS failures diagnosable from the Actions log, so the next 404 can be told
apart from a one-off failure.

## Context
- In the 2026-12-07 03:49 JST run (started 2026-12-06T18:46:50Z, a ~4.5h-delayed
  23:19 JST scheduled slot), `@s0meth1ng2dr1nk` was skipped because both fetch
  stages failed: FxTwitter RSS returned HTTP 404 and the syndication fallback
  returned HTTP 429. The other two accounts succeeded
  (`Completed: 2 account(s) succeeded, 1 account(s) failed.`).
- The syndication endpoint has never succeeded in any environment tested so
  far (Muse's environment, the browser, and the GitHub Actions runner IP):
  it always returns 429. The user therefore judged the fallback useless
  (`syndicationはフォールバックするだけ無駄かもしれないね`).
- The log only shows the final error, so it cannot be told whether all 3 RSS
  retries were 404. The user asked about exactly this
  (`３回とも404だったのかな？`).
- `watch.yml` is OUT of scope here: the user already replaced it himself on
  2026-12-07 00:40 UTC with the 24-hour hourly version (`19 * * * *`),
  verified as an exact match. Do not touch it.

## Change 1 — `watcher/fetch.py`: delete the syndication fallback
- Remove the syndication fallback entirely: the
  `https://syndication.twitter.com/srv/timeline-profile/screen-name/<screen_name>`
  request, its `__NEXT_DATA__` JSON parsing, and any helper / constant /
  import that exists only for it.
- After the change, `fetch_latest` uses FxTwitter RSS only:
  GET `https://fxtwitter.com/<screen_name>/feed.xml`, as now.
- Keep the existing behaviour otherwise: retry the RSS fetch up to 3 total
  attempts with about 30 seconds between attempts; an EMPTY list from RSS
  (every item filtered out) is a NORMAL result, not a failure — return it
  as-is. On HTTP or parse failure of all RSS attempts, raise an exception
  (the caller in `main.py` handles reporting, per-account, as now).
- Keep the existing return format and the `__main__` live-test block.

## Change 2 — `watcher/fetch.py`: log every RSS attempt
- Log each RSS attempt (to stderr, as the existing error logging does) with:
  attempt number (e.g. `1/3`), the HTTP status code when one was received,
  and the error type/message when it failed (e.g. `HTTP Error 404`).
- The log must make it possible to answer, from one run's output alone,
  whether all 3 attempts were 404 or whether an attempt failed differently.

## Scope
- Touch only `watcher/fetch.py` and `watcher/README.md` (remove the
  syndication mention there; document RSS-only fetching, the 3-attempt retry
  with per-attempt logging, and that an empty list is normal).
- Do NOT touch `watcher/main.py`, `watcher/filter.py`, `.github/`
  (including `watch.yml`), `tasks/`, or `state/`.
- Standard library only, as now. No new dependencies.

## Acceptance criteria
- `python3 -m py_compile watcher/*.py` passes.
- `python3 watcher/filter.py` self-test still passes.
- `python3 watcher/fetch.py` live test still returns at least one post by
  `gkmas_official` (if the live test cannot run in the sandbox, say so
  explicitly in the summary instead of claiming success).
- Verify with mocks (in-memory, no real network/Discord) and report results:
  1. RSS fails once then succeeds -> posts returned, no syndication request
     is attempted at all.
  2. RSS returns a feed whose items are all other accounts' posts ->
     empty list returned, no further fetch attempted.
  3. RSS fails with 404 on all 3 attempts -> exception raised, and the log
     shows three attempts, each with its status/error.
- PR body in Japanese (per the repo's standing rule for this pipeline).
