"""Offline unit tests for watcher/main.py (standard library only)."""

from __future__ import annotations

import contextlib
import io
import json
import os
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

import main as watcher_main  # noqa: E402


TICKET_TEXT = "【チケット情報】ライブ公演のチケット先行抽選受付が開始！10/12(日)23:59まで申込受付中"
NON_TICKET_TEXT = "本日もおつかれさまでした！"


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
    ) -> tuple[int, str, str, list[float]]:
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
            mock.patch.object(watcher_main, "fetch_latest", side_effect=fetch_side_effect),
            mock.patch.object(
                watcher_main.urllib.request, "urlopen", side_effect=urlopen_side_effect
            ),
            mock.patch.object(watcher_main.time, "sleep", side_effect=sleeps.append),
            heartbeat_cm,
            contextlib.redirect_stdout(stdout_buf),
            contextlib.redirect_stderr(stderr_buf),
        ):
            code = watcher_main.main()

        return code, stdout_buf.getvalue(), stderr_buf.getvalue(), sleeps

    def test_all_accounts_succeed_with_notification(self) -> None:
        sent_payloads: list[dict] = []

        def fake_fetch(account: str) -> list[dict]:
            if account == "acc1":
                return [_make_post("101", "acc1", TICKET_TEXT)]
            return [_make_post("201", "acc2", NON_TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            sent_payloads.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse(status=204)

        code, _out, _err, sleeps = self._run_main(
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
        self.assertEqual(sleeps, [watcher_main.INTER_ACCOUNT_DELAY_SECONDS])

    def test_all_accounts_succeed_no_matched_posts(self) -> None:
        urlopen_calls = 0

        def fake_fetch(account: str) -> list[dict]:
            return [_make_post(f"{account}-1", account, NON_TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            nonlocal urlopen_calls
            urlopen_calls += 1
            return _FakeHTTPResponse(status=204)

        code, _out, _err, _sleeps = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc1,acc2",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 0)
        self.assertEqual(urlopen_calls, 0)
        self.assertEqual(
            self._read_state(), {"acc1": ["acc1-1"], "acc2": ["acc2-1"]}
        )

    def test_non_exempt_fetch_failure_sends_other_and_exits_1(self) -> None:
        sent_payloads: list[dict] = []

        def fake_fetch(account: str) -> list[dict]:
            if account == "acc_fail":
                raise RuntimeError("RSS 500")
            return [_make_post("301", account, TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            sent_payloads.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse(status=204)

        code, _out, err, _sleeps = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc_fail,acc_ok",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "other_exempt",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 1)
        self.assertEqual(len(sent_payloads), 1)
        self.assertIn("@acc_ok", sent_payloads[0]["content"])
        self.assertEqual(self._read_state(), {"acc_ok": ["301"]})
        self.assertIn("non-exempt account fetch failure", err)

    def test_exempt_only_fetch_failure_exits_0(self) -> None:
        sent_payloads: list[dict] = []

        def fake_fetch(account: str) -> list[dict]:
            if account == "exempt_acc":
                raise RuntimeError("RSS 404")
            return [_make_post("401", account, TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            sent_payloads.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse(status=204)

        code, _out, err, _sleeps = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc_ok,exempt_acc",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "EXEMPT_ACC",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 0)
        self.assertEqual(len(sent_payloads), 1)
        self.assertEqual(self._read_state(), {"acc_ok": ["401"]})
        self.assertIn("all exempt", err)

    def test_send_fails_twice_then_succeeds(self) -> None:
        attempts = 0

        def fake_fetch(account: str) -> list[dict]:
            return [_make_post("501", account, TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise _http_error(503, "Service Unavailable")
            if attempts == 2:
                raise urllib.error.URLError("temporary network blip")
            return _FakeHTTPResponse(status=204)

        code, _out, err, sleeps = self._run_main(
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

        def fake_fetch(account: str) -> list[dict]:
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

        code, _out, err, sleeps = self._run_main(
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
                watcher_main.INTER_ACCOUNT_DELAY_SECONDS,
            ],
        )
        self.assertIn("attempt 1/3: HTTP 500", err)
        self.assertIn("attempt 2/3: HTTP 500", err)
        self.assertIn("attempt 3/3: HTTP 500", err)
        self.assertIn("Discord notification send failure(s)", err)
        self.assertIn("@acc1:601", err)

    def test_send_failure_on_exempt_account_still_exits_1(self) -> None:
        def fake_fetch(account: str) -> list[dict]:
            return [_make_post("701", account, TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            raise _http_error(404, "Unknown Webhook")

        code, _out, err, _sleeps = self._run_main(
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

    def test_all_fetches_fail_exits_1_without_saving_state(self) -> None:
        initial_state = {"acc1": ["existing-1"]}
        self._write_state(initial_state)

        def fake_fetch(account: str) -> list[dict]:
            raise RuntimeError("RSS down")

        def fake_urlopen(req, timeout=None):
            raise AssertionError("urlopen should not be called when all fetches fail")

        code, _out, err, _sleeps = self._run_main(
            env={
                "WATCH_ACCOUNTS": "acc1,acc2",
                "WATCH_FAIL_EXEMPT_ACCOUNTS": "acc1,acc2",
            },
            fetch_side_effect=fake_fetch,
            urlopen_side_effect=fake_urlopen,
        )

        self.assertEqual(code, 1)
        self.assertEqual(self._read_state(), initial_state)
        self.assertIn("failed to fetch all configured accounts", err)

    def test_heartbeat_succeeds_sends_jst_timestamp_only_and_proceeds(self) -> None:
        events: list[str] = []
        sent_payloads: list[dict] = []

        def fake_fetch(account: str) -> list[dict]:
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

        code, _out, err, sleeps = self._run_main(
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

        def fake_fetch(account: str) -> list[dict]:
            nonlocal fetch_calls
            fetch_calls += 1
            return [_make_post("901", account, TICKET_TEXT)]

        def fake_urlopen(req, timeout=None):
            nonlocal urlopen_attempts
            urlopen_attempts += 1
            raise _http_error(503, "Service Unavailable")

        code, _out, err, sleeps = self._run_main(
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

        def fake_fetch(account: str) -> list[dict]:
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

        code, _out, err, sleeps = self._run_main(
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
