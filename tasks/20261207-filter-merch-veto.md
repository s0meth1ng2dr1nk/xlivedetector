# Filter precision: merch-post veto on weak-signal matches only (X watcher)

## Background
A POP UP SHOP announcement from @ikizulive_staff was falsely notified as
a ticket post. Verified cause: it matched via the weakest path — one
weak signal group ("受付", from 受付期間 / 受付が終了) plus date/time
expressions (12/7, 23:59). Merch mail-order posts routinely have a
reception period + deadline, so this path misfires on them.

## Policy (decided by the user, 2026-12-07)
- Add a goods/merch veto that applies ONLY to weak-signal matches
  (rules B and C below). A post that matches via a STRONG signal is
  NEVER vetoed, so real ticket announcements that also mention goods
  still notify.

## Current rules in `watcher/filter.py` (`is_target_post`)
- Rule A (strong): any of STRONG_SIGNALS present -> match.
- Rule B (weak): 2+ WEAK_SIGNAL_GROUPS present -> match.
- Rule C (weak): exactly 1 weak group + a date/time expression -> match.

## Change — `watcher/filter.py`
- Add a merch term list, e.g.:
  `MERCH_TERMS = ("通販", "グッズ", "受注", "POP UP", "POPUP", "ポップアップ")`
- Restructure `is_target_post` so that:
  1. URL stripping stays first, as now.
  2. If a strong signal is present -> return True (unchanged, no veto).
  3. Compute the weak match (rule B or rule C) as now.
  4. If the weak match is True AND any merch term is present in the
     cleaned text -> return False.
  5. Otherwise return the weak match result.
- Do not change STRONG_SIGNALS, WEAK_SIGNAL_GROUPS, or the date/time
  patterns.

## Scope
- Touch only `watcher/filter.py` and `watcher/README.md`.
- Do NOT change `watcher/main.py`, `watcher/fetch.py`, state handling,
  or anything under `.github/`.
- Standard library only.

## Tests (extend the self-test in `watcher/filter.py`)
All 15 existing cases must keep passing, plus new cases:
- The reported false positive (or a faithful trim of it) -> False:
  a POP UP SHOP post containing 通販 / 受付期間 / グッズ / a deadline
  date and time.
- Weak-path merch post -> False, e.g. a live-goods mail-order post with
  ライブ + 受付 + 通販 / グッズ and a deadline.
- Merch words + a STRONG signal -> True (veto must not apply), e.g. a
  post announcing both goods mail order and チケット先行 / 先行受付.
- A weak-path non-merch post that matched before still matches.

## Acceptance criteria
- `python3 -m py_compile watcher/*.py` passes.
- `python3 watcher/filter.py` self-test passes (old + new cases).
- `python3 watcher/test_main.py` still passes.
- The PR diff contains no `.pyc` / `__pycache__` additions.
- README notes the veto in a few lines.
- PR body in Japanese (per the repo's standing rule for this pipeline).
