"""Filter X posts to detect live-event ticket application or sales announcements."""

from __future__ import annotations

import re

STRONG_SIGNALS: tuple[str, ...] = (
    "申込開始",
    "申し込み開始",
    "受付開始",
    "販売開始",
    "発売開始",
    "チケット先行",
    "先行受付",
    "一般発売",
    "一般販売",
)

# Group overlapping variants (e.g. "申込" / "申し込み") so a single word
# like "申し込み" is counted as one weak signal rather than two.
WEAK_SIGNAL_GROUPS: tuple[tuple[str, ...], ...] = (
    ("チケット",),
    ("申し込み", "申込"),
    ("受付",),
    ("先行",),
    ("ライブ",),
    ("公演",),
)

MERCH_TERMS: tuple[str, ...] = (
    "通販",
    "グッズ",
    "受注",
    "POP UP",
    "POPUP",
    "ポップアップ",
)

_URL_RE = re.compile(r"https?://\S+")
_HASHTAG_RE = re.compile(r"[#＃]\S+")

_DATETIME_PATTERNS: tuple[re.Pattern[str], ...] = (
    # e.g. 12月10日, 1月5日
    re.compile(r"(?<!\d)(?:0?[1-9]|1[0-2])月(?:0?[1-9]|[12]\d|3[01])日"),
    # e.g. 2026/12/10, 2026-12-10
    re.compile(r"(?<!\d)\d{4}[/-](?:0?[1-9]|1[0-2])[/-](?:0?[1-9]|[12]\d|3[01])(?!\d)"),
    # e.g. 12/10, 5/1
    re.compile(r"(?<!\d)(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])(?!\d)"),
    # e.g. 18:00, 9:30
    re.compile(r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?!\d)"),
    # e.g. 18時, 12時30分
    re.compile(r"(?<!\d)(?:[01]?\d|2[0-3])時(?:[0-5]?\d分)?"),
)


def _has_datetime_expression(text: str) -> bool:
    return any(pattern.search(text) for pattern in _DATETIME_PATTERNS)


def _has_merch_term(text: str) -> bool:
    lowered = text.lower()
    return any(term.lower() in lowered for term in MERCH_TERMS)


def is_target_post(text: str) -> bool:
    """Return True if text suggests a live-event ticket application or sales start."""
    if not text:
        return False

    cleaned = _URL_RE.sub(" ", text)
    cleaned = _HASHTAG_RE.sub(" ", cleaned)

    if any(keyword in cleaned for keyword in STRONG_SIGNALS):
        return True

    weak_count = sum(
        1 for group in WEAK_SIGNAL_GROUPS if any(keyword in cleaned for keyword in group)
    )
    weak_match = weak_count >= 2 or (
        weak_count == 1 and _has_datetime_expression(cleaned)
    )

    if weak_match and _has_merch_term(cleaned):
        return False

    return weak_match


def _run_self_test() -> None:
    cases: list[tuple[str, bool, str]] = [
        # Strong signals
        (
            "【お知らせ】1stライブのチケット先行がスタートしました！",
            True,
            "strong signal: チケット先行",
        ),
        (
            "2nd LIVEの一般発売が本日よりスタート！詳細はこちら https://example.com/live",
            True,
            "strong signal: 一般発売",
        ),
        (
            "追加公演の申し込み開始しました。ぜひチェックしてください！",
            True,
            "strong signal: 申し込み開始",
        ),
        (
            "本日より先行受付を行います！お見逃しなく！",
            True,
            "strong signal: 先行受付",
        ),
        (
            "配信チケット販売開始しました！",
            True,
            "strong signal: 販売開始",
        ),
        # Two or more weak signals
        (
            "次回ライブのチケット情報を公開しました！",
            True,
            "two weak signals: ライブ + チケット",
        ),
        (
            "大阪公演の先行抽選についてご案内します。",
            True,
            "two weak signals: 公演 + 先行",
        ),
        # One weak signal + date/time expression
        (
            "次回ライブは12月10日 18:00から情報解禁予定です！",
            True,
            "one weak signal (ライブ) + date/time",
        ),
        (
            "チケットの詳細は5/15に発表いたします。",
            True,
            "one weak signal (チケット) + M/D date",
        ),
        (
            "公演の案内は12時より公開します。",
            True,
            "one weak signal (公演) + H時",
        ),
        # Negative cases
        (
            "今日もプロデュースお疲れさまでした！明日もよろしくお願いします！",
            False,
            "no signals",
        ),
        (
            "ライブ楽しかった！応援ありがとうございました！",
            False,
            "single weak signal without date/time",
        ),
        (
            "キャンペーンの申し込みはこちらから https://example.com/2026/12/10",
            False,
            "single weak signal (申し込み not double-counted; URL date ignored)",
        ),
        (
            "12月10日 18:00より生配信を実施します！",
            False,
            "date/time only without weak signal",
        ),
        (
            "",
            False,
            "empty string",
        ),
        # Merch veto on weak-signal matches
        (
            "【POP UP SHOP】事後通販の受付期間まもなく終了！グッズのご注文は12/7 23:59まで！ https://example.com/shop",
            False,
            "merch veto (rule C): POP UP SHOP + 通販/グッズ + 受付 + date/time",
        ),
        (
            "1stライブ公式グッズの受注通販を受付中！受付は12月10日 23:59まで。",
            False,
            "merch veto (rule B): ライブ + 受付 + グッズ/受注/通販",
        ),
        (
            "ポップアップストアの事後通販は12/7 23:59で受付が終了します。",
            False,
            "merch veto (rule C): ポップアップ/通販 + 受付 + date/time",
        ),
        (
            "【お知らせ】1stライブのチケット先行受付スタート！あわせて公式グッズの通販もご案内中です。",
            True,
            "strong signal overrides merch veto: チケット先行/先行受付 + グッズ/通販",
        ),
        (
            "次回公演の抽選受付は12/7 23:59までとなります。",
            True,
            "weak-path non-merch post still matches: 公演 + 受付 + date/time",
        ),
        # Hashtag exclusion
        (
            "L高のCMを公開中！ただいま入学受付中！詳細はこちら https://example.com/lhigh #イキヅライブ",
            False,
            "hashtag excluded (weak signal): 入学受付中 + #イキヅライブ",
        ),
        (
            "本日もお知らせをお届けします！詳細は公式サイトをご確認ください。 #チケット先行 #イキヅライブ",
            False,
            "hashtag excluded (strong signal): #チケット先行 only in hashtag",
        ),
        (
            "ただいま入学受付中です！詳細はこちら #12月10日 #イキヅライブ",
            False,
            "hashtag excluded (date/time): date only in hashtag",
        ),
        (
            "次回ライブのチケット情報を公開しました！ #グッズ",
            True,
            "hashtag excluded (merch veto): #グッズ in hashtag does not veto",
        ),
    ]

    failed = 0
    for text, expected, label in cases:
        actual = is_target_post(text)
        status = "PASS" if actual == expected else "FAIL"
        if actual != expected:
            failed += 1
        print(f"[{status}] {label}: expected={expected}, actual={actual}")

    if failed:
        raise SystemExit(f"{failed} self-test case(s) failed")
    print(f"All {len(cases)} self-test cases passed.")


if __name__ == "__main__":
    _run_self_test()
