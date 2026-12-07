# Add a minimal run heartbeat message to Discord (X watcher)

## Goal
The owner cannot distinguish "the watcher ran and found nothing" from
"the scheduled run never fired" — both are silent. Add ONE short
heartbeat message per run to the existing Discord channel so the mere
arrival of the message proves the run happened. No details are wanted:
no per-account counts, no post information, just the fact and the time.

## Change — `watcher/main.py`
- At the end of every run, send exactly one heartbeat message via the
  existing `DISCORD_WEBHOOK_URL`, with a fixed format along the lines of:
  `🟢 X監視チェック実行（2026-12-07 21:19 JST）`
  (a check mark, the label, and the run's JST timestamp — nothing else).
- The heartbeat must be attempted on ALL run outcomes: all accounts
  succeeded, partial fetch failure, and all accounts failed (that path
  currently returns before state saving — the heartbeat still goes out
  before the return). It also applies to the first-run state
  initialisation path.
- Send it through the existing retrying send mechanism (3 attempts,
  10 seconds apart, per-attempt logging — same as notification sends),
  but with a plain-text payload; do NOT reuse the ticket-notification
  message formatting.
- If the heartbeat ultimately fails to send, treat it like any other
  send failure for the exit code (the run exits 1), consistent with the
  current send-failure policy. A heartbeat failure must not crash the
  run before the exit code is decided.
- Notification messages themselves are unchanged.

## Scope
- Touch only `watcher/main.py`, `watcher/test_main.py`, `watcher/README.md`.
- Do NOT change: fetch/retry logic, the filter, keyword rules, the
  inter-account delay, state format, exit-code conditions other than the
  heartbeat-failure rule above, or anything under `.github/`.
- Standard library only.

## Tests (extend `watcher/test_main.py`, must stay runnable offline via
`python3 watcher/test_main.py`)
- All-success run -> exactly one heartbeat attempted, exit 0.
- Partial fetch failure run -> heartbeat attempted, exit code follows the
  existing fetch policy.
- All-fetches-fail run -> heartbeat attempted, exit 1.
- Heartbeat fails all send attempts (other sends fine) -> exit 1.
- Existing tests keep passing.

## Acceptance criteria
- `python3 -m py_compile watcher/*.py` passes.
- `python3 watcher/filter.py` self-test still passes.
- `python3 watcher/test_main.py` passes (all tests, old and new).
- The PR diff contains no `.pyc` / `__pycache__` additions.
- README documents the heartbeat in one or two lines.
- PR body in Japanese (per the repo's standing rule for this pipeline).
