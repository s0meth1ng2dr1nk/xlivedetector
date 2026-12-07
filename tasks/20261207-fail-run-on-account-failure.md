# Fail the watcher run when a non-exempt account's fetch fails (X watcher)

## Goal
Make a failed fetch visible: if any watched account's fetch fails completely
(all RSS retries exhausted), the run exits non-zero so GitHub Actions marks
the run failed and the owner gets a failure email — EXCEPT failures of the
owner's own account `s0meth1ng2dr1nk`, which are exempt. Successful accounts'
notifications and state saving must NOT be suppressed.

## Policy (decided by the user, 2026-12-07)
- The exemption is a DENYLIST of one account: `s0meth1ng2dr1nk`.
- Every other account — including accounts added to `WATCH_ACCOUNTS` in the
  future — is covered by the fail policy BY DEFAULT, with no extra
  configuration. Do NOT implement this as an allowlist of "important"
  accounts; the user explicitly wants new accounts covered automatically
  without touching settings each time.
- Implement the exemption as an environment variable
  `WATCH_FAIL_EXEMPT_ACCOUNTS` (comma-separated screen names), defaulting to
  `s0meth1ng2dr1nk` when unset, so the exemption can be changed from the
  workflow file without a code change. `watch.yml` itself is out of scope
  (the default covers the current setup).

## Context
- In the 2026-12-07 03:49 JST run, `@s0meth1ng2dr1nk` failed completely
  (RSS 404 x3; the syndication fallback has since been removed by PR #7)
  while the other two accounts succeeded. The run still exited 0
  (`Completed: 2 account(s) succeeded, 1 account(s) failed.`), so the
  failure was invisible unless someone read the log.
- The user's own small account is the flakiest feed (FxTwitter RSS is
  cache-dependent and 404-prone for rarely-referenced accounts), while the
  official accounts are stable — hence exempting only his account keeps the
  failure signal meaningful.
- Current `watcher/main.py` behaviour: returns 1 only when ALL accounts
  fail (and in that case returns before `_save_state`); a partial failure
  saves state and returns 0.

## Change — `watcher/main.py` (exit-code policy only)
- Process ALL accounts exactly as now: fetch, filter, send Discord
  notifications for matched posts, mark seen only after a successful send,
  and save state at the end (the existing `_save_state` call stays before
  the return, so successful accounts' progress is persisted).
- Track WHICH accounts failed (fetch raised after all retries).
- After processing and state saving: return exit code 1 if at least one
  failed account is NOT in the exempt set; return 0 otherwise (including
  when only exempt accounts failed, and when nothing failed). The
  all-accounts-failed case already returns 1; keep that behaviour, and do
  not regress the partial-failure state save.
- Make the outcome explicit in the final summary / stderr: which accounts
  failed, which of them are exempt, and the resulting exit decision.
- A Discord send failure for an individual post is NOT an account failure
  (existing behaviour: the post stays unseen and is retried next run);
  do not change that.

## Scope
- Touch only `watcher/main.py` and `watcher/README.md` (document the
  exit-code policy and the `WATCH_FAIL_EXEMPT_ACCOUNTS` variable).
- Do NOT change: fetch/retry logic in `watcher/fetch.py`, the filter, the
  inter-account delay (`INTER_ACCOUNT_DELAY_SECONDS = 60` stays), keyword
  rules, state format, or anything under `.github/`.
- Standard library only, as now.

## Acceptance criteria
- `python3 -m py_compile watcher/*.py` passes.
- `python3 watcher/filter.py` self-test still passes.
- Verify with mocks (in-memory, no real network/Discord) and report results:
  1. All accounts succeed -> exit 0, state saved.
  2. `gkmas_official` fetch raises, `ikizulive_staff` succeeds with a
     matched post -> the Discord notification IS sent, state IS saved,
     exit code is 1.
  3. Only `s0meth1ng2dr1nk` fetch raises, the other accounts succeed ->
     notifications sent, state saved, exit code is 0.
  4. All accounts' fetches raise -> exit 1.
- PR body in Japanese (per the repo's standing rule for this pipeline).
