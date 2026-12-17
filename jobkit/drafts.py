"""Mechanical parts of the wave, so the agent only does the thinking.

    candidates build   raw search files (work/raw/*.json) -> work/candidates.json: one entry per
                       vacancy, format and salary from the card; the agent adds coarse_score.
    candidates score   coarse scores (and corrections of geo / role / format) from a plain text file.
    batch-draft        the next selected vacancies -> work/batch.json with every mechanical field
                       filled (texts are read gently and cached); the agent adds components, flags,
                       pros, cons, the letter and notes.
"""
from __future__ import annotations

import random
import re
import time
from datetime import date
from pathlib import Path

from . import config as cfg
from . import rules
from . import sources as src
from . import storage
from . import textcache
from .storage import Paths

# hh work formats and words in other sites' location fields -> the kit's format codes.
HH_FORMATS = {"REMOTE": "удалёнка", "HYBRID": "гибрид", "ON_SITE": "офис", "FIELD_WORK": "офис"}
FORMAT_WORDS = (("удалён", "удалёнка"), ("удален", "удалёнка"), ("remote", "удалёнка"),
                ("гибрид", "гибрид"), ("hybrid", "гибрид"), ("офис", "офис"), ("on-site", "офис"),
                ("onsite", "офис"), ("office", "офис"))
CURRENCY_CODES = {"RUR": "RUB", "BYR": "BYN"}
SCORE_LINE_RE = re.compile(r"^(\S+)\s+(-|\d+(?:[.,]\d+)?)((?:\s+\w+=\S+)*)\s*$")
GRAY_PAUSE = (3.0, 6.0)  # seconds between text requests to a gray source
PAUSE = (1.0, 2.0)


# ================================================================ candidates build

def _key_sources(home: Path) -> dict[str, str]:
    """Key prefix ("hh", "li", "tg") -> source id, from the manifests."""
    out = {}
    for sid, m in src.manifests(home).items():
        out[str(m.get("key_prefix") or sid)] = sid
    return out


def _currency(code) -> str | None:
    if not code:
        return None
    code = str(code).upper()
    return CURRENCY_CODES.get(code, code)


def card_salary(card: dict) -> dict | None:
    """Salary of a card in the kit's shape {min, max, currency, gross}, or None when the card does
    not say whether it is before or after taxes (then the agent fills it from the vacancy text)."""
    sal = card.get("salary")
    if not isinstance(sal, dict):
        return None
    if "min" in sal or "max" in sal:  # hh: already in the kit's shape
        if sal.get("min") is None and sal.get("max") is None:
            return None
        return {"min": sal.get("min"), "max": sal.get("max"), "currency": _currency(sal.get("currency")),
                "gross": bool(sal.get("gross"))}
    taxes = str(sal.get("taxes") or "").lower()  # getmatch: "net" / "gross"
    if taxes in ("net", "gross") and (sal.get("from") or sal.get("to")):
        return {"min": sal.get("from"), "max": sal.get("to"), "currency": _currency(sal.get("currency")),
                "gross": taxes == "gross"}
    return None


def salary_hint(card: dict) -> str | None:
    """Short salary text from any card shape, for reading ("1 500–2 000 BYN до налогов")."""
    sal = card.get("salary")
    if not isinstance(sal, dict):
        return card.get("salary_text") or None
    lo, hi = sal.get("min", sal.get("from")), sal.get("max", sal.get("to"))
    if lo is None and hi is None:
        return card.get("salary_text") or None

    def fmt(x):
        return f"{int(x):,}".replace(",", " ") if isinstance(x, (int, float)) else str(x)

    amount = f"{fmt(lo)}–{fmt(hi)}" if lo is not None and hi is not None else (
        f"от {fmt(lo)}" if lo is not None else f"до {fmt(hi)}")
    cur = _currency(sal.get("currency")) or ""
    kind = {True: " до налогов", False: " на руки"}.get(sal.get("gross")) if "gross" in sal else (
        {"gross": " до налогов", "net": " на руки"}.get(str(sal.get("taxes") or "").lower(), ""))
    return f"{amount} {cur}{kind or ''}".strip()


