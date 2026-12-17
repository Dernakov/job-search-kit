"""hh.ru and the same engine in other countries (rabota.by, hh.kz): public pages, no login.

    python run.py collect hh search --query "бухгалтер" --area 113 [--host hh.ru] [--period 30] \
        [--pages 5] [--any-field] --out work/raw/hh-acc.json
    python run.py collect hh vacancy 140000000 [--host hh.ru]

GRAY SOURCE: hh.ru terms forbid automated collection (see docs/research.md). Use only with the
user's explicit consent, gently: pauses between pages, few pages, read only.

`search` reads the structured data hh puts into its own search page (the embedded initial state),
not the visual layout. Region ids (`--area`): https://api.hh.ru/areas (open), e.g. 113 Russia,
16 Belarus, 40 Kazakhstan. A relative --out is inside the home folder (me/ or $JSK_HOME).
`vacancy` prints the full text from the schema.org JobPosting block of the vacancy page.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
from urllib.parse import urlencode

from jobkit import config as cfg
from jobkit import textcache
from jobkit.textcache import fetch_kwargs as _with
from jobkit.http_util import get
from jobkit.webpage import embedded_json, job_posting, title_matches

HOSTS = ("hh.ru", "rabota.by", "hh.kz")
PERIODS = (1, 3, 7, 30)  # the only search windows hh accepts
PER_PAGE = 20
MAX_PAGES = 10
STATE_ID = "HH-Lux-InitialState"
VACANCY_ID_RE = re.compile(r"^\d{1,12}$")
# hh's own codes: RUR for the Russian rouble, BYR (old code) for the Belarusian rouble.
CURRENCIES = {"RUR": "RUB", "BYR": "BYN"}
AREAS_URL = "https://api.hh.ru/areas"  # open region list, no login


class Blocked(Exception):
    """hh answered with a captcha or a page without search data."""


def _pause(low: float = 3.0, high: float = 6.0) -> None:
    time.sleep(random.uniform(low, high))


def salary(comp: dict | None) -> dict | None:
    """hh compensation -> the kit's salary shape (min, max, currency, gross) or None."""
    if not isinstance(comp, dict) or "noCompensation" in comp:
        return None
    lo, hi = comp.get("from"), comp.get("to")
    if lo is None and hi is None:
        return None
    code = str(comp.get("currencyCode") or "")
    return {"min": lo, "max": hi, "currency": CURRENCIES.get(code, code), "gross": bool(comp.get("gross"))}


def card(v: dict, host: str) -> dict:
    vid = str(v.get("vacancyId") or "")
    published = v.get("publicationTime") or {}
    formats = [f for group in v.get("workFormats") or [] for f in (group.get("workFormatsElement") or [])]
    return {
        "id": vid,
        "key": f"hh:{vid}",
        "href": f"https://{host}/vacancy/{vid}",
        "title": v.get("name"),
        "company": (v.get("company") or {}).get("visibleName") or (v.get("company") or {}).get("name"),
        "published": str(published.get("$") or "")[:10] if isinstance(published, dict) else "",
        "area": (v.get("area") or {}).get("name"),
        "salary": salary(v.get("compensation")),
        "experience": v.get("workExperience"),
        "work_formats": formats,  # e.g. REMOTE, HYBRID, ON_SITE
    }


def parse_search(page: str, host: str) -> tuple[list[dict], bool]:
    """(cards, has_next_page) from one search page. Ads are skipped."""
    state = embedded_json(page, STATE_ID)
    if not state or "vacancySearchResult" not in state:
        raise Blocked("no search data on the page (captcha or the site changed)")
    result = state["vacancySearchResult"]
    cards = [card(v, host) for v in result.get("vacancies") or [] if not v.get("@isAdv") and v.get("vacancyId")]
    nxt = (result.get("paging") or {}).get("next") or {}
    return cards, bool(nxt) and nxt.get("disabled") is not True


def search(query: str, area: int | None, host: str = "hh.ru", period: int = 30, pages: int = 5,
           any_field: bool = False, fetch=get, pause=_pause, report: dict | None = None,
           remote: bool = False) -> list[dict]:
    if host not in HOSTS:
        raise ValueError(f"host must be one of {HOSTS}")
    if period not in PERIODS:
        raise ValueError(f"period must be one of {PERIODS}")
    report = report if report is not None else {}
    report.setdefault("errors", [])
    out, seen = [], set()
    for page in range(min(pages, MAX_PAGES)):
        params = {"text": query, "search_period": period, "items_on_page": PER_PAGE, "page": page,
                  "order_by": "publication_time"}
        if not any_field:
            params["search_field"] = "name"
        if area:
            params["area"] = area
        if remote:
            params["work_format"] = "REMOTE"
        try:
            cards, has_next = parse_search(fetch(f"https://{host}/search/vacancy?" + urlencode(params)), host)
        except (OSError, ValueError, Blocked) as exc:
            report["errors"].append(f"page {page}: {str(exc)[:200]}")
            break
        for c in cards:
            if c["id"] not in seen:
                seen.add(c["id"])
                out.append(c)
        if not has_next:
            break
        pause()
    return out


