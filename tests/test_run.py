"""Tests for run.py (doctor command)."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(ROOT / "run.py"), *args],
                          capture_output=True, text=True, encoding="utf-8", cwd=ROOT)


def test_doctor_prints_json_report():
    res = run("doctor")
    report = json.loads(res.stdout)
    names = {c["name"] for c in report["checks"]}
    assert {"python", "me_ignored", "openpyxl", "orca", "profile"} <= names
    assert all(c["status"] in {"ok", "warn", "fail"} for c in report["checks"])
    assert res.returncode == (0 if report["ok"] else 1)


def test_unknown_command_shows_usage():
    res = run("nope")
    assert res.returncode == 2
    assert "doctor" in res.stderr