def card_formats(card: dict) -> set[str]:
    found = {HH_FORMATS[f] for f in card.get("work_formats") or [] if f in HH_FORMATS}
    if card.get("remote") is True:
        found.add("удалёнка")
    text = " ".join(str(x) for x in [card.get("location"), card.get("schedule"), card.get("area"),
                                     *(card.get("locations") or [])] if x).lower()
    found |= {code for word, code in FORMAT_WORDS if word in text}
    return found


def best_format(card: dict, config: dict) -> tuple[str, bool]:
    """(format code, guessed): the best format the card offers for this person; "офис" when the
    card says nothing (guessed=True, the agent checks it in the text)."""
    order = config["priority"]["format"]
    found = [f for f in card_formats(card) if f in order]
    if not found:
        return ("офис" if "офис" in order else min(order, key=order.get)), True
    return min(found, key=lambda f: order[f]), False


def card_location(card: dict) -> str | None:
    for field in ("area", "location", "region"):
        if card.get(field):
            return str(card[field])
    locs = [str(x) for x in card.get("locations") or [] if x]
    return ", ".join(locs[:3]) or None


def card_closed(card: dict) -> bool:
    return bool(card.get("archived")) or card.get("active") is False or bool(card.get("closed"))


def input_file(name: str) -> Path:
    """A file the agent passes to a command: only inside the personal folder, and it must exist."""
    try:
        path = cfg.output_path(name)
    except ValueError:
        raise ValueError(f"{name}: файл должен лежать в личной папке ({cfg.home_dir()})") from None
    if not path.is_file():
        raise FileNotFoundError(f"{name}: файла нет (путь считается от личной папки, например work/raw/hh-rop.json)")
    return path


def role_from_filename(path: Path, roles: dict) -> str | None:
    """hh-rop.json -> "ROP" when ROP is a role of the profile (the READMEs name files like that)."""
    for part in reversed(re.split(r"[-_.]", path.stem)):
        if part.upper() in roles:
            return part.upper()
    return None


def build_candidates(paths: Paths, config: dict, files: list[str], geo: int, role: str | None = None,
                     today: date | None = None) -> dict:
    from . import tool  # needs openpyxl, like every wave command

    today = today or date.today()
    pr = config["priority"]
    if str(geo) not in pr["geo"]:
        raise ValueError(f"--geo должен быть одним из {sorted(pr['geo'])}")
    if role is not None and role not in pr["role"]:
        raise ValueError(f"--role должен быть одним из {sorted(pr['role'])}")
    existing = storage.read_json(paths.candidates, [])
    if not isinstance(existing, list):
        raise ValueError("work/candidates.json должен быть списком")
    state = storage.load_state(paths)
    wave = storage.read_json(paths.wave, None)
    sheets = tool.all_rows(tool.open_workbook(paths, config), config)
    known = tool.known_keys(sheets, state, wave) | {c.get("key") for c in existing if isinstance(c, dict)}
    prefixes = _key_sources(paths.home)
    person_currency = rules.display_currency(config)

    added, problems = [], []
    counts = {"cards": 0, "known_or_repeated": 0, "blacklisted": 0, "closed": 0, "no_key": 0}
    for name in files:
        try:
            path = input_file(name)  # same rule as --out: inside the personal folder
        except FileNotFoundError as exc:
            problems.append(str(exc))
            continue
        file_role = role or role_from_filename(path, pr["role"])
        if file_role is None:
            problems.append(f"{name}: роль не понятна из имени файла — укажите --role")
            continue
        cards = storage.read_json(path, None)
        if not isinstance(cards, list):
            problems.append(f"{name}: нет файла или это не список карточек")
            continue
        for card in cards:
            if not isinstance(card, dict):
                continue
            counts["cards"] += 1
            key = card.get("key")
            source = prefixes.get(str(key).split(":", 1)[0]) if key else None
            url = card.get("href") or card.get("url")
            if not key or not source or not url or not card.get("title") or not card.get("company"):
                counts["no_key"] += 1  # e.g. Telegram posts: no title or company, read them by hand
                continue
            if key in known:
                counts["known_or_repeated"] += 1
                continue
            if card_closed(card):
                counts["closed"] += 1
                continue
            if rules.is_blacklisted(card["company"], config["blacklist_companies"]):
                counts["blacklisted"] += 1
                continue
            known.add(key)
            fmt, guessed = best_format(card, config)
            # "Работа в России": `modified` shows the vacancy is alive better than `published`.
            published = max(str(card.get("published") or ""), str(card.get("modified") or "")) or None
            cand = {"key": key, "source": source, "url": url, "title": card["title"], "company": card["company"],
                    "published": published, "geo": geo, "role": file_role, "format_code": fmt,
                    "coarse_score": None, "salary": card_salary(card), "salary_text": salary_hint(card),
                    "location": card_location(card)}
            checks = []
            if guessed:
                checks.append("формат в карточке не указан: проверьте по тексту")
            cur = (cand["salary"] or {}).get("currency") or _currency((card.get("salary") or {}).get("currency")
                                                                       if isinstance(card.get("salary"), dict) else None)
            if cur and cur != person_currency:
                checks.append(f"зарплата в {cur}, а человек считает в {person_currency}: возможно, работодатель "
                              "из другой страны — проверьте geo")
            if checks:
                cand["check"] = checks
            added.append(cand)
    storage.write_json(paths.candidates, existing + added)
    return {"added": len(added), **counts, "problems": problems, "file": str(paths.candidates),
            "to_score": [_short(c) for c in added],
            "next": "Поставьте coarse_score: `python run.py candidates score <файл>` (строки «ключ оценка», "
                    "см. docs/playbook/wave.md), затем `python run.py dedup`."}


