"""Habr Career (career.habr.com): search through the public JSON and read vacancy pages. No login.

    python run.py collect habr search --query "бухгалтер" --since 2026-11-16 [--city ID] --out work/raw/habr-acc.json
    python run.py collect habr vacancy 1000170772

`search` writes raw cards (not candidates yet: the agent adds role, geography, format
and a coarse score, see docs/playbook/wave.md). Results are sorted by date; paging stops
after several cards older than --since. A relative --out is inside the home folder
(me/ or $JSK_HOME). `vacancy` prints the full text of one vacancy.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import date
from urllib.parse import urlencode

from jobkit import config as cfg
from jobkit import textcache
from jobkit.textcache import fetch_kwargs as _with
from jobkit.http_util import get
from jobkit.webpage import job_posting, title_matches

SITE = "https://career.habr.com"
API = SITE + "/api/frontend/vacancies?"
MAX_PAGES = 20
OLD_IN_A_ROW = 5  # pinned or promoted cards can break the date order, so one old card is not enough
VACANCY_ID_RE = re.compile(r"^\d{1,12}$")


def card(v: dict) -> dict:
    """One search result in a flat, stable shape."""
    sal = v.get("salary") or {}
    vid = str(v.get("id") or "")
    return {
        "id": vid,
        "key": f"habr:{vid}",
        "href": SITE + (v.get("href") or f"/vacancies/{vid}"),
        "title": v.get("title"),
        "company": (v.get("company") or {}).get("title"),
        "published": ((v.get("publishedDate") or {}).get("date") or "")[:10],
        "locations": [loc.get("title") for loc in v.get("locations") or []],
        "remote": v.get("remoteWork"),
        "qualification": (v.get("salaryQualification") or {}).get("title"),
        "salary": {k: sal.get(k) for k in ("from", "to", "currency")} if sal else None,
        "skills": [s.get("title") for s in v.get("skills") or []],
        "archived": v.get("archived"),
    }


def site_query(query: str) -> str:
    """Habr returns the whole feed for a query of several words (checked 2026-12-16), while one word
    works. So the site gets the longest word; --title-only then checks the full query."""
    words = query.split()
    return max(words, key=len) if len(words) > 1 else query


def search(query: str, since: date, city: int | None = None, pause: float = 1.0,
           fetch=get, report: dict | None = None, max_pages: int = MAX_PAGES) -> list[dict]:
    """Cards newer than `since`. Errors and undated cards go to `report`; collected cards are kept."""
    report = report if report is not None else {}
    report.setdefault("errors", [])
    report.setdefault("no_date", 0)
    out, old_run = [], 0
    for page in range(1, min(max_pages, MAX_PAGES) + 1):
        params = {"q": site_query(query), "type": "all", "sort": "date", "page": page}
        if city:
            params["city_id"] = city
        try:
            data = json.loads(fetch(API + urlencode(params)))
        except (OSError, ValueError) as exc:  # network trouble or HTML (captcha) instead of JSON
            report["errors"].append(f"page {page}: {str(exc)[:200]}")
            break
        items = data.get("list") or []
        for v in items:
            c = card(v)
            if not c["id"]:
                continue
            if not c["published"]:
                report["no_date"] += 1  # kept: its age is unknown
            elif c["published"] < since.isoformat():
                old_run += 1
                continue
            old_run = 0
            if not c["archived"]:
                out.append(c)
        if old_run >= OLD_IN_A_ROW or not items or page >= (data.get("meta") or {}).get("totalPages", page):
            break
        time.sleep(pause)
    return out


# Page parsing is shared with other sources (jobkit/webpage.py).
parse_vacancy = job_posting


def vacancy(vacancy_id: str, fetch=get) -> dict:
    if not VACANCY_ID_RE.match(vacancy_id):
        raise ValueError("vacancy id must be digits")
    url = f"{SITE}/vacancies/{vacancy_id}"
    info = parse_vacancy(fetch(url))
    if info is None:
        return {"key": f"habr:{vacancy_id}", "url": url, "error": "no JobPosting on the page (closed or changed?)"}
    return {"key": f"habr:{vacancy_id}", "url": url, **info}


def fetch_text(key: str, url: str, fetch=None) -> dict:
    """Full text for `batch-draft`."""
    return textcache.guarded(key, lambda: vacancy(key.split(":", 1)[-1], **_with(fetch)))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python run.py collect habr", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search", help="search cards newer than --since")
    s.add_argument("--query", required=True)
    s.add_argument("--since", required=True, type=date.fromisoformat)
    s.add_argument("--city", type=int, help="Habr city id (from the city filter on the site)")
    s.add_argument("--pages", type=int, default=5, help=f"pages of 25 (at most {MAX_PAGES})")
    s.add_argument("--title-only", action="store_true",
                   help="keep only cards whose title has all words of --query (the site searches the whole text)")
    s.add_argument("--out", required=True)
    v = sub.add_parser("vacancy", help="full text of one vacancy")
    v.add_argument("id")
    v.add_argument("--fresh", action="store_true", help="read the site even if the text is cached")
    a = ap.parse_args(argv)
    if a.cmd == "search" and a.pages < 1:
        ap.error("--pages must be at least 1")
    if a.cmd == "search":
        report: dict = {}
        cards = search(a.query, a.since, a.city, report=report, max_pages=a.pages)
        report["found"] = len(cards)
        # The site got only one word: with several words the title filter is always on.
        if a.title_only or len(a.query.split()) > 1:
            report["title_filter"] = True
            cards = [c for c in cards if title_matches(c["title"], a.query)]
        out = cfg.output_path(a.out)  # inside the personal folder only
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(cards, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({"query": a.query, "cards": len(cards), "out": str(out), **report}, ensure_ascii=False))
        return 1 if report["errors"] else 0  # partial results are saved, but the wave must know
    if not VACANCY_ID_RE.match(a.id):
        print(json.dumps({"key": f"habr:{a.id}", "error": "ValueError: vacancy id must be digits"}, ensure_ascii=False))
        return 1
    key = f"habr:{a.id}"
    result = textcache.cached_or_fetch(key, lambda: fetch_text(key, ""), fresh=a.fresh)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 1 if "error" in result else 0


def check(fetch=get) -> dict:
    """Light health check for `run.py sources check`: one search page parses."""
    from datetime import timedelta
    report: dict = {}
    cards = search("аналитик", date.today() - timedelta(days=30), pause=0, fetch=fetch, report=report,
                   max_pages=1)
    return {"ok": bool(cards) and not report["errors"], "cards": len(cards), "errors": report["errors"]}


if __name__ == "__main__":
    sys.exit(main())
