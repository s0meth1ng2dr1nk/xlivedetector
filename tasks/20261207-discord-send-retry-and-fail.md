# Discord send: add retries, and fail the run if any send ultimately fails (X watcher)

## Prerequisite
This task builds on the exit-code policy introduced by
`tasks/20261207-fail-run-on-account-failure.md` (PR #8). It must only be
dispatched after PR #8 is merged, so the agent branch starts from a main
that already contains that logic.

## Goal
Close the blind spot in notification delivery:
- Today `_send_discord_notification` in `watcher/main.py` makes a single
  POST attempt. If the Discord webhook is broken (deleted / regenerated /
  invalidated), every send fails, the run still exits 0, and nobody
  notices; posts older than the 48-hour window are then never notified.
- Add in-run retries so transient Discord errors are absorbed on the spot,
  and make the run fail (exit 1) if even one notification ultimately
  cannot be delivered, so the owner learns about it via the GitHub
  Actions failure email.

## Policy (decided by the user, 2026-12-07)
- Retry each Discord send: up to 3 attempts, 10 seconds apart.
- If a post's send fails on all attempts: the post stays UNSEEN (existing
  behaviour — it will be retried on the next hourly run) AND the run
  exits 1 at the end.
- ANY ultimately-failed send triggers exit 1, regardless of which account
  the post belongs to. The fetch-failure exemption
  (`WATCH_FAIL_EXEMPT_ACCOUNTS`) does NOT apply to send failures.
- All other processing must complete first: remaining posts/accounts are
  processed, successful notifications are sent, and state is saved before
  the exit code is decided — same pattern as the fetch-failure policy.

## Changes — `watcher/main.py` (send path + exit-code policy only)
- In/around `_send_discord_notification`: attempt the POST up to 3 times
  with a 10-second delay between attempts. Log every failed attempt to
  stderr with the attempt number and the error (HTTP status when
  available), in the same style as the RSS retry logging in
  `watcher/fetch.py` (PR #7). Raise/return failure only after the last
  attempt.
- Track whether at least one send ultimately failed during the run.
- Final exit decision becomes: exit 1 if (a) all accounts' fetches failed
  (existing), OR (b) a non-exempt account's fetch failed (PR #8), OR
  (c) at least one Discord send ultimately failed (this task); otherwise
  exit 0. Keep the final summary explicit about which condition(s)
  fired, including send failures.
- Update `watcher/README.md`: document the send retry behaviour and that
  an ultimately-failed send fails the run.

## Scope
- Touch only `watcher/main.py` and `watcher/README.md`.
- Do NOT change: fetch/retry logic in `watcher/fetch.py`, the filter,
  keyword rules, the inter-account delay, state format, the fetch-failure
  exemption semantics, or anything under `.github/`.
- Standard library only, as now.

## Acceptance criteria
- `python3 -m py_compile watcher/*.py` passes.
- `python3 watcher/filter.py` self-test still passes.
- Verify with mocks (in-memory, no real network/Discord) and report results:
  1. A send that fails twice then succeeds -> notification delivered, post
     marked seen, exit 0 (assuming no other failures), 3 attempts logged.
  2. A send that fails all 3 attempts while another account succeeds with
     a delivered notification -> delivered notification stays delivered,
     failed post stays unseen, state saved, exit 1.
  3. No matched posts (no sends attempted) and all fetches succeed ->
     exit 0.
  4. Existing fetch-failure cases from PR #8 still behave as before
     (non-exempt fetch failure -> 1; exempt-only fetch failure with all
     sends OK -> 0).
- PR body in Japanese (per the repo's standing rule for this pipeline).
