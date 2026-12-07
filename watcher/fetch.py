"""Fetch latest posts from an X (Twitter) account without auth or paid APIs."""

from __future__ import annotations

import email.utils
import html
import json
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

FXTWITTER_RSS_URL = "https://fxtwitter.com/{screen_name}/feed.xml"

REQUEST_TIMEOUT = 20
RSS_MAX_ATTEMPTS = 3
RSS_RETRY_DELAY_SECONDS = 30

_TAG_BR_RE = re.compile(r"<(?:br\s*/?|/p|/div)>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_STATUS_ID_RE = re.compile(r"/status(?:es)?/(\d+)")
_LINK_USER_RE = re.compile(r"https?://[^/]+/([^/]+)/status(?:es)?/\d+", re.IGNORECASE)


def _http_get(url: str, accept: str = "*/*") -> tuple[int | None, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": accept,
            "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
        status = getattr(resp, "status", None)
        if status is None and hasattr(resp, "getcode"):
            status = resp.getcode()
        charset = resp.headers.get_content_charset() or "utf-8"
        return status, resp.read().decode(charset, errors="replace")


def _clean_html(raw: str) -> str:
    text = _TAG_BR_RE.sub("\n", raw)
    text = _HTML_TAG_RE.sub("", text)
    text = html.unescape(text)
    lines = [line.rstrip() for line in text.splitlines()]
    return "\n".join(lines).strip()


def _to_iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


def _parse_rfc822_date(value: str) -> str:
    dt = email.utils.parsedate_to_datetime(value.strip())
    return _to_iso_utc(dt)


def _extract_creator(item: ET.Element) -> str | None:
    for child in item:
        tag = child.tag
        if tag.endswith("}creator") or tag in ("dc:creator", "creator", "author"):
            if child.text and child.text.strip():
                return child.text.strip()
    return None


def _matches_screen_name(creator: str, screen_name: str) -> bool:
    target = screen_name.lower()
    cleaned = creator.strip().lower()
    if cleaned.lstrip("@") == target:
        return True
    # Matches patterns like "Display Name (@screen_name)" or "@screen_name"
    if re.search(rf"(?:^|[\s(])@{re.escape(target)}(?:$|[\s)])", cleaned):
        return True
    return False


def _is_reply_rss(title: str, text: str) -> bool:
    t = title.strip()
    if t.startswith("R to @") or t.startswith("Replying to ") or t.startswith("@"):
        return True
    body = text.lstrip()
    if body.startswith("@") or body.startswith("Replying to @"):
        return True
    return False


def _parse_fxtwitter_rss(xml_text: str, screen_name: str, limit: int) -> list[dict]:
    root = ET.fromstring(xml_text)

    channel = root.find("channel")
    if channel is None:
        raise ValueError("RSS feed missing <channel> element")

    items: list[dict] = []
    seen_ids: set[str] = set()
    target_lower = screen_name.lower()

    for elem in channel.findall("item"):
        link = (elem.findtext("link") or "").strip()
        if not link:
            continue

        id_match = _STATUS_ID_RE.search(link)
        if not id_match:
            continue
        post_id = id_match.group(1)
        if post_id in seen_ids:
            continue

        creator = _extract_creator(elem)
        if creator is not None:
            if not _matches_screen_name(creator, screen_name):
                continue
        else:
            user_match = _LINK_USER_RE.search(link)
            if user_match and user_match.group(1).lower() != target_lower:
                continue

        # Also drop if link explicitly points to another user's status
        user_match = _LINK_USER_RE.search(link)
        if user_match and user_match.group(1).lower() != target_lower:
            continue

        title = (elem.findtext("title") or "").strip()
        raw_desc = elem.findtext("description") or ""
        text = _clean_html(raw_desc)

        # Skip retweets and replies
        if title.startswith("RT by ") or text.startswith("RT @"):
            continue
        if _is_reply_rss(title, text):
            continue

        pub_date = (elem.findtext("pubDate") or "").strip()
        if not pub_date:
            continue
        try:
            created_at = _parse_rfc822_date(pub_date)
        except (TypeError, ValueError):
            continue

        seen_ids.add(post_id)
        items.append(
            {
                "id": post_id,
                "text": text,
                "created_at": created_at,
                "url": link,
            }
        )
        if len(items) >= limit:
            break

    return items


def fetch_latest(screen_name: str, limit: int = 20) -> list[dict]:
    """Fetch latest original posts by screen_name via FxTwitter RSS.

    Retries up to RSS_MAX_ATTEMPTS times with RSS_RETRY_DELAY_SECONDS between
    attempts, logging each attempt to stderr. An empty list (all items filtered
    out) is returned normally. Raises RuntimeError if all attempts fail.
    """
    screen_name = screen_name.strip().lstrip("@")
    if not screen_name:
        raise ValueError("screen_name must not be empty")

    url = FXTWITTER_RSS_URL.format(screen_name=screen_name)
    last_error: Exception | None = None

    for attempt in range(1, RSS_MAX_ATTEMPTS + 1):
        status: int | None = None
        try:
            status, xml_text = _http_get(
                url, accept="application/rss+xml, application/xml, text/xml, */*"
            )
            items = _parse_fxtwitter_rss(xml_text, screen_name, limit)
        except urllib.error.HTTPError as exc:
            last_error = exc
            print(
                f"[rss] @{screen_name} attempt {attempt}/{RSS_MAX_ATTEMPTS}: "
                f"HTTP {exc.code} ({type(exc).__name__}: {exc})",
                file=sys.stderr,
            )
        except Exception as exc:
            last_error = exc
            status_part = f"HTTP {status} " if status is not None else ""
            print(
                f"[rss] @{screen_name} attempt {attempt}/{RSS_MAX_ATTEMPTS}: "
                f"{status_part}failed ({type(exc).__name__}: {exc})",
                file=sys.stderr,
            )
        else:
            status_part = f"HTTP {status}" if status is not None else "OK"
            print(
                f"[rss] @{screen_name} attempt {attempt}/{RSS_MAX_ATTEMPTS}: "
                f"{status_part} ({len(items)} item(s))",
                file=sys.stderr,
            )
            return items

        if attempt < RSS_MAX_ATTEMPTS:
            time.sleep(RSS_RETRY_DELAY_SECONDS)

    raise RuntimeError(
        f"Failed to fetch RSS for @{screen_name} after {RSS_MAX_ATTEMPTS} attempts: "
        f"{type(last_error).__name__}: {last_error}"
    ) from last_error


def main() -> int:
    screen_name = sys.argv[1] if len(sys.argv) > 1 else "gkmas_official"
    items = fetch_latest(screen_name)
    for item in items:
        print(json.dumps(item, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
