"""Updates of the user's data after `git pull`: profile and workbook layout versions.

    python run.py migrate          back up, then bring me/profile.json and me/vacancies.xlsx up to date

Each migration is a function registered for the version it upgrades FROM; they run one by one
(1 -> 2 -> 3 ...). Order of work, so a failure never leaves the data half-updated:
  1. the new profile is computed and validated in memory (nothing written yet);
  2. the workbook is backed up and migrated under the workbook lock (atomic save);
  3. only then the profile is backed up and written.
There are no migrations yet: the current versions are both 1. The machinery is here so that
the first change of the format ships together with its migration.
"""
from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import config as cfg
from .storage import read_json, write_json

PROFILE_VERSION = 1  # must match templates/profile.schema.json and config/defaults.json

# version -> function(profile dict) -> new profile dict (with schema_version = version + 1)
PROFILE_MIGRATIONS: dict[int, Callable[[dict], dict]] = {}
# version -> function(openpyxl Workbook, config) -> None (changes the workbook in place)
WORKBOOK_MIGRATIONS: dict[int, Callable] = {}


def profile_version(home: Path) -> int | None:
    path = home / cfg.PROFILE_NAME
    if not path.exists():
        return None
    data = read_json(path, {})
    version = data.get("schema_version") if isinstance(data, dict) else None
    return version if isinstance(version, int) and not isinstance(version, bool) else None


def workbook_version(home: Path) -> int | None:
    """Layout version of me/vacancies.xlsx (0 = made before the _meta sheet), None if there is none.
    Needs openpyxl (ImportError otherwise)."""
    path = home / "vacancies.xlsx"
    if not path.exists():
        return None
    from openpyxl import load_workbook

    from . import tool

    wb = load_workbook(path, read_only=True)
    try:
        return tool.workbook_schema_version(wb) or 0
    finally:
        wb.close()


def pending(home: Path) -> dict:
    """What is outdated or too new, checked separately so one broken file does not hide the other:
    {"profile": (from, to) | None, "workbook": (from, to) | None, "newer": [...], "errors": [...]}."""
    out: dict = {"profile": None, "workbook": None, "newer": [], "errors": []}
    try:
        pv = profile_version(home)
        if pv is not None and pv < PROFILE_VERSION:
            out["profile"] = (pv, PROFILE_VERSION)
        elif pv is not None and pv > PROFILE_VERSION:
            out["newer"].append(f"profile {pv} > {PROFILE_VERSION}")
    except ValueError as exc:
        out["errors"].append(f"profile.json: {exc}")
    try:
        from . import tool

        wv = workbook_version(home)
        if wv is not None and wv < tool.WORKBOOK_SCHEMA_VERSION:
            out["workbook"] = (wv, tool.WORKBOOK_SCHEMA_VERSION)
        elif wv is not None and wv > tool.WORKBOOK_SCHEMA_VERSION:
            out["newer"].append(f"workbook {wv} > {tool.WORKBOOK_SCHEMA_VERSION}")
    except ImportError:
        pass  # no openpyxl in this Python: the workbook is checked where dependencies exist
    except Exception as exc:  # damaged xlsx and the like
        out["errors"].append(f"vacancies.xlsx: {exc}")
    return out


def migrated_profile(home: Path) -> dict | None:
    """The profile brought to PROFILE_VERSION in memory, or None if nothing to do. Writes nothing."""
    version = profile_version(home)
    if version is None or version >= PROFILE_VERSION:
        return None
    profile = read_json(home / cfg.PROFILE_NAME, {})
    while profile["schema_version"] < PROFILE_VERSION:
        v = profile["schema_version"]
        if v not in PROFILE_MIGRATIONS:
            raise RuntimeError(f"no migration for profile version {v}: update the kit (git pull)")
        profile = PROFILE_MIGRATIONS[v](dict(profile))
        if profile.get("schema_version") != v + 1:
            raise RuntimeError(f"profile migration from {v} did not set schema_version {v + 1}")
    errors = cfg.profile_problems(profile)
    if errors:
        raise RuntimeError(f"migrated profile is invalid, nothing written: {'; '.join(errors)}")
    return profile


def write_profile(home: Path, profile: dict, old_version: int) -> dict:
    target = home / "backups" / "migrate" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target.mkdir(parents=True)
    shutil.copy2(home / cfg.PROFILE_NAME, target / cfg.PROFILE_NAME)
    write_json(home / cfg.PROFILE_NAME, profile)
    return {"profile": f"{old_version}->{profile['schema_version']}", "profile_backup": str(target)}


def migrate_workbook(home: Path, config: dict | None = None) -> dict:
    """Bring the workbook layout up to date. `config` is passed when the profile is being migrated
    too (the new profile is not on disk yet)."""
    from . import storage, tool

    config = config or tool.load_config(home)
    paths = storage.Paths(home, config)
    if not paths.workbook.exists():
        return {"workbook": "no workbook"}
    with storage.workbook_lock(paths):
        wb = tool.open_workbook(paths, config, check_layout=False)  # refuses a workbook newer than the kit
        version = tool.workbook_schema_version(wb) or 0
        if version >= tool.WORKBOOK_SCHEMA_VERSION:
            return {"workbook": "up to date"}
        backup = storage.backup(paths, "migrate", 10)
        steps = []
        while version < tool.WORKBOOK_SCHEMA_VERSION:
            # Version 0 = made before the _meta sheet existed: only the version mark is added.
            if version != 0:
                if version not in WORKBOOK_MIGRATIONS:
                    raise RuntimeError(f"no migration for workbook layout {version}: update the kit (git pull)")
                WORKBOOK_MIGRATIONS[version](wb, config)
            steps.append(f"{version}->{version + 1}")
            version += 1
        tool.write_meta(wb)
        tool.save_workbook(wb, paths)
    return {"workbook": steps, "backup": str(backup)}


def migrate(home: Path | None = None) -> dict:
    home = home or cfg.home_dir()
    old_version = profile_version(home)
    new_profile = migrated_profile(home)  # 1. in memory only
    config = None
    if (home / "vacancies.xlsx").exists():
        from . import tool  # ImportError here, before anything is written, if openpyxl is missing

        config = tool.load_config(home, profile=new_profile) if new_profile else None
    if (home / "vacancies.xlsx").exists():
        result = migrate_workbook(home, config)  # 2.
    else:
        result = {"workbook": "no workbook"}
    if new_profile is not None:
        result.update(write_profile(home, new_profile, old_version))  # 3.
    else:
        result["profile"] = "up to date" if old_version is not None else "no profile"
    return result
