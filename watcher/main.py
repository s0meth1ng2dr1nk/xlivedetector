"""Poll configured X accounts and send Discord notifications for ticket posts."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Support running both as `python3 watcher/main.py` and `python3 -m watcher.main`.
_WATCHER_DIR = Path(__file__).resolve().parent
if str(_WATCHER_DIR) not in sys.path:
    sys.path.insert(0, str(_WATCHER_DIR))

from fetch import fetch_latest  # noqa: E402
from filter import is_target_post  # noqa: E402

DEFAULT_WATCH_ACCOUNTS = "gkmas_official,ikizulive_staff"
DEFAULT_WATCH_FAIL_EXEMPT_ACCOUNTS = "s0meth1ng2dr1nk"
DEFAULT_WATCH_WINDOW_HOURS = 48.0
STATE_FILE = Path("state/seen.json")
MAX_SEEN_IDS = 200
MAX_TEXT_LENGTH = 500
ROUND_RETRY_DELAY_SECONDS = 300
DISCORD_TIMEOUT_SECONDS = 20
DISCORD_MAX_ATTEMPTS = 3
DISCORD_RETRY_DELAY_SECONDS = 10
GIT_AUTHOR_NAME = "github-actions[bot]"
GIT_AUTHOR_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
GIT_COMMIT_MESSAGE = "Update watcher seen state"
GIT_PUSH_REMOTE = "origin"
GIT_PUSH_BRANCH = "main"

JST = timezone(timedelta(hours=9), name="JST")


def _parse_iso_datetime(value: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_jst(dt: datetime) -> str:
    return dt.astimezone(JST).strftime("%Y-%m-%d %H:%M:%S JST")


def _format_heartbeat_jst(dt: datetime) -> str:
    return dt.astimezone(JST).strftime("%Y-%m-%d %H:%M JST")


def _truncate_text(text: str, limit: int = MAX_TEXT_LENGTH) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _load_state(path: Path) -> tuple[dict[str, list[str]], bool]:
    """Load seen state. Returns (state_dict, is_first_run)."""
    if not path.exists():
        return {}, True
    with path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)
    if not isinstance(raw, dict):
        return {}, False
    state: dict[str, list[str]] = {}
    for key, value in raw.items():
        if isinstance(key, str) and isinstance(value, list):
            state[key] = [str(item) for item in value][-MAX_SEEN_IDS:]
    return state, False


def _save_state(path: Path, state: dict[str, list[str]]) -> bool:
    """Atomically save seen state. Returns True if file was created or changed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    trimmed = {
        account: ids[-MAX_SEEN_IDS:] for account, ids in state.items()
    }
    new_content = json.dumps(trimmed, ensure_ascii=False, indent=2) + "\n"
    old_content: str | None = None
    if path.exists():
        try:
            old_content = path.read_text(encoding="utf-8")
        except OSError:
            old_content = None
    if old_content == new_content:
        return False

    tmp_path = path.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        fh.write(new_content)
    tmp_path.replace(path)
    return True


def _is_github_actions() -> bool:
    return os.environ.get("GITHUB_ACTIONS", "").strip().lower() == "true"


def _run_git(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _commit_and_push_state(state_file: Path) -> None:
    add_res = _run_git(["add", str(state_file)])
    if add_res.returncode != 0:
        raise RuntimeError(
            f"git add failed (code {add_res.returncode}): "
            f"{add_res.stderr.strip() or add_res.stdout.strip()}"
        )

    diff_res = _run_git(["diff", "--cached", "--quiet", "--", str(state_file)])
    if diff_res.returncode == 0:
        return
    if diff_res.returncode != 1:
        raise RuntimeError(
            f"git diff --cached failed (code {diff_res.returncode}): "
            f"{diff_res.stderr.strip() or diff_res.stdout.strip()}"
        )

    commit_res = _run_git(
        [
            "-c",
            f"user.name={GIT_AUTHOR_NAME}",
            "-c",
            f"user.email={GIT_AUTHOR_EMAIL}",
            "commit",
            "-m",
            GIT_COMMIT_MESSAGE,
        ]
    )
    if commit_res.returncode != 0:
        raise RuntimeError(
            f"git commit failed (code {commit_res.returncode}): "
            f"{commit_res.stderr.strip() or commit_res.stdout.strip()}"
        )

    push_res = _run_git(["push", GIT_PUSH_REMOTE, GIT_PUSH_BRANCH])
    if push_res.returncode != 0:
        raise RuntimeError(
            f"git push failed (code {push_res.returncode}): "
            f"{push_res.stderr.strip() or push_res.stdout.strip()}"
        )


def _send_discord_message(
    webhook_url: str,
    content: str,
    target: str,
) -> None:
    payload = json.dumps({"content": content}, ensure_ascii=False).encode("utf-8")
    last_error: Exception | None = None

    for attempt in range(1, DISCORD_MAX_ATTEMPTS + 1):
        req = urllib.request.Request(
            webhook_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "xlivedetector-watcher/1.0",
            },
            method="POST",
        )
        status: int | None = None
        try:
            with urllib.request.urlopen(req, timeout=DISCORD_TIMEOUT_SECONDS) as resp:
                status = getattr(resp, "status", None)
                if status is None and hasattr(resp, "getcode"):
                    status = resp.getcode()
                resp.read()
        except urllib.error.HTTPError as exc:
            last_error = exc
            print(
                f"[discord] {target} attempt {attempt}/{DISCORD_MAX_ATTEMPTS}: "
                f"HTTP {exc.code} ({type(exc).__name__}: {exc})",
                file=sys.stderr,
            )
        except Exception as exc:
            last_error = exc
            status_part = f"HTTP {status} " if status is not None else ""
            print(
                f"[discord] {target} attempt {attempt}/{DISCORD_MAX_ATTEMPTS}: "
                f"{status_part}failed ({type(exc).__name__}: {exc})",
                file=sys.stderr,
            )
        else:
            status_part = f"HTTP {status}" if status is not None else "OK"
            print(
                f"[discord] {target} attempt {attempt}/{DISCORD_MAX_ATTEMPTS}: "
                f"{status_part}",
                file=sys.stderr,
            )
            return

        if attempt < DISCORD_MAX_ATTEMPTS:
            time.sleep(DISCORD_RETRY_DELAY_SECONDS)

    raise RuntimeError(
        f"Failed to send Discord message for {target} "
        f"after {DISCORD_MAX_ATTEMPTS} attempts: "
        f"{type(last_error).__name__}: {last_error}"
    ) from last_error


