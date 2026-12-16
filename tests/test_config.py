"""Tests for jobkit/config.py: defaults + profile, schema validation, home folder."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from jobkit import config as cfg
from jobkit import tool as vt

ROOT = Path(__file__).resolve().parents[1]


def test_defaults_have_no_personal_overrides():
    d = cfg.load_defaults()
    assert d["blacklist_companies"] == []
    assert d["priority"]["role"] == {}
    assert all(ch["must_contain"] == [] for ch in d["letter"]["channels"].values())
    assert "fact_files" not in d["letter"]


def test_example_profile_is_valid_and_merges():
    example = cfg.read_json(ROOT / "templates" / "profile.example.json")
    assert cfg.validate_profile(example) == []
    config = vt.load_config(profile=example)
    assert config["priority"]["role"] == {"ACC": 1, "FIN": 2}
    # Nested merge: the profile changes only the signature, limits stay from the defaults.
    assert config["letter"]["channels"]["hh"]["must_contain"] == ["@example_handle"]
    assert config["letter"]["channels"]["hh"]["max_chars"] == cfg.load_defaults()["letter"]["channels"]["hh"]["max_chars"]


def test_deep_merge_replaces_lists_and_keeps_base():
    base = {"a": {"x": 1, "y": [1, 2]}, "b": 1}
    out = cfg.deep_merge(base, {"a": {"y": [3]}})
    assert out == {"a": {"x": 1, "y": [3]}, "b": 1}
    assert base["a"]["y"] == [1, 2]  # base is not modified


@pytest.mark.parametrize("profile, fragment", [
    ({}, "schema_version"),
    ({"schema_version": 2}, "допустимо только"),
    ({"schema_version": 1, "unknown": 1}, "неизвестное поле"),
    ({"schema_version": 1, "blacklist_companies": "Ромашка"}, "ожидается array"),
    ({"schema_version": 1, "blacklist_companies": ["  "]}, "пустая строка"),
    ({"schema_version": 1, "priority": {"role": {"ACC": 0}}}, "меньше 1"),
    ({"schema_version": 1, "priority": {"role": {"ACC": True}}}, "ожидается integer"),
    ({"schema_version": 1, "net_salary_factor": {"RUB": 0}}, "больше 0"),
    ({"schema_version": 1, "letter": {"channels": {"hh": {"must_contain": "@x"}}}}, "ожидается array"),
    ([], "ожидается object"),
    ({"schema_version": 1, "penalties": {"relocation_outside_city": 1}}, "неизвестное поле"),
    ({"schema_version": 1, "limits": {"queue_ttl_days_city": 3}}, "неизвестное поле"),
    ({"schema_version": 1, "net_salary_factor": {"rub": 0.9}}, "имя поля"),
    ({"schema_version": 1, "net_salary_factor": {"RUB": float("nan")}}, "ожидается number"),
    ({"schema_version": 1, "priority": {"geo": {"7": "Луна"}}}, "имя поля"),
])
def test_invalid_profiles(profile, fragment):
    errors = cfg.validate_profile(profile)
    assert any(fragment in e for e in errors), errors


def test_invalid_profile_is_refused_by_load_config():
    with pytest.raises(cfg.ProfileError):
        vt.load_config(profile={"schema_version": 1, "oops": True})


def test_new_letter_channel_must_be_complete():
    with pytest.raises(ValueError, match="не хватает"):
        vt.load_config(profile={"schema_version": 1, "letter": {"channels": {"linkedin": {"must_contain": []}}}})


def test_profile_file_in_home(tmp_path):
    assert cfg.load_profile(tmp_path) == {}  # before onboarding
    (tmp_path / "profile.json").write_text(json.dumps({"schema_version": 1, "blacklist_companies": ["Ромашка"]}),
                                           encoding="utf-8-sig")  # BOM from Notepad is fine
    assert vt.load_config(tmp_path)["blacklist_companies"] == ["Ромашка"]
    (tmp_path / "profile.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(cfg.ProfileError, match="не JSON"):
        cfg.load_profile(tmp_path)


def test_home_dir_env(monkeypatch, tmp_path):
    monkeypatch.setenv("JSK_HOME", str(tmp_path))
    assert cfg.home_dir() == tmp_path.resolve()
    monkeypatch.delenv("JSK_HOME")
    assert cfg.home_dir() == ROOT / "me"


def run(*args, env_home=None):
    import os
    env = dict(os.environ)
    if env_home:
        env["JSK_HOME"] = str(env_home)
    return subprocess.run([sys.executable, str(ROOT / "run.py"), *args], capture_output=True, text=True,
                          encoding="utf-8", cwd=ROOT, env=env)


def test_validate_profile_command(tmp_path):
    res = run("validate-profile", env_home=tmp_path)
    assert res.returncode == 1 and json.loads(res.stdout)["state"] == "missing"
    good = tmp_path / "p.json"
    good.write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
    res = run("validate-profile", "--file", str(good))
    assert res.returncode == 0 and json.loads(res.stdout) == {"ok": True, "state": "ok", "file": "p.json", "problems": []}
    assert run("validate-profile", "--bad").returncode == 2


def test_wave_command_through_run_py(tmp_path):
    res = run("init", env_home=tmp_path)
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "vacancies.xlsx").exists()
    res = run("sync", env_home=tmp_path)
    assert res.returncode == 0, res.stderr


def test_unsupported_schema_keyword_is_a_bug():
    with pytest.raises(ValueError, match="unsupported keywords"):
        cfg.check_schema("x", {"type": "string", "format": "email"})
    with pytest.raises(ValueError, match="unsupported type"):
        cfg.check_schema("x", {"type": "null"})


def test_merged_config_does_not_share_profile_objects():
    profile = {"schema_version": 1, "blacklist_companies": ["Ромашка"]}
    config = vt.load_config(profile=profile)
    config["blacklist_companies"].append("Лютик")
    assert profile["blacklist_companies"] == ["Ромашка"]


def test_pattern_must_match_whole_value():
    assert any("имя поля" in e for e in cfg.validate_profile({"schema_version": 1, "priority": {"geo": {"1\n": "x"}}}))
    assert any("неизвестное поле" in e for e in cfg.validate_profile(
        {"schema_version": 1, "priority": {"format": {"вахта": 1}}}))
