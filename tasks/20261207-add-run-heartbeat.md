# Add a minimal heartbeat at the START of each watcher run (X watcher)

## Goal
The owner cannot distinguish "the watcher ran and found nothing" from
"the scheduled run never fired" — both are silent. Send one minimal
heartbeat message to the existing Discord channel FIRST, before any
other work, so its arrival proves the run fired. The heartbeat doubles
as a webhook liveness check: if Discord cannot be reached, the run's
notifications could not be delivered anyway, so the run aborts.

## Policy (decided by the user, 2026-12-07)
1. The heartbeat is the FIRST thing the run does, before any fetching.
2. It is sent with the existing send-retry policy (3 attempts, 10
   seconds apart, per-attempt stderr logging).
3. If the heartbeat ultimately fails: exit 1 immediately and SKIP all
   remaining processing (no fetching, no notifications, no state save).
4. Message content is ONLY the JST timestamp of the run's start, e.g.
   `2026-12-07 21:17 JST` — no label, no counts, no details.
5. Night-time runs send it too; no time-of-day exceptions.

## Change — `watcher/main.py`
- At the start of `main()` (after configuration is loaded and validated,
  before the first account is processed): build the heartbeat text from
  the current JST time and send it via the existing `DISCORD_WEBHOOK_URL`
  using the existing retrying send mechanism, with a plain-text payload
  (do NOT reuse the ticket-notification message formatting).
- On ultimate heartbeat failure: log it, return exit code 1, and do not
  touch state or fetch anything.
- On heartbeat success: the rest of the run behaves EXACTLY as today
  (fetch retries, filtering, notifications, seen-marking after
  successful sends, state saving, and the existing exit-code policy for
  fetch failures and notification send failures).

## Scope
- Touch only `watcher/main.py`, `watcher/test_main.py`, `watcher/README.md`.
- Do NOT change: fetch/retry logic, the filter, keyword rules, the
  inter-account delay, state format, the fetch-exemption semantics, or
  anything under `.github/`.
- Standard library only.

## Tests (extend `watcher/test_main.py`, offline, runnable via
`python3 watcher/test_main.py`)
- Heartbeat succeeds -> the run proceeds and behaves as before
  (existing test cases keep passing, with the heartbeat mocked to
  succeed by default).
- Heartbeat fails all 3 attempts -> exit 1, and the fetch function is
  NEVER called (assert no fetch attempts), no notifications sent, state
  not saved.
- Heartbeat content is only the JST timestamp (assert the payload
  format).

## Acceptance criteria
- `python3 -m py_compile watcher/*.py` passes.
- `python3 watcher/filter.py` self-test still passes.
- `python3 watcher/test_main.py` passes (all tests, old and new).
- The PR diff contains no `.pyc` / `__pycache__` additions.
- README documents the heartbeat-first behaviour in a few lines.
- PR body in Japanese (per the repo's standing rule for this pipeline).
