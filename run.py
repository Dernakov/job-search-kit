"""Single entry point of job-search-kit. Start here: python run.py next

Usage:
    python run.py setup [--no-install]        first run: create .venv and install dependencies
    python run.py next                        what to do now (onboarding step or the wave), JSON
    python run.py onboarding consent|sources ID...|reset|status
    python run.py doctor                      check the environment, prints JSON
    python run.py validate-profile [--file F] check me/profile.json against the schema
    python run.py collect SOURCE ...          run a vacancy source, e.g. collect habr search --help
    python run.py sources list | check [ID|--all]  vacancy sources: list, or a quick live check
    python run.py app [--port N] [--home DIR] start Job Desk (local web app)
    python run.py demo [--clean]              made-up data in sandbox-demo/ to try Job Desk
    python run.py migrate                     after `git pull`: update the format of your data in me/
    python run.py enable-hirify | disable-hirify | hirify-status   optional Hirify source (Claude Code)
    python run.py <wave command> [options]    workbook and wave commands, see below

Wave commands (all print JSON): init, relayout, sync, status, statuses, reserve-return,
prepare, candidates, dedup, merge, drop, select, batch-draft, validate, write, finish, backup.
Details: python run.py <command> --help

setup, next, onboarding, doctor and validate-profile use only the standard library and work before
any install. Commands that need dependencies run in .venv automatically when it exists.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
MIN_PYTHON = (3, 10)
# The Orca CLI is called "orca" on Windows and macOS, "orca-ide" on Linux.
ORCA_NAMES = ("orca", "orca-ide")


def _check(name: str, status: str, detail: str) -> dict:
    """One line of the doctor report. status is ok | warn | fail."""
    return {"name": name, "status": status, "detail": detail}


def check_python() -> dict:
    ver = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info[:2] >= MIN_PYTHON:
        return _check("python", "ok", ver)
    need = ".".join(map(str, MIN_PYTHON))
    return _check("python", "fail", f"{ver}; нужен Python {need}+")


def check_me_ignored() -> dict:
    """The personal folder me/ must never be committed."""
    if shutil.which("git") is None:
        return _check("me_ignored", "warn", "git не найден, проверка пропущена")
    try:
        # check-ignore exits 0 when the path is ignored, 1 when not, 128 outside a repo.
        res = subprocess.run(
            ["git", "check-ignore", "-q", "me/profile.json"],
            cwd=ROOT, capture_output=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return _check("me_ignored", "warn", f"git не ответил: {exc}")
    if res.returncode == 0:
        return _check("me_ignored", "ok", "папка me/ исключена из git")
    if res.returncode == 1:
        return _check("me_ignored", "fail", "папка me/ НЕ в .gitignore: личные данные могут попасть в git")
    return _check("me_ignored", "warn", "это не git-репозиторий, проверка пропущена")


def check_openpyxl() -> dict:
    from jobkit import config as cfg

    if importlib.util.find_spec("openpyxl") is not None:
        return _check("openpyxl", "ok", f"установлен ({sys.executable})")
    if cfg.dependencies_ok():
        return _check("openpyxl", "ok", "установлен в .venv (команды запускаются там автоматически)")
    return _check("openpyxl", "warn", "зависимости не установлены: python run.py setup")


def check_orca() -> dict:
    for name in ORCA_NAMES:
        if shutil.which(name):
            return _check("orca", "ok", f"найден: {name}")
    return _check("orca", "warn", "Orca не найдена; нужна только для режима со входом в аккаунт")


def profile_file_state(path: Path) -> tuple[str, list[str]]:
    """('missing' | 'invalid' | 'ok', problems) for a profile file."""
    from jobkit import config as cfg  # stdlib only, safe before installing dependencies

    if not path.exists():
        return "missing", [f"{path.name} не найден: профиль появится после онбординга"]
    try:
        profile = cfg.read_json(path)
    except (OSError, ValueError) as exc:
        return "invalid", [f"{path.name} не читается как JSON: {exc}"]
    errors = cfg.profile_problems(profile)
    return ("invalid" if errors else "ok"), errors


def check_profile() -> dict:
    from jobkit import config as cfg

    state, errors = profile_file_state(cfg.home_dir() / cfg.PROFILE_NAME)
    if state == "ok":
        return _check("profile", "ok", "профиль в порядке")
    if state == "missing":
        return _check("profile", "warn", "профиля ещё нет: пройдите онбординг")
    return _check("profile", "fail", "; ".join(errors))


def check_migrations() -> dict:
    from jobkit import config as cfg
    from jobkit import migrate

    check = migrate.pending(cfg.home_dir())
    if check["newer"]:
        return _check("migrations", "fail", f"данные новее kit ({', '.join(check['newer'])}): обновите kit, git pull")
    todo = {k: check[k] for k in ("profile", "workbook") if check[k]}
    if todo:
        parts = ", ".join(f"{k} {a}->{b}" for k, (a, b) in todo.items())
        return _check("migrations", "warn", f"данные в старом формате ({parts}): python run.py migrate")
    if check["errors"]:
        return _check("migrations", "warn", "не удалось проверить версии: " + "; ".join(check["errors"]))
    return _check("migrations", "ok", "формат данных актуален")


def check_hirify() -> dict:
    from jobkit import hirify

    try:
        st = hirify.status()
    except ValueError as exc:
        return _check("hirify", "warn", f"не удалось прочитать настройки: {exc}")
    if not st["server"]:
        return _check("hirify", "ok", "Hirify не подключён (необязательный источник)")
    if not st["guard_hook"] or st["self_test"]:
        return _check("hirify", "fail", "Hirify подключён БЕЗ рабочей защиты от откликов: "
                      "python run.py enable-hirify или disable-hirify")
    return _check("hirify", "ok", "Hirify подключён, защита работает")


def doctor(argv: list[str]) -> int:
    checks = [check_python(), check_me_ignored(), check_openpyxl(), check_orca(), check_profile(),
              check_migrations(), check_hirify()]
    ok = all(c["status"] != "fail" for c in checks)
    print(json.dumps({"ok": ok, "checks": checks}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def validate_profile(argv: list[str]) -> int:
    from jobkit import config as cfg

    path = Path(argv[1]) if len(argv) == 2 and argv[0] == "--file" else cfg.home_dir() / cfg.PROFILE_NAME
    if argv and not (len(argv) == 2 and argv[0] == "--file"):
        print("Usage: python run.py validate-profile [--file PATH]", file=sys.stderr)
        return 2
    state, errors = profile_file_state(path)
    print(json.dumps({"ok": state == "ok", "state": state, "file": path.name, "problems": errors},
                     ensure_ascii=False, indent=2))
    return 0 if state == "ok" else 1


def wave_command(argv: list[str]) -> int:
    """Workbook and wave commands live in jobkit.tool (needs openpyxl)."""
    try:
        from jobkit import tool
    except ImportError as exc:
        print(json.dumps({"error": "ImportError", "message": f"{exc}: pip install -r requirements.txt"},
                         ensure_ascii=False), file=sys.stderr)
        return 1
    return tool.main(argv)


def next_command(argv: list[str]) -> int:
    from jobkit import onboarding

    print(json.dumps(onboarding.next_step(), ensure_ascii=False, indent=2))
    return 0


def onboarding_command(argv: list[str]) -> int:
    from jobkit import onboarding

    return onboarding.main(argv)


def collect_command(argv: list[str]) -> int:
    from jobkit import sources

    if not argv:
        known = sorted(sources.manifests())
        print(f"Usage: python run.py collect SOURCE ...  (sources: {', '.join(known)})", file=sys.stderr)
        return 2
    sys.path.insert(0, str(ROOT))  # collectors import jobkit
    try:
        return sources.run_collector(argv[0], argv[1:])
    except (KeyError, ValueError, OSError) as exc:  # NoConsent is an OSError (PermissionError)
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


def sources_command(argv: list[str]) -> int:
    from jobkit import sources

    sys.path.insert(0, str(ROOT))  # collectors import jobkit
    if argv[:1] == ["list"] and len(argv) == 1:
        print(json.dumps(sources.listing(), ensure_ascii=False, indent=1))
        return 0
    if argv[:1] == ["check"]:
        ids = [a for a in argv[1:] if a != "--all"]
        if not ids and "--all" not in argv:
            from jobkit import onboarding  # by default: only the sources the person chose
            ids = onboarding.load_state(sources.cfg.home_dir()).get("sources") or []
        result = sources.check(ids or None)
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0 if all(r.get("ok") is not False for r in result.values()) else 1
    print("Usage: python run.py sources list | check [ID ... | --all]  (default: the chosen sources)",
          file=sys.stderr)
    return 2


def demo_command(argv: list[str]) -> int:
    from jobkit import demo

    return demo.main(argv)


def app_command(argv: list[str]) -> int:
    try:
        from jobkit.app import server
    except ImportError as exc:
        print(json.dumps({"error": "ImportError", "message": f"{exc}: pip install -r requirements.txt"},
                         ensure_ascii=False), file=sys.stderr)
        return 1
    return server.main(argv)


def venv_python() -> Path:
    # Same layout as jobkit.config.venv_python; kept here because tests point VENV elsewhere.
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def in_venv() -> bool:
    try:
        return Path(sys.prefix).resolve() == VENV.resolve()
    except OSError:
        return False


def setup(argv: list[str]) -> int:
    """Create .venv next to run.py and install requirements.txt into it."""
    import venv

    if argv not in ([], ["--no-install"]):
        print("Usage: python run.py setup [--no-install]", file=sys.stderr)
        return 2
    if sys.version_info[:2] < MIN_PYTHON:
        print(json.dumps({"ok": False, "message": f"нужен Python {'.'.join(map(str, MIN_PYTHON))}+"},
                         ensure_ascii=False))
        return 1
    created = False
    if not venv_python().exists():
        try:
            venv.create(VENV, with_pip=True)
        except Exception as exc:  # e.g. Debian/Ubuntu without the python3-venv package
            shutil.rmtree(VENV, ignore_errors=True)  # no half-made .venv: the next try starts clean
            print(json.dumps({"ok": False, "message": f"не удалось создать .venv: {exc}. На Debian/Ubuntu: "
                              "sudo apt install python3-venv"}, ensure_ascii=False))
            return 1
        created = True
    elif subprocess.run([str(venv_python()), "-m", "pip", "--version"], capture_output=True).returncode != 0:
        print(json.dumps({"ok": False, "message": ".venv повреждён (нет pip): удалите папку .venv и снова "
                          "выполните python run.py setup"}, ensure_ascii=False))
        return 1
    installed = False
    if not argv:
        res = subprocess.run([str(venv_python()), "-m", "pip", "install", "-q", "-r", str(ROOT / "requirements.txt")],
                             cwd=ROOT)
        if res.returncode != 0:
            print(json.dumps({"ok": False, "message": "pip install не прошёл, см. вывод выше"}, ensure_ascii=False))
            return 1
        installed = True
    print(json.dumps({"ok": True, "venv": str(VENV), "created": created, "installed": installed,
                      "next": "откройте ИИ-агента в этой папке; он начнёт с `python run.py next`"},
                     ensure_ascii=False, indent=2))
    return 0


def migrate_command(argv: list[str]) -> int:
    from jobkit import migrate

    try:
        result = migrate.migrate()
    except ImportError as exc:
        print(json.dumps({"error": "ImportError", "message": f"{exc}: сначала python run.py setup"},
                         ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def hirify_command(action: str):
    def run(argv: list[str]) -> int:
        from jobkit import hirify

        try:
            result = {"enable": hirify.enable, "disable": hirify.disable, "status": hirify.status}[action]()
        except (OSError, ValueError) as exc:
            print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False),
                  file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("enabled", True) and result.get("safe", True) else 1
    return run


COMMANDS = {"setup": setup, "migrate": migrate_command, "enable-hirify": hirify_command("enable"),
            "disable-hirify": hirify_command("disable"), "hirify-status": hirify_command("status"),
            "doctor": doctor, "validate-profile": validate_profile, "next": next_command,
            "onboarding": onboarding_command, "collect": collect_command, "sources": sources_command,
            "app": app_command, "demo": demo_command}
WAVE_COMMANDS = {"init", "relayout", "sync", "status", "statuses", "reserve-return", "prepare", "dedup",
                 "merge", "drop", "select", "validate", "write", "finish", "backup", "candidates",
                 "batch-draft"}
NEEDS_DEPS = WAVE_COMMANDS | {"app", "migrate", "demo"}


def run_in_venv_if_needed(argv: list[str]) -> int | None:
    """Commands that need openpyxl: if this Python lacks it but .venv exists, rerun there.

    So `python run.py prepare` works from any shell after `python run.py setup`."""
    if importlib.util.find_spec("openpyxl") is not None or in_venv() or not venv_python().exists():
        return None
    try:
        return subprocess.call([str(venv_python()), str(Path(__file__).resolve()), *argv[1:]])
    except OSError as exc:
        print(json.dumps({"error": "OSError", "message": f".venv не запускается ({exc}): удалите папку .venv "
                          "и выполните python run.py setup"}, ensure_ascii=False), file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # Ctrl+C in `app`: the child stops by itself
        return 130


def main(argv: list[str]) -> int:
    # Console output must be UTF-8 on every OS (Windows consoles default to a legacy code page).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    command = argv[1] if len(argv) > 1 else ""
    if command in NEEDS_DEPS:
        code = run_in_venv_if_needed(argv)
        if code is not None:
            return code
    if command in COMMANDS:
        return COMMANDS[command](argv[2:])
    if command in WAVE_COMMANDS:
        return wave_command(argv[1:])
    # Usage errors go to stderr; __doc__ is None under python -OO.
    print((__doc__ or "Usage: python run.py doctor").strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
