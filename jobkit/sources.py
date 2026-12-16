"""Vacancy sources as plugins: sources/<id>/ in the repository and the user's own in <home>/sources/<id>/.

Each source folder has source.json (manifest), collector.py (a `main(argv)` function) and README.md
(how to read the site). The user's folder wins when both have the same id, so people can add or
adjust sources without editing tracked files (no conflicts on `git pull`).
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

from . import config as cfg

BUILTIN_DIR = cfg.ROOT / "sources"
ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,30}$")
REQUIRED = ("id", "name", "kind", "risk", "needs")


def _dirs(home: Path) -> list[Path]:
    return [home / "sources", BUILTIN_DIR]  # user's first: it overrides the built-in one


def manifests(home: Path | None = None) -> dict[str, dict]:
    """id -> manifest (with "dir" added). Broken manifests are reported in "problems"."""
    home = home or cfg.home_dir()
    found: dict[str, dict] = {}
    for base in reversed(_dirs(home)):  # built-in first, then the user's on top
        if not base.is_dir():
            continue
        for folder in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))):
            path = folder / "source.json"
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except ValueError as exc:
                found[folder.name] = {"id": folder.name, "dir": str(folder), "problems": [f"source.json: {exc}"]}
                continue
            if not isinstance(data, dict):
                found[folder.name] = {"id": folder.name, "dir": str(folder),
                                      "problems": ["source.json должен быть объектом"]}
                continue
            builtin = folder.name in found and base != BUILTIN_DIR
            problems = [f"нет поля {k!r}" for k in REQUIRED if k not in data]
            if data.get("id") != folder.name:
                problems.append("id в source.json не совпадает с именем папки")
            if not ID_RE.match(folder.name):
                problems.append("имя папки: латиница в нижнем регистре, цифры и _")
            found[folder.name] = {**data, "id": folder.name, "dir": str(folder), "problems": problems,
                                  "user": base != BUILTIN_DIR, "overrides_builtin": builtin}
    return found


def gray_consent(source_id: str, home: Path | None = None) -> bool:
    """True if the person agreed to this gray source during onboarding (see jobkit/onboarding.py).
    Read straight from the state file to keep this module free of onboarding imports."""
    path = (home or cfg.home_dir()) / "onboarding.json"
    try:
        state = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    except (OSError, ValueError):
        return False
    consent = state.get("gray_consent") if isinstance(state, dict) else None
    return isinstance(consent, dict) and bool(consent.get(source_id))


class NoConsent(PermissionError):
    """A gray source was asked to run without the person's consent."""


def load_collector(source_id: str, home: Path | None = None):
    """Import <source>/collector.py as a module (the user's own source wins over a built-in one)."""
    info = manifests(home).get(source_id)
    if info is None or not ID_RE.match(source_id):
        raise KeyError(f"unknown source {source_id!r}")
    if info["problems"]:
        raise ValueError(f"source {source_id!r} is broken: {'; '.join(info['problems'])}")
    if info.get("overrides_builtin"):
        print(f"warning: the user's source {source_id!r} in {info['dir']} replaces the built-in one",
              file=sys.stderr)
    path = Path(info["dir"]) / "collector.py"
    spec = importlib.util.spec_from_file_location(f"jobkit_source_{source_id}", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def is_gray(source_id: str, home: Path | None = None) -> bool:
    """Gray if the source says so, or if it replaces a built-in gray source (a user's copy of
    hh marked "safe" must not skip the consent)."""
    info = manifests(home).get(source_id) or {}
    builtin = BUILTIN_DIR / source_id / "source.json"
    try:
        builtin_gray = builtin.is_file() and json.loads(builtin.read_text(encoding="utf-8-sig")).get("risk") == "gray"
    except (OSError, ValueError, AttributeError):
        builtin_gray = False
    return info.get("risk") == "gray" or builtin_gray


def require_consent(source_id: str, home: Path | None = None) -> None:
    if is_gray(source_id, home) and not gray_consent(source_id, home):
        raise NoConsent(f"{source_id!r} — серый источник: правила площадки запрещают автоматический сбор. "
                        "Нужно согласие человека: python run.py onboarding sources ... --accept-risk")


def run_collector(source_id: str, argv: list[str], home: Path | None = None) -> int:
    """Load <source>/collector.py and call its main(argv). Gray sources need recorded consent."""
    require_consent(source_id, home)
    return load_collector(source_id, home).main(argv)


def listing(home: Path | None = None) -> list[dict]:
    """Short description of every source for the agent and the person."""
    keys = ("id", "name", "risk", "role_types", "regions", "checked", "user", "overrides_builtin", "problems")
    return [{k: m.get(k) for k in keys} for m in manifests(home).values()]


def check(source_ids: list[str] | None = None, home: Path | None = None) -> dict:
    """Live health check: call collector.check() (one small request) for each source that has it."""
    found = manifests(home)
    results = {}
    for sid in source_ids or sorted(found):
        try:
            require_consent(sid, home)
        except NoConsent:
            results[sid] = {"ok": None, "note": "серый источник без согласия человека: не проверяется"}
            continue
        try:
            module = load_collector(sid, home)
        except (KeyError, ValueError, OSError) as exc:
            results[sid] = {"ok": False, "error": str(exc)}
            continue
        if not hasattr(module, "check"):
            results[sid] = {"ok": None, "note": "у источника нет проверки check()"}
            continue
        try:
            results[sid] = module.check()
        except Exception as exc:  # a broken site must not stop checking the others
            results[sid] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return results
