"""LinkedIn guest pages (no login): search cards and full job postings. Gray source: see README.md.

    python run.py collect linkedin search --keywords "accountant" --location Poland --since 2026-11-16 --out work/raw/li-acc.json
    python run.py collect linkedin posting 1000000001 [1000000002 ...]

LinkedIn answers HTTP 429 after about ten fast requests, so there are pauses between calls.
A relative --out is inside the home folder (me/ or $JSK_HOME). `posting` prints the full text
of each vacancy as JSON.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
from datetime import date
from html.parser import HTMLParser
from urllib.parse import urlencode

from jobkit import config as cfg
from jobkit import textcache
from jobkit.textcache import fetch_kwargs as _with
from jobkit.http_util import get

SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?"
POSTING = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/"
PAUSE = 4.0
MAX_PAGES = 15  # pages are 10 or 25 cards
JOB_ID_RE = re.compile(r"^\d{1,20}$")
VOID_TAGS = {"br", "img", "hr", "input", "wbr", "meta", "link", "source", "area", "col", "embed"}


def _text(fragment: str) -> str:
    """HTML fragment -> one line of plain text."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def _grab(block: str, cls: str, end_tag: str) -> str | None:
    """Text of the first element with class `cls`, up to its closing tag (nested tags allowed)."""
    m = re.search(rf'class="[^"]*{cls}[^"]*"[^>]*>(.*?)</{end_tag}>', block, re.S)
    return _text(m.group(1)) if m else None


def _looks_blocked(page: str) -> bool:
    """An empty result is an empty answer; a whole HTML page without cards means something else."""
    low = page.lower()
    return bool(page.strip()) and ("<html" in low or "authwall" in low or "captcha" in low or "challenge" in low)


def parse_cards(page: str) -> list[dict]:
    out = []
    # One block per job card; splitting on the URN does not depend on <li> attributes.
    for block in re.split(r"(?=urn:li:jobPosting:\d)", page)[1:]:
        m = re.match(r"urn:li:jobPosting:(\d+)", block)
        if not m:
            continue
        dt = re.search(r'<time[^>]*datetime="([\d-]+)"', block)
        out.append({"id": m.group(1), "key": f"li:{m.group(1)}",
                    "href": f"https://www.linkedin.com/jobs/view/{m.group(1)}/",
                    "title": _grab(block, "base-search-card__title", "h3"),
                    "company": _grab(block, "base-search-card__subtitle", "h4"),
                    "location": _grab(block, "job-search-card__location", "span"),
                    "published": dt.group(1) if dt else ""})
    return out


def search(keywords: str, location: str, since: date, pause: float = PAUSE, fetch=get,
           report: dict | None = None, today: date | None = None) -> list[dict]:
    """Cards newer than `since` (undated ones are kept). The site filters by age in seconds, the
    cards are checked once more here. The page size is not fixed (10 or 25 seen), so paging stops
    only on an empty page or a page with nothing new. An error keeps what was collected."""
    report = report if report is not None else {}
    report.setdefault("errors", [])
    report.setdefault("no_date", 0)
    days = max(1, ((today or date.today()) - since).days + 1)
    seen: set[str] = set()
    out: list[dict] = []
    start = 0
    for _ in range(MAX_PAGES):
        q = {"keywords": keywords, "location": location, "f_TPR": f"r{days * 86400}", "start": start}
        try:
            page_text = fetch(SEARCH + urlencode(q))
            cards = parse_cards(page_text)
        except (OSError, ValueError) as exc:  # HTTP 429 after retries, network trouble
            report["errors"].append(f"start={start}: {str(exc)[:200]}")
            break
        if not cards and start == 0 and _looks_blocked(page_text):
            report["errors"].append("no cards on the first page: captcha, login wall or the site changed")
            break
        new = [c for c in cards if c["id"] not in seen]
        seen.update(c["id"] for c in new)
        for c in new:
            if not c["published"]:
                report["no_date"] += 1
            if not c["published"] or c["published"] >= since.isoformat():
                out.append(c)
        if not cards or not new:
            break
        start += len(cards)
        time.sleep(pause)
    return out


