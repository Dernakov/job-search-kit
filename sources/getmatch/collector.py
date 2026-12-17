"""getmatch (getmatch.ru): the open JSON list of active IT vacancies and the full offer. No login.

    python run.py collect getmatch search --since 2026-11-16 [--query аналитик --query analyst] --out work/raw/getmatch.json
    python run.py collect getmatch offer 1000001

`search` reads the whole list of active vacancies (newest first, 100 per page) and keeps the
ones newer than --since; --query (may repeat) keeps titles that contain any of the words,
case-insensitive. The site has no server-side text search in this list. A relative --out is
inside the home folder (me/ or $JSK_HOME). `offer` prints the full text of one vacancy.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import date, timedelta
from urllib.parse import urlencode

from jobkit import config as cfg
from jobkit import textcache
from jobkit.textcache import fetch_kwargs as _with
from jobkit.http_util import get
from jobkit.webpage import html_to_text

SITE = "https://getmatch.ru"
API = SITE + "/api/offers"
LIMIT = 100
MAX_PAGES = 20
OLD_IN_A_ROW = 5  # promoted offers could break the date order, so one old offer is not enough
OFFER_ID_RE = re.compile(r"^\d{1,12}$")


def _salary(o: dict) -> dict | None:
    if o.get("salary_hidden") or not (o.get("salary_display_from") or o.get("salary_display_to")):
        return None
    return {"from": o.get("salary_display_from"), "to": o.get("salary_display_to"),
            "currency": o.get("salary_currency"), "taxes": o.get("salary_taxes")}


def card(o: dict) -> dict:
    """One offer of the list in a flat, stable shape."""
    oid = str(o.get("id") or "")
    company = o.get("company") or {}
    return {
        "id": oid,
        "key": f"getmatch:{oid}",
        "href": SITE + (o.get("url") or f"/vacancies/{oid}"),
        "title": o.get("position"),
        "company": company.get("name") if isinstance(company, dict) else None,
        "published": str(o.get("published_at") or "")[:10],
        "locations": [f"{i.get('label')} ({i.get('format')})" if i.get("format") else i.get("label")
                      for i in o.get("location_items") or [] if not i.get("exclude")],
        "location_ids": [r.get("location_id") for r in o.get("location_requirements") or []
                         if not r.get("exclude")],
        "salary": _salary(o),
        "skills": [s.get("name") for s in o.get("skills_objects") or []],
        "english_level": o.get("english_level"),
        "imported_from": o.get("source"),  # "hh_import": a repost from hh.ru, may duplicate an hh vacancy
        "summary": html_to_text(str(o.get("offer_description") or "")),
        "active": o.get("is_active"),
    }


def _matches(title: str | None, words: list[str]) -> bool:
    t = (title or "").casefold()
    return not words or any(w.casefold() in t for w in words)


def search(since: date, queries: list[str] | None = None, pause: float = 1.0,
           fetch=get, report: dict | None = None,
           max_pages: int = MAX_PAGES) -> list[dict]:
    """Offers newer than `since` whose title has any of `queries`. Errors and undated offers go
    to `report`; offers collected before an error are kept."""
    report = report if report is not None else {}
    report.setdefault("errors", [])
    report.setdefault("no_date", 0)
    report.setdefault("total", None)
    words = [q.strip() for q in queries or [] if q.strip()]
    out, old_run = [], 0
    for page in range(max(1, min(max_pages, MAX_PAGES))):
        offset = page * LIMIT
        try:
            data = json.loads(fetch(API + "?" + urlencode({"offset": offset, "limit": LIMIT})))
            if not isinstance(data, dict) or "offers" not in data:
                raise ValueError("unexpected answer: no 'offers' (the site changed?)")
            items = data.get("offers") or []
            total = int((data.get("meta") or {}).get("total") or 0)
        except (OSError, ValueError, AttributeError, TypeError) as exc:  # network, captcha HTML, changed format
            report["errors"].append(f"offset {offset}: {str(exc)[:200]}")
            break
        report["total"] = total
        for o in items:
            if not isinstance(o, dict):
                continue
            c = card(o)
            if not c["id"] or c["active"] is False:
                continue
            if not c["published"]:
                report["no_date"] += 1  # kept: its age is unknown
            elif c["published"] < since.isoformat():
                old_run += 1
                continue
            old_run = 0
            if _matches(c["title"], words):
                out.append(c)
        if old_run >= OLD_IN_A_ROW or not items or offset + LIMIT >= total:
            break
        time.sleep(pause)
    return out


def offer(offer_id: str, fetch=get) -> dict:
    if not OFFER_ID_RE.match(offer_id):
        raise ValueError("offer id must be digits")
    data = json.loads(fetch(f"{API}/{offer_id}"))
    if not isinstance(data, dict) or not data.get("id"):
        return {"key": f"getmatch:{offer_id}", "error": "no offer in the answer (closed or changed?)"}
    c = card(data)
    parts = [data.get("short_description"), data.get("offer_description"), data.get("description"),
             data.get("stack_description")]
    text = "\n".join(html_to_text(str(p)) for p in parts if p)
    return {**{k: c[k] for k in ("key", "href", "title", "company", "published", "locations", "salary",
                                 "skills", "english_level", "imported_from", "active")},
            "specialization": data.get("specialization"),
            "seniority": data.get("seniority"),
            "years_of_experience": data.get("required_years_of_experience"),
            "text": text}


def fetch_text(key: str, url: str, fetch=None) -> dict:
    """Full text for `batch-draft`."""
    result = textcache.guarded(key, lambda: offer(key.split(":", 1)[-1], **_with(fetch)))
    if result.get("active") is False:
        result["closed"] = True
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python run.py collect getmatch", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search", help="active offers newer than --since")
    s.add_argument("--since", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    s.add_argument("--query", action="append", default=[], help="word in the title; may repeat")
    s.add_argument("--out", required=True)
    v = sub.add_parser("offer", help="full text of one offer")
    v.add_argument("id")
    v.add_argument("--fresh", action="store_true", help="read the site even if the text is cached")
    a = ap.parse_args(argv)
    if a.cmd == "search":
        report: dict = {}
        cards = search(a.since, a.query, report=report)
        out = cfg.output_path(a.out)  # inside the personal folder only
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(cards, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({"query": a.query, "cards": len(cards), "out": str(out), **report}, ensure_ascii=False))
        return 1 if report["errors"] else 0  # partial results are saved, but the wave must know
    if not OFFER_ID_RE.match(a.id):
        print(json.dumps({"key": f"getmatch:{a.id}", "error": "ValueError: offer id must be digits"}, ensure_ascii=False))
        return 1
    key = f"getmatch:{a.id}"
    result = textcache.cached_or_fetch(key, lambda: fetch_text(key, ""), fresh=a.fresh)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 1 if "error" in result else 0


def check(fetch=get) -> dict:
    """Light health check for `run.py sources check`: the first page of offers parses."""
    report: dict = {}
    offers = search(date.today() - timedelta(days=3), pause=0, fetch=fetch, report=report, max_pages=1)
    return {"ok": not report["errors"], "offers": len(offers), "errors": report["errors"]}


if __name__ == "__main__":
    sys.exit(main())