def _short(c: dict) -> dict:
    out = {k: c.get(k) for k in ("key", "title", "company", "salary_text", "location", "format_code", "geo", "role")}
    if c.get("check"):
        out["check"] = c["check"]
    return {k: v for k, v in out.items() if v not in (None, "")}


# ================================================================ candidates score

def parse_scores(text: str) -> tuple[dict[str, dict], list[str]]:
    """Lines "<key> <score> [geo=N] [role=CODE] [format=удалёнка]"; "-" instead of a score removes
    the candidate. Empty lines and lines starting with # are ignored."""
    out, bad = {}, []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = SCORE_LINE_RE.match(line)
        if not m:
            bad.append(f"строка {n}: {line[:80]}")
            continue
        key, score, extra = m.groups()
        if key in out:
            bad.append(f"строка {n}: ключ {key} уже был выше, оставлена первая оценка")
            continue
        item = {"score": None if score == "-" else float(score.replace(",", "."))}
        for pair in extra.split():
            k, _, v = pair.partition("=")
            item[k] = v
        out[key] = item
    return out, bad


def score_candidates(paths: Paths, config: dict, text: str) -> dict:
    cands = storage.read_json(paths.candidates, None)
    if not isinstance(cands, list):
        raise FileNotFoundError("нет work/candidates.json: сначала `python run.py candidates build`")
    scores, bad = parse_scores(text)
    pr = config["priority"]
    by_key = {c.get("key"): c for c in cands if isinstance(c, dict)}
    problems = [f"неверный формат, {b}" for b in bad]
    removed, scored = 0, 0
    for key, item in scores.items():
        cand = by_key.get(key)
        if cand is None:
            problems.append(f"{key}: нет среди кандидатов")
            continue
        if item["score"] is None:
            cand["_remove"] = True
            removed += 1
            continue
        # check the whole line first: a line with a mistake changes nothing
        errs = []
        if not 0 <= item["score"] <= 10:
            errs.append("оценка должна быть от 0 до 10")
        unknown = set(item) - {"score", "geo", "role", "format"}
        if unknown:
            errs.append(f"неизвестные поля {sorted(unknown)} (можно geo=, role=, format=)")
        for field, allowed in (("geo", pr["geo"]), ("role", pr["role"]), ("format", pr["format"])):
            if field in item and item[field] not in allowed:
                errs.append(f"{field} должен быть одним из {sorted(allowed)}")
        if errs:
            problems.append(f"{key}: {'; '.join(errs)}")
            continue
        if "geo" in item:
            cand["geo"] = int(item["geo"])
        if "role" in item:
            cand["role"] = item["role"]
        if "format" in item:
            cand["format_code"] = item["format"]
        if "geo" in item or "format" in item:
            cand.pop("check", None)  # the agent looked at the warning and corrected the card
        cand["coarse_score"] = int(item["score"]) if float(item["score"]).is_integer() else item["score"]
        scored += 1
    cands = [c for c in cands if not (isinstance(c, dict) and c.get("_remove"))]
    storage.write_json(paths.candidates, cands)
    left = [c["key"] for c in cands if isinstance(c, dict) and c.get("coarse_score") is None]
    return {"scored": scored, "removed": removed, "problems": problems, "without_score": len(left),
            "without_score_keys": left[:20], "candidates": len(cands)}


