"""Onboarding as a resumable state machine. `python run.py next` tells the agent what to do now.

Most steps are checked by looking at the real files, so a step is done only when its result
exists and is valid, not when someone says so. Only consent and the choice of sources are
recorded explicitly (in <home>/onboarding.json).

Steps:
    env       Python, dependencies, me/ ignored by git
    consent   the user read the warnings and agreed       -> run.py onboarding consent
    resume    facts.md without [уточнить] + at least one resumes/*.md
    goals     profile.json valid, at least one role, rubric.md written without [уточнить]
    sources   chosen sources exist (gray ones with consent)  -> run.py onboarding sources habr ...
    profiles  texts for the person's profiles on the chosen sites, or skipped
                                                            -> run.py onboarding profiles hh=manual ...
    calibration  3-5 vacancies evaluated with the person     -> run.py onboarding calibrated
    workbook  me/vacancies.xlsx created                     -> run.py init
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import config as cfg
from . import sources as src
from .storage import read_json, write_json

STATE_NAME = "onboarding.json"
STATE_VERSION = 1
GUIDE = "docs/onboarding/ONBOARDING.md"
WAVE_GUIDE = "docs/playbook/wave.md"
UNCONFIRMED = "[уточнить]"
MIN_FACTS_CHARS = 200

STEPS = [
    ("env", "Проверка окружения"),
    ("consent", "Знакомство и предупреждения"),
    ("resume", "Резюме и факты о человеке"),
    ("goals", "Цель поиска и профиль"),
    ("sources", "Источники вакансий"),
    ("profiles", "Профили на площадках"),
    ("calibration", "Пробная оценка вакансий"),
    ("workbook", "Таблица вакансий"),
]
PROFILE_STATES = ("manual", "skipped")  # manual = texts are ready, the person fills the profile


def state_path(home: Path) -> Path:
    return home / STATE_NAME


def load_state(home: Path) -> dict:
    try:
        state = read_json(state_path(home), {})
    except ValueError:  # half-written or hand-edited file: keep a copy, start the explicit steps again
        broken = state_path(home)
        backup = broken.with_name(broken.name + ".broken")
        if not backup.exists():
            shutil.copy2(broken, backup)
        state = {}
    if not isinstance(state, dict):
        state = {}
    state.setdefault("schema_version", STATE_VERSION)
    state.setdefault("consent", None)
    state.setdefault("sources", [])
    return state


def save_state(home: Path, state: dict) -> None:
    home.mkdir(parents=True, exist_ok=True)
    write_json(state_path(home), state)


# ---------------------------------------------------------------- checks: [] = step is done

def check_env(home: Path) -> list[str]:
    problems = []
    if sys.version_info[:2] < (3, 10):
        problems.append("нужен Python 3.10+")
    if not cfg.dependencies_ok():
        problems.append("зависимости не установлены: выполните `python run.py setup`")
    if home == cfg.home_dir() and home == cfg.ROOT / "me" and shutil.which("git"):
        res = subprocess.run(["git", "check-ignore", "-q", "me/profile.json"], cwd=cfg.ROOT,
                             capture_output=True, timeout=15)
        if res.returncode == 1:
            problems.append("папка me/ не исключена из git (.gitignore): личные данные могут попасть в репозиторий")
    return problems


def check_consent(home: Path, state: dict) -> list[str]:
    return [] if state.get("consent") else ["пользователь ещё не подтвердил, что прочитал предупреждения"]


def check_resume(home: Path) -> list[str]:
    problems = []
    facts = home / "facts.md"
    if not facts.is_file():
        problems.append("нет me/facts.md (проверенные факты о человеке)")
    else:
        text, problem = read_text(facts)
        if problem:
            return [problem]
        if len(text.strip()) < MIN_FACTS_CHARS:
            problems.append(f"me/facts.md слишком короткий (меньше {MIN_FACTS_CHARS} символов)")
        problems += unconfirmed_problems("me/facts.md", text)
    resumes = home / "resumes"
    if not (resumes.is_dir() and any(resumes.glob("*.md"))):
        problems.append("нет ни одного резюме в me/resumes/*.md")
    elif facts.is_file():
        problems += texts_problems(home, sorted(resumes.glob("*.md")))
    return problems


def read_text(path: Path) -> tuple[str | None, str | None]:
    """(text, problem): files edited by hand may be in another encoding (e.g. Notepad, cp1251)."""
    try:
        return path.read_text(encoding="utf-8-sig"), None
    except UnicodeDecodeError:
        return None, f"{path.name} не в кодировке UTF-8: пересохраните файл в UTF-8"
    except OSError as exc:
        return None, f"{path.name} не читается: {exc}"


_CODE_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_INLINE_CODE = re.compile(r"(`+).*?\1")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def unconfirmed_lines(text: str) -> list[int]:
    """Line numbers (1-based) with an open [уточнить] mark. The mark quoted as code (`[уточнить]`,
    as in the templates' instructions), inside fenced code blocks or HTML comments does not count."""
    # blank out comments but keep their newlines, so line numbers stay correct
    text = _HTML_COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    lines = text.splitlines()
    hidden: set[int] = set()  # indexes of lines inside closed fenced blocks
    i = 0
    while i < len(lines):
        opening = _CODE_FENCE.match(lines[i])
        if opening:
            fence = opening.group(1)
            # closed only by the same character, at least as long, with nothing after it
            close = next((j for j in range(i + 1, len(lines))
                          if (m := _CODE_FENCE.match(lines[j])) and m.group(1)[0] == fence[0]
                          and len(m.group(1)) >= len(fence) and not lines[j][m.end():].strip()), None)
            if close is not None:
                hidden.update(range(i, close + 1))
                i = close + 1
                continue
            # an unclosed fence hides nothing: a forgotten ``` must not hide open questions
        i += 1
    return [n for n, line in enumerate(lines, 1)
            if n - 1 not in hidden and UNCONFIRMED in _INLINE_CODE.sub("", line)]


def unconfirmed_problems(name: str, text: str) -> list[str]:
    lines = unconfirmed_lines(text)
    if not lines:
        return []
    return [f"в {name} остались пункты {UNCONFIRMED} (строки {', '.join(map(str, lines))}): "
            "уточните их у человека"]


def texts_problems(home: Path, files: list[Path]) -> list[str]:
    """Numbers in resumes / profile texts must come from facts.md: nothing invented about the person."""
    from . import rules

    if not (home / "facts.md").is_file():
        return ["нет me/facts.md"]
    facts_text, problem = read_text(home / "facts.md")
    if problem or facts_text is None:
        return [problem or "нет me/facts.md"]
    out = []
    for f in files:
        text, problem = read_text(f)
        if problem:
            out.append(problem)
            continue
        invented = rules.invented_numbers(text, facts_text)
        if invented:
            out.append(f"{f.relative_to(home).as_posix()}: числа не из facts.md: {', '.join(invented)}. "
                       "Если это правда — подтвердите у человека и запишите число в facts.md в том же виде; "
                       "иначе уберите")
    return out


def check_goals(home: Path) -> list[str]:
    try:
        profile = cfg.load_profile(home)
    except cfg.ProfileError as exc:
        return [f"me/profile.json: {exc}"]
    if not profile:
        return ["нет me/profile.json (цель поиска)"]
    problems = list(cfg.merged_problems(cfg.deep_merge(cfg.load_defaults(), profile)))
    if not (profile.get("salary") or {}).get("currency"):
        problems.append("в профиле нет salary.currency: валюта, в которой человек считает зарплату")
    if not (profile.get("priority") or {}).get("role"):
        problems.append("в профиле нет ни одной роли (priority.role)")
    rubric = home / "rubric.md"
    text, problem = read_text(rubric) if rubric.is_file() else (None, None)
    if problem:
        problems.append(problem)
    elif not text or len(text.strip()) < 100:
        problems.append("нет me/rubric.md: что ищет человек и как оценивать вакансии")
    else:
        missing = [r for r in (profile.get("priority") or {}).get("role") or {} if r not in text]
        if missing:
            problems.append(f"в me/rubric.md не описаны роли {missing}: для каждой — что подходит и как оценивать")
        problems += unconfirmed_problems("me/rubric.md", text)
    return problems


def check_sources(home: Path, state: dict) -> list[str]:
    chosen = state.get("sources") or []
    if not chosen:
        return ["источники ещё не выбраны"]
    known = src.manifests(home)
    problems = [f"неизвестный источник {s!r}" for s in chosen if s not in known]
    consent = state.get("gray_consent") if isinstance(state.get("gray_consent"), dict) else {}
    problems += [f"серый источник {s!r} выбран без согласия человека" for s in gray_sources(chosen, known, home)
                 if not consent.get(s)]
    return problems


def profile_sites(home: Path, state: dict) -> list[str]:
    """Chosen sources where the person has a profile of their own (manifest field "profile": true)."""
    known = src.manifests(home)
    return [s for s in state.get("sources") or [] if known.get(s, {}).get("profile")]


def check_profiles(home: Path, state: dict) -> list[str]:
    profiles = state.get("profiles") if isinstance(state.get("profiles"), dict) else {}
    problems, ready = [], []
    for site in profile_sites(home, state):
        status = profiles.get(site)
        if status not in PROFILE_STATES:
            problems.append(f"профиль на {site}: подготовьте тексты (me/profile-texts/{site}.md) "
                            f"или отметьте пропуск: onboarding profiles {site}=skipped")
        elif status == "manual":
            path = home / "profile-texts" / f"{site}.md"
            if not path.is_file():
                problems.append(f"нет me/profile-texts/{site}.md")
            else:
                ready.append(path)
    return problems + texts_problems(home, ready)


CALIBRATION_HEADING = "## Пробная оценка"


MIN_CALIBRATION_ENTRIES = 3


def calibration_entries(rubric_text: str) -> int:
    """Rows or bullets with text in the «Пробная оценка» section(s) (table header rows do not count)."""
    count, inside = 0, False
    for line in rubric_text.splitlines():
        if line.startswith("## "):
            inside = line.startswith(CALIBRATION_HEADING)
            continue
        s = line.strip()
        if not inside or not s:
            continue
        if s.startswith("|") and not re.fullmatch(r"[|\s:-]+", s) and "Вакансия" not in s:
            count += 1
        elif s.startswith(("-", "*")) and len(s) > 3:
            count += 1
    return count


def check_calibration(home: Path, state: dict) -> list[str]:
    problems = []
    rubric = home / "rubric.md"
    text, problem = read_text(rubric) if rubric.is_file() else (None, None)
    if problem:
        problems.append(problem)
    elif not text or calibration_entries(text) < MIN_CALIBRATION_ENTRIES:
        problems.append(f"итоги пробной оценки не записаны: в me/rubric.md нужен раздел «{CALIBRATION_HEADING[3:]}» "
                        f"хотя бы с {MIN_CALIBRATION_ENTRIES} записями (вакансия, оценка, мнение человека)")
    if not state.get("calibrated"):
        problems.append("пробная оценка 3–5 вакансий вместе с человеком ещё не отмечена")
    return problems


def check_workbook(home: Path) -> list[str]:
    return [] if (home / "vacancies.xlsx").is_file() else ["таблица me/vacancies.xlsx ещё не создана"]


def step_problems(step: str, home: Path, state: dict) -> list[str]:
    if step == "env":
        return check_env(home)
    if step == "consent":
        return check_consent(home, state)
    if step == "resume":
        return check_resume(home)
    if step == "goals":
        return check_goals(home)
    if step == "sources":
        return check_sources(home, state)
    if step == "profiles":
        return check_profiles(home, state)
    if step == "calibration":
        return check_calibration(home, state)
    if step == "workbook":
        return check_workbook(home)
    raise KeyError(step)


HOW = {
    "env": "Исправьте проблемы окружения (см. problems) и снова выполните `python run.py next`.",
    "consent": "Расскажите человеку, что делает kit, и прочитайте предупреждения (раздел «Шаг 1» в гиде). "
               "Когда он согласится: `python run.py onboarding consent`.",
    "resume": "Попросите резюме (файл в me/inbox/ или текст в чате), выпишите проверенные факты в me/facts.md "
              "и сохраните резюме в me/resumes/<название>.md (раздел «Шаг 2»).",
    "goals": "Расспросите о цели поиска, запишите me/profile.json и me/rubric.md, затем `python run.py validate-profile` (раздел «Шаг 3»).",
    "sources": "Предложите источники под профиль и запишите выбор: `python run.py onboarding sources <id> ...`; "
               "для серых (hh, LinkedIn) — только после согласия человека, с `--accept-risk` (раздел «Шаг 4»).",
    "profiles": "Подготовьте тексты профиля для каждой площадки (me/profile-texts/<id>.md) по шаблону "
                "templates/profile-texts.template.md; человек вставляет их сам. Затем "
                "`python run.py onboarding profiles hh=manual habr=skipped ...` (раздел «Шаг 5»).",
    "calibration": "Оцените вместе с человеком 3–5 свежих вакансий из выбранных источников, уточните "
                   "me/rubric.md по его ответам, затем `python run.py onboarding calibrated` (раздел «Шаг 6»).",
    "workbook": "Создайте таблицу: `python run.py init` (раздел «Шаг 7»).",
}


def next_step(home: Path | None = None) -> dict:
    """What the agent should do now: the first unfinished onboarding step, or the wave."""
    home = home or cfg.home_dir()
    from . import migrate  # late import: keeps `next` working before dependencies are installed

    check = migrate.pending(home)
    todo = {k: check[k] for k in ("profile", "workbook") if check[k]}
    if check["newer"]:
        return {"phase": "update-kit", "newer": check["newer"],
                "do": "Данные человека сделаны более новой версией kit: обновите kit (`git pull`), "
                      "затем снова `python run.py next`."}
    if todo:
        return {"phase": "migrate", "outdated": {k: f"{a} -> {b}" for k, (a, b) in todo.items()},
                "do": "Kit обновился, а данные человека в старом формате: выполните `python run.py migrate` "
                      "(сначала делается бэкап), затем снова `python run.py next`."}
    state = load_state(home)
    for i, (step, title) in enumerate(STEPS, 1):
        problems = step_problems(step, home, state)
        if problems:
            return {"phase": "onboarding", "step": step, "title": title, "progress": f"{i}/{len(STEPS)}",
                    "problems": problems, "do": HOW[step], "guide": f"{GUIDE}#{step}"}
    wave = read_json(home / "work" / "wave.json", None)
    if wave and not wave.get("finished"):
        do = "Волна не закончена: `python run.py prepare` покажет, где остановились, дальше — по гиду волны."
    else:
        do = ("Онбординг пройден. Предложите человеку запустить волну поиска; по его согласию — "
              "по гиду волны, начиная с `python run.py prepare`. Job Desk: `python run.py app`.")
    return {"phase": "wave", "sources": state["sources"], "do": do, "guide": WAVE_GUIDE}


def record_consent(home: Path) -> dict:
    state = load_state(home)
    state["consent"] = datetime.now().isoformat(timespec="seconds")
    save_state(home, state)
    return {"consent": state["consent"]}


def gray_sources(chosen: list[str], known: dict, home: Path | None = None) -> list[str]:
    return [s for s in chosen if known.get(s, {}).get("risk") == "gray" or src.is_gray(s, home)]


def record_sources(home: Path, chosen: list[str], accept_risk: bool = False) -> dict:
    """Save the chosen sources. Gray ones (their site's terms forbid automated reading) need
    `accept_risk`, which the agent passes only after the person explicitly agreed."""
    known = src.manifests(home)
    unknown = [s for s in chosen if s not in known]
    if unknown or not chosen:
        raise ValueError(f"неизвестные источники: {unknown}; доступны: {sorted(known)}")
    gray = gray_sources(chosen, known, home)
    if gray and not accept_risk:
        raise ValueError(f"серые источники {gray}: правила этих площадок запрещают автоматический сбор. "
                         "Расскажите об этом человеку; только после его явного согласия повторите с --accept-risk")
    state = load_state(home)
    if state.get("sources") and set(state["sources"]) != set(chosen):
        state["calibrated"] = None  # other sources, other vacancies: evaluate a few again
    state["sources"] = list(dict.fromkeys(chosen))
    now = datetime.now().isoformat(timespec="seconds")
    consent = state.get("gray_consent") if isinstance(state.get("gray_consent"), dict) else {}
    state["gray_consent"] = {s: consent.get(s) or now for s in gray}  # only the chosen ones stay
    save_state(home, state)
    return {"sources": state["sources"], "gray_consent": state["gray_consent"]}


def record_profiles(home: Path, pairs: list[str]) -> dict:
    """pairs like ["hh=manual", "habr=skipped"]."""
    state = load_state(home)
    sites = profile_sites(home, state)
    profiles = state.get("profiles") if isinstance(state.get("profiles"), dict) else {}
    for pair in pairs:
        site, sep, status = pair.partition("=")
        if not sep or site not in sites or status not in PROFILE_STATES:
            raise ValueError(f"ожидается <площадка>=manual|skipped для площадок {sites}, получено {pair!r}")
        profiles[site] = status
    state["profiles"] = profiles
    save_state(home, state)
    return {"profiles": profiles}


def record_calibration(home: Path) -> dict:
    state = load_state(home)
    state["calibrated"] = datetime.now().isoformat(timespec="seconds")
    save_state(home, state)
    return {"calibrated": state["calibrated"]}


def reset(home: Path) -> dict:
    """Start onboarding again: the state file is archived, personal files stay."""
    path = state_path(home)
    if path.exists():
        backup = home / "backups" / f"onboarding-{datetime.now():%Y%m%d-%H%M%S}.json"
        backup.parent.mkdir(parents=True, exist_ok=True)
        path.replace(backup)
        return {"reset": True, "backup": str(backup)}
    return {"reset": False}


def main(argv: list[str]) -> int:
    """run.py onboarding consent | sources ID [ID...] [--accept-risk] | profiles SITE=manual|skipped ...
    | calibrated | reset | status"""
    home = cfg.home_dir()
    if not argv or argv[0] not in {"consent", "sources", "profiles", "calibrated", "reset", "status"}:
        print("Usage: python run.py onboarding consent | sources ID [ID ...] [--accept-risk] | "
              "profiles SITE=manual|skipped ... | calibrated | reset | status", file=sys.stderr)
        return 2
    try:
        if argv[0] == "consent":
            result = record_consent(home)
        elif argv[0] == "sources" and any(a in ("-h", "--help") for a in argv[1:]):
            print("Usage: python run.py onboarding sources ID [ID ...] [--accept-risk]\n"
                  "IDs: python run.py sources list. --accept-risk only after the person agreed to gray sources.")
            return 0
        elif argv[0] == "sources":
            ids = [a for a in argv[1:] if a != "--accept-risk"]
            result = record_sources(home, ids, accept_risk="--accept-risk" in argv[1:])
        elif argv[0] == "profiles" and (not argv[1:] or any(a in ("-h", "--help") for a in argv[1:])):
            print("Usage: python run.py onboarding profiles SITE=manual|skipped [SITE=...]\n"
                  "manual = texts are in me/profile-texts/SITE.md and the person fills the profile; "
                  "skipped = no profile on this site.")
            return 0
        elif argv[0] == "profiles":
            result = record_profiles(home, argv[1:])
        elif argv[0] == "calibrated":
            result = record_calibration(home)
        elif argv[0] == "reset":
            result = reset(home)
        else:
            state = load_state(home)
            result = {step: (step_problems(step, home, state) or "ok") for step, _ in STEPS}
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0