class _Desc(HTMLParser):
    """Collect the visible text of the description block, keeping line breaks.

    Void tags (br, img, ...) never change the nesting depth, whether written as <br> or <br/>.
    """

    def __init__(self):
        super().__init__()
        self.depth, self.parts = 0, []

    def handle_starttag(self, tag, attrs):
        if self.depth:
            if tag in ("br", "p", "li", "ul"):
                self.parts.append("\n")
            if tag not in VOID_TAGS:
                self.depth += 1
        elif "show-more-less-html__markup" in (dict(attrs).get("class") or ""):
            self.depth = 1

    def handle_startendtag(self, tag, attrs):
        if self.depth and tag == "br":
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.depth and tag not in VOID_TAGS:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.parts.append(data)


def parse_posting(page: str) -> dict:
    p = _Desc()
    p.feed(page)
    text = re.sub(r"\n\s*\n+", "\n", "".join(p.parts)).strip()
    crit = {}
    # Each criterion is its own <li>, so a missing part cannot glue two criteria together.
    for item in re.findall(r'class="description__job-criteria-item"[^>]*>(.*?)</li>', page, re.S):
        k = re.search(r"job-criteria-subheader[^>]*>(.*?)</h3>", item, re.S)
        v = re.search(r"job-criteria-text[^>]*>(.*?)</span>", item, re.S)
        if k and v:
            crit[_text(k.group(1))] = _text(v.group(1))
    return {"text": text, "criteria": crit, "closed": "No longer accepting applications" in page}


def posting(job_id: str, fetch=get) -> dict:
    if not JOB_ID_RE.match(job_id):
        raise ValueError("job id must be digits")
    url = f"https://www.linkedin.com/jobs/view/{job_id}/"
    info = parse_posting(fetch(POSTING + job_id))
    if not info["text"]:
        return {"key": f"li:{job_id}", "url": url, **info,
                "error": "no description on the page (removed, captcha or a changed layout)"}
    return {"key": f"li:{job_id}", "url": url, **info}


def fetch_text(key: str, url: str, fetch=None) -> dict:
    """Full text for `batch-draft`."""
    return textcache.guarded(key, lambda: posting(key.split(":", 1)[-1], **_with(fetch)))


def main(argv: list[str] | None = None) -> int:
    # Gray source: the person's recorded consent is required even when this file is started directly.
    from jobkit import sources
    try:
        sources.require_consent("linkedin")
    except sources.NoConsent as exc:
        print(json.dumps({"error": "NoConsent", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    ap = argparse.ArgumentParser(prog="python run.py collect linkedin", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search", help="guest search cards newer than --since")
    s.add_argument("--keywords", required=True)
    s.add_argument("--location", required=True, help="country or city as on the site, e.g. Poland")
    s.add_argument("--since", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    s.add_argument("--out", required=True)
    p = sub.add_parser("posting", help="full text of one or more vacancies")
    p.add_argument("ids", nargs="+")
    p.add_argument("--fresh", action="store_true", help="read the site even if the text is cached")
    a = ap.parse_args(argv)
    if a.cmd == "search":
        report: dict = {}
        cards = search(a.keywords, a.location, a.since, report=report)
        out = cfg.output_path(a.out)  # inside the personal folder only
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(cards, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({"keywords": a.keywords, "cards": len(cards), "out": str(out), **report}, ensure_ascii=False))
        return 1 if report["errors"] else 0  # partial results are saved, but the wave must know
    results, fetched = [], 0
    for jid in a.ids:
        if not JOB_ID_RE.match(jid):
            results.append({"key": f"li:{jid}", "error": "job id must be digits"})
            continue
        key = f"li:{jid}"
        hit = None if a.fresh else textcache.load(key)
        if hit is not None:  # read in the last days: no new request
            results.append(hit)
            continue
        if fetched:
            time.sleep(PAUSE)
        fetched += 1
        result = fetch_text(key, "")
        textcache.save(key, result)
        results.append(result)
    print(json.dumps(results, ensure_ascii=False, indent=1))
    return 1 if any("error" in r for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
