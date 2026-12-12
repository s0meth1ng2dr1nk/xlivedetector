"""Offline unit tests for watcher/main.py and watcher/fetch.py (standard library only)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

_WATCHER_DIR = Path(__file__).resolve().parent
if str(_WATCHER_DIR) not in sys.path:
    sys.path.insert(0, str(_WATCHER_DIR))

import fetch as watcher_fetch  # noqa: E402
import main as watcher_main  # noqa: E402


TICKET_TEXT = "【チケット情報】ライブ公演のチケット先行抽選受付が開始！10/12(日)23:59まで申込受付中"
NON_TICKET_TEXT = "本日もおつかれさまでした！"

SAMPLE_RSS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>Test Feed</title>
    <item>
      <title>Test Post</title>
      <description>ライブチケット先行受付開始！</description>
      <link>https://x.com/acc1/status/1234567890</link>
      <dc:creator>@acc1</dc:creator>
      <pubDate>Sat, 12 Dec 2026 10:00:00 +0000</pubDate>
    </item>
  </channel>
</rss>
"""


class _FakeHTTPResponse:
    def __init__(self, status: int = 204, body: bytes = b"") -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


def _recent_iso(hours_ago: float = 1.0) -> str:
    dt = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return dt.isoformat().replace("+00:00", "Z")


def _make_post(
    post_id: str,
    account: str,
    text: str = TICKET_TEXT,
    hours_ago: float = 1.0,
) -> dict:
    return {
        "id": post_id,
        "text": text,
        "created_at": _recent_iso(hours_ago=hours_ago),
        "url": f"https://x.com/{account}/status/{post_id}",
    }


def _http_error(code: int, reason: str = "Server Error") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="https://discord.example/api/webhooks/test",
        code=code,
        msg=reason,
        hdrs=None,
        fp=io.BytesIO(b""),
    )