def vacancy(vacancy_id: str, host: str = "hh.ru", fetch=get) -> dict:
    if not VACANCY_ID_RE.match(vacancy_id):
        raise ValueError("vacancy id must be digits")
    if host not in HOSTS:
        raise ValueError(f"host must be one of {HOSTS}")
    url = f"https://{host}/vacancy/{vacancy_id}"
    info = job_posting(fetch(url))
    if info is None:
        return {"key": f"hh:{vacancy_id}", "url": url, "error": "no vacancy data (closed, captcha or site changed)"}
    return {"key": f"hh:{vacancy_id}", "url": url, **info}


def fetch_text(key: str, url: str, fetch=None) -> dict:
    """Full text for `batch-draft`: the vacancy id comes from the key, the host from the url."""
    vid = key.split(":", 1)[-1]
    host = next((h for h in HOSTS if f"//{h}/" in (url or "") or f".{h}/" in (url or "")), "hh.ru")
    return textcache.guarded(key, lambda: vacancy(vid, host, **_with(fetch)))


def strict_match(title: str | None, query: str) -> bool:
    """--strict: the title has every word of the query. hh's query language is understood:
    quotes and ! are dropped, words after NOT are not required, and with OR one branch is enough."""
    branches = re.split(r"\s+OR\s+", query.replace('"', " ").replace("!", " "))
    for branch in branches:
        wanted = re.split(r"\s+NOT\s+", f" {branch} ")[0].replace(" AND ", " ").strip()
        if wanted and title_matches(title, wanted):
            return True
    return False


def find_areas(name: str, fetch=get) -> list[dict]:
    """Regions whose name contains `name` (case-insensitive): id, name and the path of parents."""
    needle = name.strip().lower()
    out = []

    def walk(items, path):
        for a in items or []:
            here = path + [a.get("name") or ""]
            if needle and needle in (a.get("name") or "").lower():
                out.append({"id": int(a["id"]), "name": a.get("name"), "path": " / ".join(here)})
            walk(a.get("areas"), here)

    data = json.loads(fetch(AREAS_URL))
    walk(data if isinstance(data, list) else [], [])
    return out[:30]


def main(argv: list[str] | None = None) -> int:
    # Gray source: the person's recorded consent is required even when this file is started directly.
    from jobkit import sources
    try:
        sources.require_consent("hh")
    except sources.NoConsent as exc:
        print(json.dumps({"error": "NoConsent", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    ap = argparse.ArgumentParser(prog="python run.py collect hh", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search", help="search cards (by vacancy title unless --any-field)")
    s.add_argument("--query", required=True)
    s.add_argument("--area", type=int, help="region id from https://api.hh.ru/areas")
    s.add_argument("--host", default="hh.ru", choices=HOSTS)
    s.add_argument("--period", type=int, default=30, choices=PERIODS, help="days back")
    s.add_argument("--pages", type=int, default=5, help=f"pages of {PER_PAGE}, at most {MAX_PAGES}")
    s.add_argument("--any-field", action="store_true", help="search in the whole text, not only the title")
    s.add_argument("--remote", action="store_true", help="remote work only")
    s.add_argument("--strict", action="store_true",
                   help="keep only cards whose title has every word of the query (hh adds synonyms)")
    s.add_argument("--out", required=True)
    v = sub.add_parser("vacancy", help="full text of one vacancy")
    v.add_argument("id")
    v.add_argument("--host", default="hh.ru", choices=HOSTS)
    v.add_argument("--fresh", action="store_true", help="read the site even if the text is cached")
    r = sub.add_parser("areas", help="find a region id for --area by name")
    r.add_argument("--find", required=True, help="part of a city or country name, e.g. Казань")
    a = ap.parse_args(argv)
    if a.cmd == "areas":
        try:
            found = find_areas(a.find)
        except (OSError, ValueError) as exc:
            print(json.dumps({"error": f"{type(exc).__name__}: {str(exc)[:200]}"}, ensure_ascii=False))
            return 1
        print(json.dumps(found, ensure_ascii=False, indent=1))
        return 0 if found else 1
    if a.cmd == "search":
        report: dict = {}
        cards = search(a.query, a.area, a.host, a.period, a.pages, a.any_field, report=report, remote=a.remote)
        if a.strict:  # hh finds synonyms too ("директор" -> "руководитель"): drop them here, no extra requests
            report["found"] = len(cards)
            cards = [c for c in cards if strict_match(c["title"], a.query)]
        out = cfg.output_path(a.out)  # inside the personal folder only
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(cards, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({"query": a.query, "cards": len(cards), "out": str(out), **report}, ensure_ascii=False))
        return 1 if report["errors"] else 0
    if not VACANCY_ID_RE.match(a.id):
        print(json.dumps({"key": f"hh:{a.id}", "error": "ValueError: vacancy id must be digits"}, ensure_ascii=False))
        return 1
    key = f"hh:{a.id}"
    # A text read in the last days comes from the cache: no extra requests to a gray source.
    result = textcache.cached_or_fetch(key, lambda: fetch_text(key, f"https://{a.host}/vacancy/{a.id}"),
                                       fresh=a.fresh)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 1 if "error" in result else 0


def check(fetch=get) -> dict:
    """Light health check for `run.py sources check`: one search page parses."""
    report: dict = {}
    cards = search("бухгалтер", None, pages=1, fetch=fetch, pause=lambda: None, report=report)
    return {"ok": bool(cards) and not report["errors"], "cards": len(cards), "errors": report["errors"]}


if __name__ == "__main__":
    sys.exit(main())
