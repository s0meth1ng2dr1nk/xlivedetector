"""Poll configured X accounts and send Discord notifications for ticket posts."""

from __future__ import annotations

import json
import os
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
INTER_ACCOUNT_DELAY_SECONDS = 60
DISCORD_TIMEOUT_SECONDS = 20
DISCORD_MAX_ATTEMPTS = 3
DISCORD_RETRY_DELAY_SECONDS = 10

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


def _save_state(path: Path, state: dict[str, list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    trimmed = {
        account: ids[-MAX_SEEN_IDS:] for account, ids in state.items()
    }
    tmp_path = path.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        json.dump(trimmed, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    tmp_path.replace(path)


def _post_discord_message(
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
    _post_discord_message(
        webhook_url=webhook_url,
        content=content,
        target=target,
    )


def _send_discord_heartbeat(webhook_url: str, run_at: datetime) -> None:
    timestamp_jst = run_at.astimezone(JST).strftime("%Y-%m-%d %H:%M JST")
    content = f"🟢 X監視チェック実行（{timestamp_jst}）"
    _post_discord_message(
        webhook_url=webhook_url,
        content=content,
        target="heartbeat",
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

    state, is_first_run = _load_state(STATE_FILE)
    if is_first_run:
        print(
            f"State file {STATE_FILE} does not exist; initializing seen IDs without notifying."
        )

    now_utc = datetime.now(timezone.utc)
    cutoff_utc = now_utc - timedelta(hours=window_hours)

    succeeded_accounts = 0
    failed_accounts: list[str] = []
    failed_sends: list[tuple[str, str]] = []

    for idx, account in enumerate(accounts):
        if idx > 0:
            time.sleep(INTER_ACCOUNT_DELAY_SECONDS)

        try:
            posts = fetch_latest(account)
        except Exception as exc:
            failed_accounts.append(account)
            print(f"Error fetching @{account}: {exc}", file=sys.stderr)
            continue

        succeeded_accounts += 1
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

    exempt_failed = [
        account for account in failed_accounts if account.lower() in exempt_accounts
    ]
    non_exempt_failed = [
        account for account in failed_accounts if account.lower() not in exempt_accounts
    ]

    if succeeded_accounts == 0:
        try:
            _send_discord_heartbeat(webhook_url=webhook_url, run_at=now_utc)
        except Exception as exc:
            print(
                f"Error sending Discord heartbeat: {exc}",
                file=sys.stderr,
            )
        print(
            f"Error: failed to fetch all configured accounts "
            f"(failed: {_format_account_list(failed_accounts)}; "
            f"exempt: {_format_account_list(exempt_failed)}; "
            f"non-exempt: {_format_account_list(non_exempt_failed)}). "
            f"Exiting with code 1.",
            file=sys.stderr,
        )
        return 1

    _save_state(STATE_FILE, state)
    heartbeat_failed = False
    try:
        _send_discord_heartbeat(webhook_url=webhook_url, run_at=now_utc)
    except Exception as exc:
        heartbeat_failed = True
        print(
            f"Error sending Discord heartbeat: {exc}",
            file=sys.stderr,
        )

    print(
        f"Completed: {succeeded_accounts} account(s) succeeded, "
        f"{len(failed_accounts)} account(s) failed, "
        f"{len(failed_sends)} notification(s) failed to send."
    )
    if non_exempt_failed or failed_sends or heartbeat_failed:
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
        if heartbeat_failed:
            failure_reasons.append("Discord heartbeat send failure")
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
