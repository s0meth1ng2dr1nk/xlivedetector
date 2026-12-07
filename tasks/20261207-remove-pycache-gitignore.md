# Remove committed __pycache__ files and add .gitignore (repo hygiene)

## Goal
Stop Python bytecode caches from being committed to this repository.
PR #8 accidentally included three compiled files
(`watcher/__pycache__/*.cpython-314.pyc`, produced by a `py_compile`
acceptance check) because the repo has no `.gitignore`.

## Changes
1. Delete the committed directory `watcher/__pycache__/` (all files in it)
   from the repository.
2. Add a `.gitignore` at the repository root containing at least:
   ```
   __pycache__/
   *.py[cod]
   ```
   (Keep it minimal — only Python cache patterns. Do not add unrelated
   entries.)

## Scope
- Do NOT change any code, workflow files, or watcher behaviour.
- Touch only: the deleted `watcher/__pycache__/` files and the new
  `.gitignore`.

## Acceptance criteria
- `watcher/__pycache__/` no longer exists in the repository tree.
- `.gitignore` exists at the repo root with the patterns above.
- `python3 -m py_compile watcher/*.py` still passes (note: running it
  locally regenerates `__pycache__` on disk — that is fine as long as the
  files are not committed; verify with `git status` that they show as
  ignored, not as changes to commit).
- `python3 watcher/filter.py` self-test still passes.
- PR body in Japanese (per the repo's standing rule for this pipeline).
