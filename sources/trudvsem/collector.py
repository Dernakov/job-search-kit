"""Работа в России (trudvsem.ru): the official open data API opendata.trudvsem.ru. No login, no key.

    python run.py collect trudvsem search --query "бухгалтер" --since 2026-11-16 [--region 7700000000000] --out work/raw/tv-acc.json
    python run.py collect trudvsem vacancy 1000000000001/00000000-0000-0000-0000-000000000001

`search` pages through the vacancies changed since --since (the API filters by the change date;
`published` is the first publication and may be much older). --region is the 13-digit region
code: two digits of the region number and eleven zeros (Москва 7700000000000). A relative --out
is inside the home folder (me/ or $JSK_HOME). `vacancy` prints the full text and contacts of
one vacancy (company code and vacancy id, as in the card's `ref`, or the trudvsem.ru link).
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
from jobkit.webpage import title_matches

API = "https://opendata.trudvsem.ru/api/v1/vacancies"
LIMIT = 100  # the API maximum; `offset` is a page number, not a record number
MAX_PAGES = 20
REGION_RE = re.compile(r"^\d{13}$")
REF_RE = re.compile(r"(\d{1,20})/([0-9a-fA-F-]{36})/?$")


def _first_address(v: dict) -> str | None:
    addr = (v.get("addresses") or {}).get("address") or []
    return (addr[0] or {}).get("location") if addr and isinstance(addr[0], dict) else None


def card(v: dict) -> dict:
    """One vacancy of the API in a flat, stable shape (contacts only in `vacancy`)."""
    vid = str(v.get("id") or "")
    company = v.get("company") or {}
    req = v.get("requirement") or {}
    smin, smax = v.get("salary_min"), v.get("salary_max")
    if smin and smin == smax and str(v.get("salary") or "").strip().startswith("от"):
        smax = None  # "от 50000": the API repeats the lower bound as the upper one
    return {
        "id": vid,
        "key": f"trudvsem:{vid}",
        "ref": f"{company['companycode']}/{vid}" if company.get("companycode") else None,
        "href": v.get("vac_url"),
        "title": v.get("job-name"),
        "company": company.get("name"),
        "published": str(v.get("creation-date") or "")[:10],
        "modified": str(v.get("date_modify") or "")[:10],
        "region": (v.get("region") or {}).get("name"),
        "location": _first_address(v),
        "salary": {"from": smin or None, "to": smax or None, "currency": "RUB"} if (smin or smax) else None,
        "salary_text": v.get("salary"),
        "schedule": v.get("schedule"),
        "employment": v.get("employment"),
        "specialisation": (v.get("category") or {}).get("specialisation"),
        "experience_years": req.get("experience"),
        "education": req.get("education"),
        "imported_from": v.get("source"),  # "Вакансия интернет ресурса": a copy from another job site
    }


def _vacancies(data: dict) -> list[dict]:
    results = data.get("results") or {}  # no matches: "results": {}
    return [w.get("vacancy") for w in results.get("vacancies") or [] if isinstance(w, dict) and w.get("vacancy")]


def search(query: str, since: date, region: str | None = None, pause: float = 1.0,
           fetch=get, report: dict | None = None,
           max_pages: int = MAX_PAGES) -> list[dict]:
    """Vacancies changed since `since`. Errors go to `report`; cards collected before an error are kept."""
    report = report if report is not None else {}
    report.setdefault("errors", [])
    report.setdefault("total", None)
    if region and not REGION_RE.match(region):
        raise ValueError("region code must be 13 digits, e.g. 7700000000000")
    base = API + (f"/region/{region}" if region else "") + "?"
    out, seen = [], set()
    for page in range(max(1, min(max_pages, MAX_PAGES))):
        params = {"text": query, "offset": page, "limit": LIMIT, "modifiedFrom": f"{since.isoformat()}T00:00:00Z"}
        try:
            data = json.loads(fetch(base + urlencode(params)))
            if not isinstance(data, dict) or "results" not in data or "meta" not in data:
                raise ValueError("unexpected answer: no 'results'/'meta' (the API changed?)")
            items = _vacancies(data)
            total = int((data.get("meta") or {}).get("total") or 0)
        except (OSError, ValueError, AttributeError, TypeError) as exc:  # network, HTML error page, changed format
            report["errors"].append(f"page {page}: {str(exc)[:200]}")
            break
        report["total"] = total
        for v in items:
            c = card(v)
            if not c["id"] or c["id"] in seen:
                continue
            seen.add(c["id"])
            if c["modified"] and c["modified"] < since.isoformat():
                continue  # the API already filters; this is a guard if it ever stops doing so
            out.append(c)
        if not items or (page + 1) * LIMIT >= total:
            break
        time.sleep(pause)
    return out


def vacancy(ref: str, fetch=get) -> dict:
    m = REF_RE.search(ref.strip())
    if not m:
        raise ValueError("expected <company code>/<vacancy id> or a trudvsem.ru vacancy link")
    company_code, vid = m.groups()
    items = _vacancies(json.loads(fetch(f"{API}/vacancy/{company_code}/{vid}")))
    if not items:
        return {"key": f"trudvsem:{vid}", "error": "no vacancy in the answer (closed or changed?)"}
    v = items[0]
    parts = [("Обязанности", v.get("duty")), ("Требования", v.get("requirements")),
             ("Условия", v.get("conditions")), ("Льготы", v.get("benefit"))]
    text = "\n".join(f"{name}: {' '.join(str(val).split())}" for name, val in parts if val)
    contacts = [f"{c.get('contact_type')}: {c.get('contact_value')}" for c in v.get("contact_list") or []
                if isinstance(c, dict) and c.get("contact_value")]
    return {**card(v), "text": text, "contact_person": v.get("contact_person") or None, "contacts": contacts}


def fetch_text(key: str, url: str, fetch=None) -> dict:
    """Full text for `batch-draft`: the API needs the company code, which is in the vacancy link."""
    if not REF_RE.search((url or "").strip()):
        return {"key": key, "error": "в ссылке нет кода компании: прочитайте вакансию командой vacancy"}
    return textcache.guarded(key, lambda: vacancy(url, **_with(fetch)))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python run.py collect trudvsem", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search", help="vacancies changed since --since")
    s.add_argument("--query", required=True)
    s.add_argument("--since", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    s.add_argument("--region", help="13-digit region code, e.g. 7700000000000 (Москва)")
    s.add_argument("--title-only", action="store_true",
                   help="keep only cards whose title has all words of --query (the API searches the whole text)")
    s.add_argument("--out", required=True)
    v = sub.add_parser("vacancy", help="full text and contacts of one vacancy")
    v.add_argument("ref", help="<company code>/<vacancy id> (field `ref` of the card) or the vacancy link")
    v.add_argument("--fresh", action="store_true", help="read the site even if the text is cached")
    a = ap.parse_args(argv)
    if a.cmd == "search":
        if a.region and not REGION_RE.match(a.region):
            ap.error("--region must be 13 digits, e.g. 7700000000000")
        report: dict = {}
        cards = search(a.query, a.since, a.region, report=report)
        report["found"] = len(cards)
        if a.title_only:
            cards = [c for c in cards if title_matches(c.get("title"), a.query)]
        out = cfg.output_path(a.out)  # inside the personal folder only
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(cards, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({"query": a.query, "cards": len(cards), "out": str(out), **report}, ensure_ascii=False))
        return 1 if report["errors"] else 0  # partial results are saved, but the wave must know
    m = REF_RE.search(a.ref.strip())
    if not m:
        print(json.dumps({"ref": a.ref, "error": "ValueError: expected <company code>/<vacancy id> or a trudvsem.ru vacancy link"}, ensure_ascii=False))
        return 1
    key = f"trudvsem:{m.group(2)}"
    result = textcache.cached_or_fetch(key, lambda: textcache.guarded(key, lambda: vacancy(a.ref)),
                                       fresh=a.fresh)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 1 if "error" in result else 0


def check(fetch=get) -> dict:
    """Light health check for `run.py sources check`: one search page parses."""
    report: dict = {}
    cards = search("бухгалтер", date.today() - timedelta(days=2), pause=0, fetch=fetch, report=report, max_pages=1)
    return {"ok": not report["errors"], "cards": len(cards), "errors": report["errors"]}


if __name__ == "__main__":
    sys.exit(main())
