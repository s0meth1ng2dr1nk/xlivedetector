# Neon Agent tasks

Muse (the orchestrator) adds one Markdown file per task in this directory,
named `YYYYMMDD-<slug>.md`. Pushing a new task file to `main` triggers the
**Neon Agent** workflow (`.github/workflows/neon-agent.yml`), which runs
Gemini 4 Neon (Antigravity CLI, API-key mode, Standard tier) on the task,
commits the result to an `agent/<slug>-<run>` branch, and opens a PR.

## Task file format

```markdown
# <task title>

## Goal
<what to build or fix, in concrete terms>

## Scope
<files / areas to touch, and what NOT to touch>

## Acceptance criteria
- <how to verify it works>
```

## Notes

- Tasks run one at a time (workflow concurrency = 1), job timeout 120 min,
  agent print-timeout 45 min.
- The agent never merges. A human reviews and merges the PR.
- Failures and no-change runs are reported as GitHub issues by the workflow.
