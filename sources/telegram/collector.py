"""Public Telegram channels through the web preview t.me/s/<channel>. No login.

    python run.py collect telegram posts --channel example_jobs_channel --since 2026-11-16 --out work/raw/tg-example.json

Posts come newest first; paging goes back with ?before=<id> and stops at the first post older
than --since. Each post: key, id, url, published (UTC date), text, links, closed (most of the
text is struck through: channels cross out vacancies that are already filled). A relative --out
is inside the home folder (me/ or $JSK_HOME). Channels are chosen by the user, none are built in.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
from datetime import date, datetime, timezone

from jobkit import config as cfg
from jobkit.http_util import get

BASE = "https://t.me/s/"
MAX_PAGES = 15
CHANNEL_RE = re.compile(r"[A-Za-z0-9_]{4,64}")
POST_RE = re.compile(
    r'<div class="tgme_widget_message [^"]*" data-post="([^"/]+)/(\d+)"(.*?)(?=<div class="tgme_widget_message_wrap|\Z)',
    re.S)
# The post body only: a reply quote uses "tgme_widget_message_text js-message_reply_text" and must not match.
TEXT_RE = re.compile(r'<div class="tgme_widget_message_text js-message_text[^"]*"[^>]*>(.*?)</div>', re.S)
TIME_RE = re.compile(r'<time[^>]*datetime="([^"]+)"')
HREF_RE = re.compile(r'<a[^>]+href="([^"]+)"')
STRUCK_RE = re.compile(r"<s>(.*?)</s>", re.S)


class ChannelUnreadable(RuntimeError):
    """No web preview: wrong name, private channel, a captcha or a changed page layout."""


def to_text(fragment: str) -> str:
    """HTML of a message body to plain text with line breaks kept."""
    s = re.sub(r"<br\s*/?>", "\n", fragment)
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s).strip()


def utc_date(stamp: str) -> str:
    try:
        return datetime.fromisoformat(stamp).astimezone(timezone.utc).date().isoformat()
    except ValueError:
        return ""


def parse(page: str, channel: str) -> list[dict]:
    """Posts of `channel` on one preview page; forwarded or embedded posts of other channels are skipped."""
    posts = []
    for ch, pid, body in POST_RE.findall(page):
        if ch.lower() != channel.lower():
            continue
        m = TEXT_RE.search(body)
        raw = m.group(1) if m else ""
        text = to_text(raw)
        struck = sum(len(to_text(s)) for s in STRUCK_RE.findall(raw))
        t = TIME_RE.search(body)
        links = list(dict.fromkeys(html.unescape(h) for h in HREF_RE.findall(raw)
                                   if h.startswith(("http://", "https://", "tg:"))))
        posts.append({"key": f"tg:{channel}/{pid}", "id": int(pid), "url": f"https://t.me/{channel}/{pid}",
                      "published": utc_date(t.group(1)) if t else "", "text": text, "links": links,
                      "closed": bool(text) and struck >= 0.5 * len(text)})
    return posts


def posts(channel: str, since: date, max_pages: int = MAX_PAGES, pause: float = 1.5,
          fetch=get, report: dict | None = None) -> list[dict]:
    """Posts not older than `since`, newest first. Errors and a cut history go to `report`;
    posts collected before an error are kept."""
    report = report if report is not None else {}
    report.setdefault("errors", [])
    report.setdefault("truncated", True)
    if not CHANNEL_RE.fullmatch(channel):
        raise ValueError(f"bad channel name {channel!r}: latin letters, digits and _, without @ and t.me/")
    since_s = since.isoformat()
    seen: dict[int, dict] = {}
    before = None
    for page_no in range(max_pages):
        if before is not None:
            time.sleep(pause)
        try:
            page = fetch(BASE + channel + (f"?before={before}" if before else ""))
        except (OSError, ValueError) as exc:  # network errors after retries (urllib errors are OSError)
            report["errors"].append(f"page {page_no + 1}: {type(exc).__name__}: {str(exc)[:200]}")
            report["truncated"] = False  # not a page limit: the error says what is missing
            break
        found = parse(page, channel)
        if not found:
            if page_no == 0 and "tgme_channel_history" not in page:
                report["errors"].append(f"t.me/s/{channel}: no web preview (wrong name, private channel or captcha)")
            report["truncated"] = False  # history ended
            break
        for p in found:
            seen.setdefault(p["id"], p)
        oldest = min(found, key=lambda p: p["id"])
        if (oldest["published"] and oldest["published"] < since_s) or oldest["id"] <= 1 or (
                before is not None and oldest["id"] >= before):
            report["truncated"] = False
            break
        before = oldest["id"]
    # Posts without a date are kept: dropping them silently could lose a vacancy.
    out = [p for p in seen.values() if not p["published"] or p["published"] >= since_s]
    return sorted(out, key=lambda p: -p["id"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python run.py collect telegram", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("posts", help="posts of one public channel newer than --since")
    s.add_argument("--channel", required=True, help="channel username, without @ and t.me/")
    s.add_argument("--since", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    s.add_argument("--max-pages", type=int, default=MAX_PAGES, help="about 20 posts per page")
    s.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.max_pages < 1:
        ap.error("--max-pages must be at least 1")
    channel = a.channel.strip().lstrip("@").removeprefix("https://t.me/").removeprefix("s/").strip("/")
    if not CHANNEL_RE.fullmatch(channel):
        ap.error(f"bad channel name {a.channel!r}")
    report: dict = {}
    found = posts(channel, a.since, a.max_pages, report=report)
    out = cfg.output_path(a.out)  # inside the personal folder only
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(found, ensure_ascii=False, indent=1), encoding="utf-8")
    if report.get("truncated"):
        print(f"warning: --max-pages {a.max_pages} reached before {a.since}; older posts are missing", file=sys.stderr)
    print(json.dumps({"channel": channel, "posts": len(found), "closed": sum(p["closed"] for p in found),
                      "empty_text": sum(not p["text"] for p in found), "out": str(out), **report},
                     ensure_ascii=False))
    return 1 if report["errors"] else 0  # partial results are saved, but the wave must know


if __name__ == "__main__":
    sys.exit(main())
