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
SYNDICATION_URL = (
    "https://syndication.twitter.com/srv/timeline-profile/screen-name/{screen_name}"
)

REQUEST_TIMEOUT = 20
RSS_MAX_ATTEMPTS = 3
RSS_RETRY_DELAY_SECONDS = 30

_TAG_BR_RE = re.compile(r"<(?:br\s*/?|/p|/div)>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_STATUS_ID_RE = re.compile(r"/status(?:es)?/(\d+)")
_LINK_USER_RE = re.compile(r"https?://[^/]+/([^/]+)/status(?:es)?/\d+", re.IGNORECASE)
_NEXT_DATA_RE = re.compile(
    r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)


class RateLimitError(RuntimeError):
    """Raised when an upstream endpoint responds with HTTP 429."""


def _http_get(url: str, accept: str = "*/*") -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": accept,
            "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read().decode(charset, errors="replace")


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


def _parse_twitter_date(value: str) -> str:
    raw = value.strip()
    try:
        dt = datetime.strptime(raw, "%a %b %d %H:%M:%S %z %Y")
        return _to_iso_utc(dt)
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        return _to_iso_utc(dt)
    except (TypeError, ValueError):
        pass
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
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


def _fetch_from_fxtwitter_rss(screen_name: str, limit: int) -> list[dict]:
    url = FXTWITTER_RSS_URL.format(screen_name=screen_name)
    xml_text = _http_get(
        url, accept="application/rss+xml, application/xml, text/xml, */*"
    )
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


def _fetch_from_syndication(screen_name: str, limit: int) -> list[dict]:
    url = SYNDICATION_URL.format(screen_name=screen_name)
    try:
        html_text = _http_get(
            url, accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise RateLimitError(
                f"Syndication endpoint returned HTTP 429 for {screen_name}"
            ) from exc
        raise

    match = _NEXT_DATA_RE.search(html_text)
    if not match:
        raise ValueError("Syndication HTML missing __NEXT_DATA__ script tag")

    data = json.loads(match.group(1))
    timeline = (
        data.get("props", {})
        .get("pageProps", {})
        .get("timeline", {})
    )
    entries = timeline.get("entries")
    if not isinstance(entries, list):
        raise ValueError("Syndication __NEXT_DATA__ missing timeline.entries list")

    items: list[dict] = []
    seen_ids: set[str] = set()
    target_lower = screen_name.lower()

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        content = entry.get("content")
        if not isinstance(content, dict):
            continue
        tweet = content.get("tweet")
        if not isinstance(tweet, dict):
            continue

        # Skip retweets
        if tweet.get("retweeted_status") or tweet.get("retweeted_status_result"):
            continue

        # Keep only posts authored by screen_name
        user = tweet.get("user") or {}
        author = str(user.get("screen_name") or "").strip()
        if author.lower() != target_lower:
            continue

        # Skip replies
        if (
            tweet.get("in_reply_to_status_id_str")
            or tweet.get("in_reply_to_status_id")
            or tweet.get("in_reply_to_screen_name")
            or tweet.get("in_reply_to_user_id_str")
        ):
            continue

        post_id = str(tweet.get("id_str") or tweet.get("id") or "").strip()
        if not post_id or post_id in seen_ids:
            continue

        raw_text = tweet.get("full_text") or tweet.get("text") or ""
        text = html.unescape(str(raw_text)).strip()
        if text.startswith("RT @") or text.startswith("@"):
            continue

        raw_created = str(tweet.get("created_at") or "").strip()
        if not raw_created:
            continue
        try:
            created_at = _parse_twitter_date(raw_created)
        except ValueError:
            continue

        permalink = str(tweet.get("permalink") or "").strip()
        if permalink.startswith("/"):
            post_url = f"https://x.com{permalink}"
        elif permalink.startswith("http"):
            post_url = permalink
        else:
            post_url = f"https://x.com/{screen_name}/status/{post_id}"

        seen_ids.add(post_id)
        items.append(
            {
                "id": post_id,
                "text": text,
                "created_at": created_at,
                "url": post_url,
            }
        )

    items.sort(key=lambda x: x["created_at"], reverse=True)
    return items[:limit]


def fetch_latest(screen_name: str, limit: int = 20) -> list[dict]:
    """Fetch latest original posts by screen_name.

    Tries FxTwitter RSS first (retrying transient failures up to RSS_MAX_ATTEMPTS
    times), then falls back to Twitter Syndication if RSS fails or returns no
    matching posts. Raises RuntimeError if both methods fail.
    """
    screen_name = screen_name.strip().lstrip("@")
    if not screen_name:
        raise ValueError("screen_name must not be empty")

    rss_error: Exception | None = None
    for attempt in range(1, RSS_MAX_ATTEMPTS + 1):
        try:
            items = _fetch_from_fxtwitter_rss(screen_name, limit)
        except Exception as exc:
            rss_error = exc
            if attempt < RSS_MAX_ATTEMPTS:
                time.sleep(RSS_RETRY_DELAY_SECONDS)
            continue

        if items:
            return items

        rss_error = ValueError(
            f"FxTwitter RSS returned 0 matching posts for @{screen_name}"
        )
        break

    try:
        return _fetch_from_syndication(screen_name, limit)
    except Exception as syn_error:
        raise RuntimeError(
            f"Failed to fetch posts for @{screen_name}: "
            f"RSS error=({rss_error}); Syndication error=({syn_error})"
        ) from syn_error


def main() -> int:
    screen_name = sys.argv[1] if len(sys.argv) > 1 else "gkmas_official"
    items = fetch_latest(screen_name)
    for item in items:
        print(json.dumps(item, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