class TestWatcherMain(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.state_file = Path(self._tmpdir.name) / "seen.json"
        # Pre-seed state file so runs are not treated as first-run initialization.
        self._write_state({})

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _write_state(self, state: dict[str, list[str]]) -> None:
        self.state_file.write_text(
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def _read_state(self) -> dict[str, list[str]]:
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def _run_main(
        self,
        *,
        env: dict[str, str],
        fetch_side_effect,
        urlopen_side_effect,
        mock_heartbeat: bool = True,
        commit_push_side_effect=None,
    ) -> tuple[int, str, str, list[float], mock.MagicMock]:
        sleeps: list[float] = []
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()

        base_env = {
            "DISCORD_WEBHOOK_URL": "https://discord.example/api/webhooks/test",
            "WATCH_WINDOW_HOURS": "48",
        }
        base_env.update(env)

        heartbeat_cm = (
            mock.patch.object(
                watcher_main, "_send_discord_heartbeat", return_value=None
            )
            if mock_heartbeat
            else contextlib.nullcontext()
        )

        with (
            mock.patch.dict(os.environ, base_env, clear=True),
            mock.patch.object(watcher_main, "STATE_FILE", self.state_file),
            mock.patch.object(
                watcher_main, "fetch_latest", side_effect=fetch_side_effect
            ),
            mock.patch.object(
                watcher_main.urllib.request, "urlopen", side_effect=urlopen_side_effect
            ),
            mock.patch.object(watcher_main.time, "sleep", side_effect=sleeps.append),
            mock.patch.object(
                watcher_main,
                "_commit_and_push_state",
                side_effect=commit_push_side_effect,
            ) as mock_commit_push,
            heartbeat_cm,
            contextlib.redirect_stdout(stdout_buf),
            contextlib.redirect_stderr(stderr_buf),
        ):
            code = watcher_main.main()

        return code, stdout_buf.getvalue(), stderr_buf.getvalue(), sleeps, mock_commit_push

    def test_all_accounts_succeed_with_notification(self) -> None:
        sent_payloads: list[dict] = []

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            if account == "acc1":
                return [_make_post("101", "acc1", TICKET_TEXT)]
            return [_make_post("201", "acc2", NON_TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            sent_payloads.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse(status=204)

        code, _out, _err, sleeps, mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc1,acc2",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 0)
        self.assertEqual(len(sent_payloads), 1)
        self.assertIn("@acc1", sent_payloads[0]["content"])
        self.assertEqual(self._read_state(), {"acc1": ["101"], "acc2": ["201"]})
        self.assertEqual(sleeps, [])
        mock_commit_push.assert_not_called()

    def test_all_accounts_succeed_no_matched_posts(self) -> None:
        urlopen_calls = 0

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            return [_make_post(f"{account}-1", account, NON_TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            nonlocal urlopen_calls
            urlopen_calls += 1
            return _FakeHTTPResponse(status=204)

        code, _out, _err, sleeps, mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc1,acc2",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 0)
        self.assertEqual(urlopen_calls, 0)
        self.assertEqual(sleeps, [])
        self.assertEqual(
            self._read_state(), {"acc1": ["acc1-1"], "acc2": ["acc2-1"]}
        )
        mock_commit_push.assert_not_called()

    def test_round_robin_order_and_sleep_between_rounds_only(self) -> None:
        fetch_history: list[tuple[str, int | None]] = []
        sent_payloads: list[dict] = []

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            fetch_history.append((account, round_num))
            if account == "A" and round_num == 1:
                return [_make_post("a1", "A", TICKET_TEXT)]
            if account == "B" and round_num == 2:
                return [_make_post("b1", "B", TICKET_TEXT)]
            if account == "C" and round_num == 3:
                return [_make_post("c1", "C", NON_TICKET_TEXT)]
            raise RuntimeError(f"RSS 500 on round {round_num}")

        def fake_urlopen(req, timeout=None):
            sent_payloads.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse(status=204)

        code, _out, _err, sleeps, _mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "A,B,C",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 0)
        self.assertEqual(
            fetch_history,
            [
                ("A", 1),
                ("B", 1),
                ("C", 1),
                ("B", 2),
                ("C", 2),
                ("C", 3),
            ],
        )
        # Wait 300s between rounds 1->2 and 2->3, and do NOT wait after round 3.
        self.assertEqual(
            sleeps,
            [
                watcher_main.ROUND_RETRY_DELAY_SECONDS,
                watcher_main.ROUND_RETRY_DELAY_SECONDS,
            ],
        )
        self.assertEqual(len(sent_payloads), 2)
        self.assertEqual(
            self._read_state(),
            {"A": ["a1"], "B": ["b1"], "C": ["c1"]},
        )

    def test_immediate_save_and_commit_push_on_account_success(self) -> None:
        events: list[tuple[str, dict[str, list[str]]]] = []

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            events.append((f"fetch:{account}:r{round_num}", self._read_state()))
            if account == "A":
                return [_make_post("a1", "A", NON_TICKET_TEXT)]
            if account == "B" and round_num == 1:
                raise RuntimeError("RSS 500")
            return [_make_post("b1", "B", NON_TICKET_TEXT)]

        def fake_commit_push(state_file: Path) -> None:
            self.assertEqual(state_file, self.state_file)
            events.append(("commit_push", self._read_state()))

        def fake_urlopen(req, timeout=None):
            raise AssertionError("urlopen should not be called for non-ticket posts")

        code, _out, _err, sleeps, mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "A,B",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "",
                "GITHUB_ACTIONS": "true",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
            commit_push_side_effect=fake_commit_push,
        )

        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [watcher_main.ROUND_RETRY_DELAY_SECONDS])
        self.assertEqual(mock_commit_push.call_count, 2)
        self.assertEqual(
            events,
            [
                ("fetch:A:r1", {}),
                ("commit_push", {"A": ["a1"]}),
                ("fetch:B:r1", {"A": ["a1"]}),
                ("fetch:B:r2", {"A": ["a1"]}),
                ("commit_push", {"A": ["a1"], "B": ["b1"]}),
            ],
        )

    def test_no_commit_push_when_state_unchanged(self) -> None:
        self._write_state({"acc1": ["101"]})

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            return [_make_post("101", "acc1", TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            raise AssertionError("already seen post should not notify")

        code, _out, _err, sleeps, mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc1",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "",
                "GITHUB_ACTIONS": "true",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [])
        mock_commit_push.assert_not_called()

    def test_exempt_only_remaining_exits_0_without_waiting(self) -> None:
        fetch_history: list[tuple[str, int | None]] = []
        sent_payloads: list[dict] = []

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            fetch_history.append((account, round_num))
            if account == "exempt_acc":
                raise RuntimeError("RSS 404")
            return [_make_post("401", account, TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            sent_payloads.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse(status=204)

        code, _out, err, sleeps, _mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc_ok,exempt_acc",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "EXEMPT_ACC",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 0)
        self.assertEqual(fetch_history, [("acc_ok", 1), ("exempt_acc", 1)])
        self.assertEqual(sleeps, [])
        self.assertEqual(len(sent_payloads), 1)
        self.assertEqual(self._read_state(), {"acc_ok": ["401"]})
        self.assertIn("all exempt", err)

    def test_exempt_only_remaining_after_retry_round_exits_0_without_extra_wait(
        self,
    ) -> None:
        fetch_history: list[tuple[str, int | None]] = []

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            fetch_history.append((account, round_num))
            if account == "acc_ok":
                return [_make_post("1", "acc_ok", NON_TICKET_TEXT)]
            if account == "acc_retry" and round_num == 2:
                return [_make_post("2", "acc_retry", NON_TICKET_TEXT)]
            raise RuntimeError("RSS 500")

        def fake_urlopen(req, timeout=None):
            raise AssertionError("urlopen should not be called")

        code, _out, err, sleeps, _mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc_ok,acc_retry,exempt_acc",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "exempt_acc",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 0)
        self.assertEqual(
            fetch_history,
            [
                ("acc_ok", 1),
                ("acc_retry", 1),
                ("exempt_acc", 1),
                ("acc_retry", 2),
                ("exempt_acc", 2),
            ],
        )
        # Only one 300s sleep between round 1 and round 2; no wait after round 2.
        self.assertEqual(sleeps, [watcher_main.ROUND_RETRY_DELAY_SECONDS])
        self.assertEqual(
            self._read_state(), {"acc_ok": ["1"], "acc_retry": ["2"]}
        )
        self.assertIn("all exempt", err)

    def test_send_fails_twice_then_succeeds(self) -> None:
        attempts = 0

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            return [_make_post("501", account, TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise _http_error(503, "Service Unavailable")
            if attempts == 2:
                raise urllib.error.URLError("temporary network blip")
            return _FakeHTTPResponse(status=204)

        code, _out, err, sleeps, _mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc1",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 0)
        self.assertEqual(attempts, 3)
        self.assertEqual(self._read_state(), {"acc1": ["501"]})
        self.assertEqual(
            sleeps,
            [
                watcher_main.DISCORD_RETRY_DELAY_SECONDS,
                watcher_main.DISCORD_RETRY_DELAY_SECONDS,
            ],
        )
        self.assertIn("attempt 1/3: HTTP 503", err)
        self.assertIn("attempt 2/3:", err)
        self.assertIn("attempt 3/3: HTTP 204", err)

    def test_send_fails_all_attempts_keeps_unseen_saves_state_exits_1(self) -> None:
        sent_to_acc2 = 0
        acc1_attempts = 0

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            if account == "acc1":
                return [_make_post("601", "acc1", TICKET_TEXT)]
            return [_make_post("602", "acc2", TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            nonlocal sent_to_acc2, acc1_attempts
            payload = json.loads(req.data.decode("utf-8"))
            if "@acc1" in payload["content"]:
                acc1_attempts += 1
                raise _http_error(500, "Internal Server Error")
            sent_to_acc2 += 1
            return _FakeHTTPResponse(status=204)

        code, _out, err, sleeps, _mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc1,acc2",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 1)
        self.assertEqual(acc1_attempts, watcher_main.DISCORD_MAX_ATTEMPTS)
        self.assertEqual(sent_to_acc2, 1)
        # acc1 post 601 stays unseen; acc2 post 602 is saved as seen.
        self.assertEqual(self._read_state(), {"acc1": [], "acc2": ["602"]})
        self.assertEqual(
            sleeps,
            [
                watcher_main.DISCORD_RETRY_DELAY_SECONDS,
                watcher_main.DISCORD_RETRY_DELAY_SECONDS,
            ],
        )
        self.assertIn("attempt 1/3: HTTP 500", err)
        self.assertIn("attempt 2/3: HTTP 500", err)
        self.assertIn("attempt 3/3: HTTP 500", err)
        self.assertIn("Discord notification send failure(s)", err)
        self.assertIn("@acc1:601", err)

    def test_send_failure_on_exempt_account_still_exits_1(self) -> None:
        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            return [_make_post("701", account, TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            raise _http_error(404, "Unknown Webhook")

        code, _out, err, _sleeps, _mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "exempt_acc",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "exempt_acc",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 1)
        self.assertEqual(self._read_state(), {"exempt_acc": []})
        self.assertIn("Discord notification send failure(s)", err)

    def test_push_failure_continues_processing_and_exits_1(self) -> None:
        sent_payloads: list[dict] = []
        push_attempts = 0

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            if account == "acc1":
                return [_make_post("p1", "acc1", TICKET_TEXT)]
            return [_make_post("p2", "acc2", TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            sent_payloads.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse(status=204)

        def fake_commit_push(state_file: Path) -> None:
            nonlocal push_attempts
            push_attempts += 1
            if push_attempts == 1:
                raise RuntimeError("git push failed (code 1): non-fast-forward")

        code, _out, err, sleeps, _mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc1,acc2",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "",
                "GITHUB_ACTIONS": "true",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
            commit_push_side_effect=fake_commit_push,
        )

        self.assertEqual(code, 1)
        self.assertEqual(push_attempts, 2)
        self.assertEqual(len(sent_payloads), 2)
        self.assertEqual(self._read_state(), {"acc1": ["p1"], "acc2": ["p2"]})
        self.assertEqual(sleeps, [])
        self.assertIn("Error committing/pushing state for @acc1", err)
        self.assertIn("state git commit/push failure(s)", err)
        self.assertIn("@acc1", err)

    def test_all_fetches_fail_exits_1_without_saving_state(self) -> None:
        initial_state = {"acc1": ["existing-1"]}
        self._write_state(initial_state)

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            raise RuntimeError("RSS down")

        def fake_urlopen(req, timeout=None):
            raise AssertionError("urlopen should not be called when all fetches fail")

        code, _out, err, sleeps, mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc1,acc2",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "acc1,acc2",
                "GITHUB_ACTIONS": "true",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 1)
        self.assertEqual(sleeps, [])
        self.assertEqual(self._read_state(), initial_state)
        self.assertIn("failed to fetch all configured accounts", err)
        mock_commit_push.assert_not_called()

    def test_heartbeat_succeeds_sends_jst_timestamp_only_and_proceeds(self) -> None:
        events: list[str] = []
        sent_payloads: list[dict] = []

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            events.append(f"fetch:{account}")
            return [_make_post("801", account, TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            payload = json.loads(req.data.decode("utf-8"))
            sent_payloads.append(payload)
            if len(sent_payloads) == 1:
                events.append("heartbeat")
            else:
                events.append("notification")
            return _FakeHTTPResponse(status=204)

        code, _out, err, sleeps, _mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc1",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
            mock_heartbeat=False,
        )

        self.assertEqual(code, 0)
        self.assertEqual(events, ["heartbeat", "fetch:acc1", "notification"])
        self.assertEqual(len(sent_payloads), 2)
        heartbeat_payload = sent_payloads[0]
        self.assertEqual(set(heartbeat_payload.keys()), {"content"})
        self.assertRegex(
            heartbeat_payload["content"],
            r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} JST$",
        )
        self.assertEqual(
            watcher_main._format_heartbeat_jst(
                datetime(2026, 12, 7, 12, 17, 45, tzinfo=timezone.utc)
            ),
            "2026-12-07 21:17 JST",
        )
        self.assertIn("@acc1", sent_payloads[1]["content"])
        self.assertEqual(self._read_state(), {"acc1": ["801"]})
        self.assertEqual(sleeps, [])
        self.assertIn("[discord] heartbeat attempt 1/3: HTTP 204", err)

    def test_heartbeat_fails_all_attempts_exits_1_without_fetching_or_saving_state(
        self,
    ) -> None:
        initial_state = {"acc1": ["existing-1"]}
        self._write_state(initial_state)
        fetch_calls = 0
        urlopen_attempts = 0

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            nonlocal fetch_calls
            fetch_calls += 1
            return [_make_post("901", account, TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            nonlocal urlopen_attempts
            urlopen_attempts += 1
            raise _http_error(503, "Service Unavailable")

        code, _out, err, sleeps, _mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc1,acc2",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
            mock_heartbeat=False,
        )

        self.assertEqual(code, 1)
        self.assertEqual(urlopen_attempts, watcher_main.DISCORD_MAX_ATTEMPTS)
        self.assertEqual(fetch_calls, 0)
        self.assertEqual(self._read_state(), initial_state)
        self.assertEqual(
            sleeps,
            [
                watcher_main.DISCORD_RETRY_DELAY_SECONDS,
                watcher_main.DISCORD_RETRY_DELAY_SECONDS,
            ],
        )
        self.assertIn("[discord] heartbeat attempt 1/3: HTTP 503", err)
        self.assertIn("[discord] heartbeat attempt 2/3: HTTP 503", err)
        self.assertIn("[discord] heartbeat attempt 3/3: HTTP 503", err)
        self.assertIn("Error sending Discord heartbeat:", err)

    def test_heartbeat_retries_then_succeeds_and_proceeds(self) -> None:
        heartbeat_attempts = 0
        fetch_calls = 0

        def fake_fetch(account: str, round_num: int | None = None) -> list[dict]:
            nonlocal fetch_calls
            fetch_calls += 1
            return [_make_post("951", account, NON_TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            nonlocal heartbeat_attempts
            heartbeat_attempts += 1
            if heartbeat_attempts == 1:
                raise _http_error(503, "Service Unavailable")
            if heartbeat_attempts == 2:
                raise urllib.error.URLError("temporary network blip")
            return _FakeHTTPResponse(status=204)

        code, _out, err, sleeps, _mock_commit_push = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc1",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
            mock_heartbeat=False,
        )

        self.assertEqual(code, 0)
        self.assertEqual(heartbeat_attempts, 3)
        self.assertEqual(fetch_calls, 1)
        self.assertEqual(self._read_state(), {"acc1": ["951"]})
        self.assertEqual(
            sleeps,
            [
                watcher_main.DISCORD_RETRY_DELAY_SECONDS,
                watcher_main.DISCORD_RETRY_DELAY_SECONDS,
            ],
        )
        self.assertIn("[discord] heartbeat attempt 1/3: HTTP 503", err)
        self.assertIn("[discord] heartbeat attempt 2/3:", err)
        self.assertIn("[discord] heartbeat attempt 3/3: HTTP 204", err)


class TestCommitAndPushState(unittest.TestCase):
    def test_commit_and_push_runs_expected_git_commands(self) -> None:
        calls: list[list[str]] = []

        def fake_run_git(args: list[str]) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            if args[:2] == ["diff", "--cached"]:
                return subprocess.CompletedProcess(["git", *args], 1, "", "")
            return subprocess.CompletedProcess(["git", *args], 0, "", "")

        with mock.patch.object(watcher_main, "_run_git", side_effect=fake_run_git):
            watcher_main._commit_and_push_state(Path("state/seen.json"))

        self.assertEqual(
            calls,
            [
                ["add", "state/seen.json"],
                ["diff", "--cached", "--quiet", "--", "state/seen.json"],
                [
                    "-c",
                    "user.name=github-actions[bot]",
                    "-c",
                    "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                    "commit",
                    "-m",
                    "Update watcher seen state",
                ],
                ["push", "origin", "main"],
            ],
        )

    def test_commit_and_push_skips_when_nothing_staged(self) -> None:
        calls: list[list[str]] = []

        def fake_run_git(args: list[str]) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            return subprocess.CompletedProcess(["git", *args], 0, "", "")

        with mock.patch.object(watcher_main, "_run_git", side_effect=fake_run_git):
            watcher_main._commit_and_push_state(Path("state/seen.json"))

        self.assertEqual(
            calls,
            [
                ["add", "state/seen.json"],
                ["diff", "--cached", "--quiet", "--", "state/seen.json"],
            ],
        )

    def test_commit_and_push_raises_on_push_error(self) -> None:
        def fake_run_git(args: list[str]) -> subprocess.CompletedProcess[str]:
            if args[:2] == ["diff", "--cached"]:
                return subprocess.CompletedProcess(["git", *args], 1, "", "")
            if args[0] == "push":
                return subprocess.CompletedProcess(
                    ["git", *args], 1, "", "rejected"
                )
            return subprocess.CompletedProcess(["git", *args], 0, "", "")

        with mock.patch.object(watcher_main, "_run_git", side_effect=fake_run_git):
            with self.assertRaisesRegex(RuntimeError, "git push failed"):
                watcher_main._commit_and_push_state(Path("state/seen.json"))


class TestFetchLatest(unittest.TestCase):
    def test_fetch_latest_single_attempt_success_logs_round_and_status(self) -> None:
        stderr_buf = io.StringIO()
        with (
            mock.patch.object(
                watcher_fetch, "_http_get", return_value=(200, SAMPLE_RSS_XML)
            ) as mock_get,
            contextlib.redirect_stderr(stderr_buf),
        ):
            items = watcher_fetch.fetch_latest("acc1", round_num=2)

        self.assertEqual(mock_get.call_count, 1)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], "1234567890")
        self.assertIn("[rss] round 2 @acc1: HTTP 200 (1 item(s))", stderr_buf.getvalue())

    def test_fetch_latest_single_attempt_http_error_does_not_retry(self) -> None:
        stderr_buf = io.StringIO()
        with (
            mock.patch.object(
                watcher_fetch, "_http_get", side_effect=_http_error(500, "Server Error")
            ) as mock_get,
            contextlib.redirect_stderr(stderr_buf),
        ):
            with self.assertRaises(RuntimeError):
                watcher_fetch.fetch_latest("acc1", round_num=1)

        self.assertEqual(mock_get.call_count, 1)
        self.assertIn("[rss] round 1 @acc1: HTTP 500", stderr_buf.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