def unscored(candidates) -> list[str]:
    """Keys of candidates made by `candidates build` whose coarse_score is still empty."""
    if not isinstance(candidates, list):
        return []
    return [str(c.get("key")) for c in candidates
            if isinstance(c, dict) and "coarse_score" in c and c["coarse_score"] is None]


# ================================================================ batch-draft

def _link_keys(home: Path) -> dict[str, str]:
    """Source id -> key of `links` in batch.json ("hh", "habr", "linkedin", "hirify", "other")."""
    from .tool import LINK_FIELDS

    by_column = {col: k for k, col in LINK_FIELDS.items()}
    return {sid: by_column.get(m.get("link_column"), "other") for sid, m in src.manifests(home).items()}


def _published(info: dict, cand: dict) -> str | None:
    for value in (info.get("published"), cand.get("published")):
        try:
            if rules.parse_date(value):
                return str(value)[:10]
        except (TypeError, ValueError):
            continue
    return None


def draft_item(cand: dict, info: dict, link_keys: dict, resume: str | None) -> dict:
    """One batch.json entry: everything that does not need judgement is filled, the rest is null."""
    links = {link_keys.get(cand["source"], "other"): cand["url"]}
    for sid, url in (cand.get("extra_links") or {}).items():
        links.setdefault(link_keys.get(sid, "other"), url)
    location = info.get("location") or cand.get("location")
    fmt = cand.get("format_code") or ""
    contacts = [str(x) for x in [info.get("contact_person"), *(info.get("contacts") or [])] if x]
    item = {
        "key": cand["key"],
        "company": info.get("company") or cand["company"],
        "title": info.get("title") or cand["title"],
        "published": _published(info, cand),
        "priority": cand.get("priority"),
        "components": {"role": None, "conditions": None, "company": None},
        "flags": [],
        "salary": cand.get("salary"),
        "format_location": ", ".join(x for x in [fmt[:1].upper() + fmt[1:], location] if x) or None,
        "pros": None,
        "cons": None,
        "source": cand["source"],
        "links": links,
        "resume": resume,
        "recruiter": "; ".join(contacts) or None,
        "how_to_apply": None,
        "channel": "hh",
        "cover_letter": None,
        "needs_input": None,
        "notes": None,
        "vacancy_text": info.get("text") or None,
    }
    if item["salary"] is None and cand.get("salary_text"):
        item["salary_hint"] = cand["salary_text"]  # numbers are known, before/after taxes is not
    if cand.get("history"):
        item["history"] = cand["history"]
    return item


def _resume_default(paths: Paths) -> str | None:
    files = sorted(paths.resumes.glob("*.md")) if paths.resumes.is_dir() else []
    return f"resumes/{files[0].name}" if len(files) == 1 else None


