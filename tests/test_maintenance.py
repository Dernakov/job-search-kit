"""Stage 3: migrations, office lock files, setup, and commands that rerun inside .venv."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

from jobkit import migrate, onboarding, storage
from jobkit import tool as vt

ROOT = Path(__file__).resolve().parents[1]
PROFILE = {"schema_version": 1, "salary": {"currency": "RUB"}, "priority": {"role": {"ACC": 1}}}


def load_run():
    spec = importlib.util.spec_from_file_location("run_module", ROOT / "run.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write_profile(home, profile):
    (home / "profile.json").write_text(json.dumps(profile), encoding="utf-8")


def test_nothing_to_migrate(isolated_home):
    write_profile(isolated_home, PROFILE)
    config = vt.load_config(isolated_home)
    vt.create_workbook(isolated_home / "vacancies.xlsx", config)
    assert migrate.pending(isolated_home) == {"profile": None, "workbook": None, "newer": [], "errors": []}
    assert migrate.migrate(isolated_home) == {"profile": "up to date", "workbook": "up to date"}


def test_profile_migration_chain_with_backup(isolated_home, monkeypatch):
    # Pretend the kit moved to profile version 2: blacklist renamed to "avoid_companies" and back,
    # just to exercise the machinery with a real file.
    write_profile(isolated_home, {**PROFILE, "blacklist_companies": ["Ромашка"]})
    monkeypatch.setattr(migrate, "PROFILE_VERSION", 2)

    def v1_to_v2(p):
        p["blacklist_companies"] = p.pop("blacklist_companies") + ["Лютик"]
        p["schema_version"] = 2
        return p

    monkeypatch.setitem(migrate.PROFILE_MIGRATIONS, 1, v1_to_v2)
    # The schema of this kit version accepts only 1, so allow 2 for the test.
    from jobkit import config as cfg
    real = cfg.validate_profile
    monkeypatch.setattr(cfg, "validate_profile", lambda p: real({**p, "schema_version": 1}))

    assert migrate.pending(isolated_home)["profile"] == (1, 2)
    assert onboarding.next_step(isolated_home)["phase"] == "migrate"
    result = migrate.migrate(isolated_home)
    assert result["profile"] == "1->2" and result["workbook"] == "no workbook"
    saved = json.loads((isolated_home / "profile.json").read_text(encoding="utf-8"))
    assert saved["schema_version"] == 2 and saved["blacklist_companies"] == ["Ромашка", "Лютик"]
    backup = json.loads((Path(result["profile_backup"]) / "profile.json").read_text(encoding="utf-8"))
    assert backup["schema_version"] == 1


def test_failed_migration_writes_nothing(isolated_home, monkeypatch):
    write_profile(isolated_home, PROFILE)
    monkeypatch.setattr(migrate, "PROFILE_VERSION", 3)
    monkeypatch.setitem(migrate.PROFILE_MIGRATIONS, 1, lambda p: {**p, "schema_version": 2})
    with pytest.raises(RuntimeError, match="no migration for profile version 2"):
        migrate.migrate(isolated_home)
    assert json.loads((isolated_home / "profile.json").read_text(encoding="utf-8")) == PROFILE


def test_old_workbook_without_meta_gets_a_version(isolated_home):
    write_profile(isolated_home, PROFILE)
    config = vt.load_config(isolated_home)
    path = isolated_home / "vacancies.xlsx"
    vt.create_workbook(path, config)
    wb = load_workbook(path)
    del wb[vt.META_SHEET]
    wb.save(path)
    assert migrate.pending(isolated_home)["workbook"] == (0, vt.WORKBOOK_SCHEMA_VERSION)
    result = migrate.migrate_workbook(isolated_home)
    assert result["workbook"] == ["0->1"] and Path(result["backup"]).exists()
    assert vt.workbook_schema_version(load_workbook(path)) == vt.WORKBOOK_SCHEMA_VERSION


def test_libreoffice_lock_is_recognised(isolated_home):
    write_profile(isolated_home, PROFILE)
    config = vt.load_config(isolated_home)
    paths = storage.Paths(isolated_home, config)
    vt.create_workbook(paths.workbook, config)
    lo_lock = isolated_home / ".~lock.vacancies.xlsx#"
    lo_lock.write_text("x", encoding="utf-8")
    assert paths.lock_file == lo_lock
    with pytest.raises(storage.WorkbookLocked, match="LibreOffice"):
        storage.check_unlocked(paths)


def test_setup_creates_venv(tmp_path, monkeypatch):
    run = load_run()
    monkeypatch.setattr(run, "VENV", tmp_path / ".venv")
    assert run.setup(["--no-install"]) == 0
    assert run.venv_python().exists()
    assert run.setup(["--bad"]) == 2


def test_dependency_commands_rerun_in_venv(monkeypatch, tmp_path):
    run = load_run()
    fake = tmp_path / ".venv"
    py = fake / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    monkeypatch.setattr(run, "VENV", fake)
    calls = []
    monkeypatch.setattr(run.subprocess, "call", lambda cmd: calls.append(cmd) or 0)
    monkeypatch.setattr(run.importlib.util, "find_spec", lambda name: None)  # "openpyxl is missing here"
    assert run.main(["run.py", "prepare"]) == 0
    assert calls and calls[0][0] == str(py) and calls[0][-1] == "prepare"
    calls.clear()
    assert run.main(["run.py", "next"]) == 0  # stdlib-only commands stay in this Python
    assert calls == []


def test_workbook_failure_leaves_the_profile_untouched(isolated_home, monkeypatch):
    write_profile(isolated_home, PROFILE)
    config = vt.load_config(isolated_home)
    vt.create_workbook(isolated_home / "vacancies.xlsx", config)
    monkeypatch.setattr(migrate, "PROFILE_VERSION", 2)
    monkeypatch.setitem(migrate.PROFILE_MIGRATIONS, 1, lambda p: {**p, "schema_version": 2})
    from jobkit import config as cfg
    real = cfg.validate_profile
    monkeypatch.setattr(cfg, "validate_profile", lambda p: real({**p, "schema_version": 1}))
    monkeypatch.setattr(vt, "WORKBOOK_SCHEMA_VERSION", 3)  # 1 -> 2 has no migration: the workbook step fails
    with pytest.raises(RuntimeError, match="workbook layout 1"):
        migrate.migrate(isolated_home)
    assert json.loads((isolated_home / "profile.json").read_text(encoding="utf-8")) == PROFILE


def test_damaged_workbook_does_not_hide_an_old_profile(isolated_home, monkeypatch):
    write_profile(isolated_home, PROFILE)
    (isolated_home / "vacancies.xlsx").write_bytes(b"not a zip")
    monkeypatch.setattr(migrate, "PROFILE_VERSION", 2)
    check = migrate.pending(isolated_home)
    assert check["profile"] == (1, 2) and check["errors"]


def test_data_newer_than_the_kit(isolated_home, monkeypatch):
    write_profile(isolated_home, PROFILE)
    monkeypatch.setattr(migrate, "PROFILE_VERSION", 0)
    assert onboarding.next_step(isolated_home)["phase"] == "update-kit"


def test_broken_json_names_the_file(isolated_home):
    import pytest as _pytest
    from jobkit import storage as _storage
    bad = isolated_home / "state.json"
    bad.write_bytes(b"\xff\xfe{x")
    with _pytest.raises(ValueError, match="state.json"):
        _storage.read_json(bad, {})


def test_broken_onboarding_state_is_kept_as_a_copy(isolated_home):
    from jobkit import onboarding as _onboarding
    (isolated_home / "onboarding.json").write_text("{x", encoding="utf-8")
    assert _onboarding.load_state(isolated_home)["sources"] == []
    assert (isolated_home / "onboarding.json.broken").read_text(encoding="utf-8") == "{x"
