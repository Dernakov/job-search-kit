"""Cache of full vacancy texts: <home>/work/raw/vacancies/<key>.json.

A text read once (by `collect <source> vacancy` or by `batch-draft`) is not fetched again while it is
fresh: fewer requests to the sites, which matters most for gray sources. Standard library only, so
collectors can use it.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from . import config as cfg

MAX_AGE_DAYS = 7  # a vacancy can close; after a week the text is read again
_NAME_RE = re.compile(r"[^0-9A-Za-z_.-]")


def cache_dir(home: Path | None = None) -> Path:
    return (home or cfg.home_dir()) / "work" / "raw" / "vacancies"


def cache_path(key: str, home: Path | None = None) -> Path | None:
    """File for one vacancy key ("hh:123" -> hh_123.json); None for an empty or odd key."""
    name = _NAME_RE.sub("_", str(key or "").strip())
    if not name.strip("_.") or len(name) > 120:
        return None
    return cache_dir(home) / f"{name}.json"


def load(key: str, home: Path | None = None, max_age_days: int = MAX_AGE_DAYS,
         now: datetime | None = None) -> dict | None:
    """The cached result for `key` if it is younger than `max_age_days`, else None."""
    path = cache_path(key, home)
    if path is None or not path.is_file():
        return None
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))
        fetched = datetime.fromisoformat(entry["fetched"])
        data = entry["data"]
        stored_key = entry.get("key")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None  # a broken cache file is simply read again from the site
    if stored_key != key:  # "hh:1" and "hh_1" share a file name: never return another vacancy
        return None
    age = (now or datetime.now()) - fetched
    # a date in the future (clock moved back) counts as stale too
    if not isinstance(data, dict) or age > timedelta(days=max_age_days) or age < -timedelta(days=1):
        return None
    return {**data, "cached": fetched.isoformat(timespec="minutes")}


def save(key: str, data: dict, home: Path | None = None, now: datetime | None = None) -> bool:
    """Store a good result. Errors are not cached: the next call tries the site again."""
    path = cache_path(key, home)
    if path is None or not isinstance(data, dict) or data.get("error"):
        return False
    clean = {k: v for k, v in data.items() if k != "cached"}
    entry = {"key": key, "fetched": (now or datetime.now()).isoformat(timespec="seconds"), "data": clean}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(entry, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:  # a full disk or no rights: the text that was read is still returned to the caller
        return False
    return True


def fetch_kwargs(fetch) -> dict:
    """{"fetch": fetch} when a test passes its own fetch function, else {} (the collector's default)."""
    return {} if fetch is None else {"fetch": fetch}


def guarded(key: str, fetch) -> dict:
    """Call fetch() and turn its exceptions into {"key", "error"}; HTTP 404/410 also sets "closed": true.
    Collectors use it in fetch_text(), so one bad vacancy never stops a whole batch."""
    import urllib.error

    try:
        return fetch()
    except urllib.error.HTTPError as exc:
        return {"key": key, "error": f"HTTP {exc.code}", **({"closed": True} if exc.code in (404, 410) else {})}
    except (OSError, ValueError) as exc:  # network, captcha page, a changed site
        return {"key": key, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}


def cached_or_fetch(key: str, fetch, fresh: bool = False, home: Path | None = None) -> dict:
    """Cached result for `key`, or fetch() and cache it. fetch() returns a dict (with "error" on failure)."""
    if not fresh:
        hit = load(key, home)
        if hit is not None:
            return hit
    result = fetch()
    save(key, result, home)
    return result