def _send_discord_heartbeat(webhook_url: str, started_at: datetime) -> None:
    content = _format_heartbeat_jst(started_at)
    _send_discord_message(
        webhook_url=webhook_url,
        content=content,
        target="heartbeat",
    )


def _send_discord_notification(
    webhook_url: str,
    account: str,
    text: str,
    url: str,
    created_at: datetime,
    post_id: str | None = None,
) -> None:
    body = _truncate_text(text, MAX_TEXT_LENGTH)
    posted_jst = _format_jst(created_at)
    content = (
        f"**@{account}** のチケット関連投稿\n"
        f"投稿日時: {posted_jst}\n"
        f"{body}\n"
        f"{url}"
    )
    target = f"@{account} post {post_id}" if post_id else f"@{account}"
    _send_discord_message(
        webhook_url=webhook_url,
        content=content,
        target=target,
    )


def _parse_accounts(raw: str) -> list[str]:
    accounts: list[str] = []
    for part in raw.split(","):
        cleaned = part.strip().lstrip("@")
        if cleaned and cleaned not in accounts:
            accounts.append(cleaned)
    return accounts


def _format_account_list(accounts: list[str]) -> str:
    return ", ".join(f"@{account}" for account in accounts) if accounts else "none"


def main() -> int:
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook_url:
        print("Error: DISCORD_WEBHOOK_URL is not set.", file=sys.stderr)
        return 1

    raw_accounts = os.environ.get("WATCH_ACCOUNTS", DEFAULT_WATCH_ACCOUNTS)
    accounts = _parse_accounts(raw_accounts)
    if not accounts:
        print("Error: WATCH_ACCOUNTS contains no valid accounts.", file=sys.stderr)
        return 1

    raw_exempt_accounts = os.environ.get(
        "WATCH_FAIL_EXEMPT_ACCOUNTS", DEFAULT_WATCH_FAIL_EXEMPT_ACCOUNTS
    )
    exempt_accounts = {acc.lower() for acc in _parse_accounts(raw_exempt_accounts)}

    raw_window = os.environ.get("WATCH_WINDOW_HOURS", str(DEFAULT_WATCH_WINDOW_HOURS))
    try:
        window_hours = float(raw_window)
        if window_hours < 0:
            raise ValueError("must be non-negative")
    except ValueError as exc:
        print(
            f"Error: invalid WATCH_WINDOW_HOURS={raw_window!r}: {exc}",
            file=sys.stderr,
        )
        return 1

    now_utc = datetime.now(timezone.utc)
    try:
        _send_discord_heartbeat(webhook_url=webhook_url, started_at=now_utc)
    except Exception as exc:
        print(
            f"Error sending Discord heartbeat: {exc}. Aborting run with code 1.",
            file=sys.stderr,
        )
        return 1

    state, is_first_run = _load_state(STATE_FILE)
    if is_first_run:
        print(
            f"State file {STATE_FILE} does not exist; initializing seen IDs without notifying."
        )

    cutoff_utc = now_utc - timedelta(hours=window_hours)

    pending_accounts: list[str] = list(accounts)
    succeeded_accounts: list[str] = []
    failed_sends: list[tuple[str, str]] = []
    failed_pushes: list[str] = []
    round_num = 0

    while pending_accounts:
        round_num += 1
        next_pending: list[str] = []

        for account in pending_accounts:
            try:
                posts = fetch_latest(account, round_num=round_num)
            except Exception as exc:
                next_pending.append(account)
                print(
                    f"Error fetching @{account} (round {round_num}): {exc}",
                    file=sys.stderr,
                )
                continue

            succeeded_accounts.append(account)
            seen_list = list(state.get(account, []))
            seen_set = set(seen_list)

            # Process oldest-to-newest so notifications arrive chronologically
            # and newest IDs remain at the tail of seen_list.
            ordered_posts = sorted(posts, key=lambda p: p.get("created_at", ""))

            for post in ordered_posts:
                post_id = str(post.get("id") or "").strip()
                if not post_id or post_id in seen_set:
                    continue

                if is_first_run:
                    seen_list.append(post_id)
                    seen_set.add(post_id)
                    continue

                created_dt = _parse_iso_datetime(str(post.get("created_at") or ""))
                if created_dt is None or created_dt < cutoff_utc:
                    seen_list.append(post_id)
                    seen_set.add(post_id)
                    continue

                text = str(post.get("text") or "")
                if not is_target_post(text):
                    seen_list.append(post_id)
                    seen_set.add(post_id)
                    continue

                url = str(post.get("url") or f"https://x.com/{account}/status/{post_id}")
                try:
                    _send_discord_notification(
                        webhook_url=webhook_url,
                        account=account,
                        text=text,
                        url=url,
                        created_at=created_dt,
                        post_id=post_id,
                    )
                except Exception as exc:
                    failed_sends.append((account, post_id))
                    print(
                        f"Error sending Discord notification for @{account} post {post_id}: {exc}",
                        file=sys.stderr,
                    )
                    continue

                seen_list.append(post_id)
                seen_set.add(post_id)
                print(f"Notified @{account} post {post_id}")

            state[account] = seen_list[-MAX_SEEN_IDS:]
            state_changed = _save_state(STATE_FILE, state)
            if state_changed and _is_github_actions():
                try:
                    _commit_and_push_state(STATE_FILE)
                except Exception as exc:
                    failed_pushes.append(account)
                    print(
                        f"Error committing/pushing state for @{account}: {exc}",
                        file=sys.stderr,
                    )

        pending_accounts = next_pending
        if not pending_accounts:
            break

        non_exempt_pending = [
            acc for acc in pending_accounts if acc.lower() not in exempt_accounts
        ]
        if not non_exempt_pending:
            print(
                f"Note: only exempt account(s) remain after round {round_num} "
                f"({_format_account_list(pending_accounts)}); stopping without waiting.",
                file=sys.stderr,
            )
            break

        print(
            f"Round {round_num} finished with pending account(s): "
            f"{_format_account_list(pending_accounts)}. "
            f"Waiting {ROUND_RETRY_DELAY_SECONDS}s before round {round_num + 1}...",
            file=sys.stderr,
        )
        time.sleep(ROUND_RETRY_DELAY_SECONDS)

    failed_accounts = pending_accounts
    exempt_failed = [
        account for account in failed_accounts if account.lower() in exempt_accounts
    ]
    non_exempt_failed = [
        account for account in failed_accounts if account.lower() not in exempt_accounts
    ]

    if not succeeded_accounts:
        print(
            f"Error: failed to fetch all configured accounts "
            f"(failed: {_format_account_list(failed_accounts)}; "
            f"exempt: {_format_account_list(exempt_failed)}; "
            f"non-exempt: {_format_account_list(non_exempt_failed)}). "
            f"Exiting with code 1.",
            file=sys.stderr,
        )
        return 1

    print(
        f"Completed: {len(succeeded_accounts)} account(s) succeeded, "
        f"{len(failed_accounts)} account(s) failed, "
        f"{len(failed_sends)} notification(s) failed to send, "
        f"{len(failed_pushes)} state push(es) failed."
    )
    if non_exempt_failed or failed_sends or failed_pushes:
        failure_reasons: list[str] = []
        if non_exempt_failed:
            failure_reasons.append(
                f"non-exempt account fetch failure(s) "
                f"(failed: {_format_account_list(failed_accounts)}; "
                f"exempt: {_format_account_list(exempt_failed)}; "
                f"non-exempt: {_format_account_list(non_exempt_failed)})"
            )
        if failed_sends:
            failed_send_desc = ", ".join(
                f"@{acc}:{pid}" for acc, pid in failed_sends
            )
            failure_reasons.append(
                f"Discord notification send failure(s) "
                f"({len(failed_sends)}: {failed_send_desc})"
            )
        if failed_pushes:
            failure_reasons.append(
                f"state git commit/push failure(s) "
                f"({_format_account_list(failed_pushes)})"
            )
        print(
            f"Error: {'; '.join(failure_reasons)}. "
            f"State was saved for succeeded accounts. Exiting with code 1.",
            file=sys.stderr,
        )
        return 1
    if exempt_failed:
        print(
            f"Note: failed account(s) are all exempt "
            f"(failed: {_format_account_list(failed_accounts)}; "
            f"exempt: {_format_account_list(exempt_failed)}). "
            f"Exiting with code 0.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