def batch_draft(paths: Paths, config: dict, count: int | None = None, keys: list[str] | None = None,
                fresh: bool = False, sleep=time.sleep, collectors: dict | None = None) -> dict:
    """Add drafts for the next selected vacancies to work/batch.json (items already there are kept)."""
    wave = storage.read_json(paths.wave, None)
    if not wave or wave.get("finished"):
        raise RuntimeError("Нет открытой волны: сначала `prepare` и `select`")
    batch = storage.read_json(paths.batch, [])
    if not isinstance(batch, list):
        raise ValueError("work/batch.json должен быть списком")
    in_batch = {i.get("key") for i in batch if isinstance(i, dict)}
    done = set(wave.get("done") or [])
    open_ = [c for c in wave["selected"] if c["key"] not in done and c["key"] not in in_batch]
    if keys:
        unknown = [k for k in keys if k not in {c["key"] for c in open_}]
        if unknown:
            raise KeyError(f"нет в отборе волны или уже в работе: {unknown}")
        open_ = [c for c in open_ if c["key"] in keys]
    if count is not None and count < 1:
        raise ValueError("--count должен быть не меньше 1")
    todo = open_[:count or config["limits"]["batch_size"]]

    link_keys = _link_keys(paths.home)
    resume = _resume_default(paths)
    collectors = collectors if collectors is not None else {}
    drafted, closed, errors, from_cache = [], [], [], 0
    fetched_from: dict[str, int] = {}
    stopped: set[str] = set()
    for cand in todo:
        key, source = cand["key"], cand["source"]
        if source in stopped:
            errors.append({"key": key, "error": "пропущено: площадка перестала отвечать в этом запуске"})
            continue
        info = None if fresh else textcache.load(key, paths.home)
        if info is not None:
            from_cache += 1
        elif cand.get("text"):  # e.g. a Telegram post: the text came with the card
            info = {"text": cand["text"]}
        else:
            try:
                fetch = collectors.get(source) or _fetcher(source, paths.home)
            except (KeyError, ValueError, OSError) as exc:  # unknown source, no consent, no fetch_text
                errors.append({"key": key, "error": exc.args[0] if exc.args else str(exc)})
                continue
            if fetched_from.get(source):
                sleep(random.uniform(*(GRAY_PAUSE if src.is_gray(source, paths.home) else PAUSE)))
            fetched_from[source] = fetched_from.get(source, 0) + 1
            try:
                info = fetch(key, cand["url"])
            except Exception as exc:  # a person's own collector may raise anything: keep the drafts made so far
                info = {"key": key, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
            if not isinstance(info, dict):
                info = {"key": key, "error": "сборщик вернул не объект"}
            textcache.save(key, info, paths.home)
            if info.get("error") and not info.get("closed"):
                errors.append({"key": key, "error": info["error"]})
                stopped.add(source)  # captcha, network, 429: do not press the site, try again later
                continue
        if info.get("closed"):
            batch.append({"key": key, "skip": "закрыта"})
            closed.append(key)
            continue
        batch.append(draft_item(cand, info, link_keys, resume))
        drafted.append(key)
        storage.write_json(paths.batch, batch)  # after each vacancy: an interruption loses nothing
    storage.write_json(paths.batch, batch)
    left = len([c for c in wave["selected"] if c["key"] not in done and c["key"] not in in_batch]) \
        - len(drafted) - len(closed)
    return {"drafted": drafted, "closed": closed, "errors": errors, "from_cache": from_cache,
            "batch": str(paths.batch), "selected_left": left,
            "fill": ["components", "flags", "pros", "cons", "cover_letter", "how_to_apply", "resume (если null)",
                     "salary (если есть salary_hint)", "needs_input (если вакансия просит ответить на вопрос)",
                     "notes"],
            "next": "Заполните поля со значением null по docs/playbook/wave.md (раздел 3), затем "
                    "`python run.py validate` и `python run.py write`."}


def _fetcher(source: str, home: Path):
    src.require_consent(source, home)
    module = src.load_collector(source, home)
    if not hasattr(module, "fetch_text"):
        raise ValueError(f"источник {source!r} не умеет читать текст вакансии сам: прочитайте её командой "
                         "сборщика и вставьте текст в vacancy_text")
    return module.fetch_text
