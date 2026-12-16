"""Connect the optional Hirify source (needs Hirify Plus) safely, for Claude Code.

    python run.py enable-hirify     add the read-only guard hook, test it, then add the MCP server
    python run.py disable-hirify    remove the MCP server (the guard hook stays: it never hurts)
    python run.py hirify-status     what is connected and whether the guard works

The guard (.claude/hooks/hirify_guard.py) blocks applying and every other write action.
Order matters: the hook is written to .claude/settings.local.json (machine-specific: it holds
the absolute path of this Python), then tested, and only after the test passes is the MCP
server added to .mcp.json. Two layers make a broken hook block instead of letting calls through:
`"onFailure": "block"` (Claude Code v2.1.295+, see docs/research.md) and `|| exit 2` in the
command itself (works in older versions too). Other agents (Codex, Antigravity...) have no such
hook: there Hirify is not supported.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import config as cfg

SERVER_NAME = "hirify"
SERVER = {"type": "http", "url": "https://api.hirify.me/api/mcp"}
# Claude Code matchers are JavaScript regexps without inline flags: spell the case variants.
MATCHER = "mcp__.*[Hh][Ii][Rr][Ii][Ff][Yy].*"
GUARD_REL = ".claude/hooks/hirify_guard.py"
TEST_CASES = [
    ({"tool_name": "mcp__hirify__hirify_apply", "tool_input": {"slug": "x"}}, 2),
    ({"tool_name": "mcp__hirify__hirify_invoke_capability",
      "tool_input": {"capability_id": "applications.reply"}}, 2),
    ({"tool_name": "mcp__hirify__hirify_read_vacancy", "tool_input": {"vacancy_id": 1}}, 0),
]


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def hook_command(python: str = sys.executable) -> str:
    # $CLAUDE_PROJECT_DIR is expanded by Claude Code's shell; -I ignores the user's site and env.
    # "|| exit 2": if the interpreter is gone (moved, reinstalled), the call is blocked, not allowed.
    return f'"{Path(python).as_posix()}" -I "$CLAUDE_PROJECT_DIR/{GUARD_REL}" || exit 2'


def _is_ours(entry: dict) -> bool:
    return isinstance(entry, dict) and any(
        GUARD_REL in str(h.get("command", "")) for h in entry.get("hooks", []) if isinstance(h, dict))


def _our_commands(settings: dict) -> list[str]:
    return [h["command"] for e in settings.get("hooks", {}).get("PreToolUse", []) if _is_ours(e)
            for h in e["hooks"] if GUARD_REL in str(h.get("command", ""))]


def find_shell() -> str | None:
    """The POSIX shell Claude Code runs hooks with: sh/bash; on Windows, Git Bash (not WSL's bash)."""
    if os.name == "nt":
        # Claude Code itself uses this variable to find Git Bash on Windows.
        configured = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH")
        if configured and Path(configured).is_file():
            return configured
        git = shutil.which("git")
        if git:
            # git.exe may sit in cmd/, bin/, mingw64/bin/ or ucrt64/bin/ of the Git folder: walk up.
            for base in list(Path(git).parents)[:3]:
                for candidate in (base / "bin" / "bash.exe", base / "usr" / "bin" / "bash.exe"):
                    if candidate.is_file():
                        return str(candidate)
        return None
    return shutil.which("sh") or shutil.which("bash")


def self_test(root: Path, command: str) -> list[str]:
    """Run the hook command exactly as Claude Code does: through the shell, with CLAUDE_PROJECT_DIR set.
    A forbidden call must end with exit 2, an allowed one with 0."""
    shell = find_shell()
    if shell is None:
        return ["не найден sh/bash (на Windows — Git Bash): хук нельзя проверить, Hirify не подключаю"]
    env = {**os.environ, "CLAUDE_PROJECT_DIR": Path(root).resolve().as_posix()}
    problems = []
    for payload, expected in TEST_CASES:
        try:
            res = subprocess.run([shell, "-c", command], input=json.dumps(payload), capture_output=True,
                                 text=True, timeout=60, env=env)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return [f"хук не запустился: {exc}"]
        if res.returncode != expected:
            problems.append(f"{payload['tool_name']}: код {res.returncode}, нужен {expected}")
    return problems


def enable(root: Path = cfg.ROOT, python: str = sys.executable) -> dict:
    local = root / ".claude" / "settings.local.json"
    settings = _read(local)
    hooks = settings.setdefault("hooks", {})
    pre = [e for e in hooks.get("PreToolUse", []) if not _is_ours(e)]
    command = hook_command(python)
    pre.append({"matcher": MATCHER, "hooks": [{"type": "command", "command": command, "onFailure": "block"}]})
    hooks["PreToolUse"] = pre
    deny = settings.setdefault("permissions", {}).setdefault("deny", [])
    for rule in ("mcp__hirify__hirify_apply", "mcp__claude_ai_Hirify__hirify_apply"):
        if rule not in deny:
            deny.append(rule)
    _write(local, settings)

    problems = self_test(root, command)
    if problems:
        return {"enabled": False, "problems": problems,
                "message": "Hirify НЕ подключён: сторож не прошёл проверку."}
    mcp_path = root / ".mcp.json"
    mcp = _read(mcp_path)
    servers = mcp.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(".mcp.json: mcpServers is not an object")
    servers[SERVER_NAME] = SERVER
    _write(mcp_path, mcp)
    return {"enabled": True, "settings": str(local), "mcp": str(mcp_path),
            "next": "Перезапустите Claude Code и войдите в Hirify, когда он попросит (нужен Hirify Plus)."}


def disable(root: Path = cfg.ROOT) -> dict:
    """Remove the server from .mcp.json. The guard hook stays on purpose: Hirify may also be connected
    elsewhere (a claude.ai connector, `claude mcp add` for the user), and the hook protects those too."""
    mcp_path = root / ".mcp.json"
    mcp = _read(mcp_path)
    servers = mcp.get("mcpServers", {})
    removed = isinstance(servers, dict) and servers.pop(SERVER_NAME, None) is not None
    if removed:
        _write(mcp_path, mcp)
    kept = bool(_our_commands(_read(root / ".claude" / "settings.local.json")))
    return {"server_removed": removed, "guard_hook_kept": kept,
            "note": "Если Hirify подключён ещё и через claude.ai или `claude mcp add`, отключите его там же."}


def status(root: Path = cfg.ROOT) -> dict:
    mcp = _read(root / ".mcp.json")
    servers = mcp.get("mcpServers", {})
    server = isinstance(servers, dict) and SERVER_NAME in servers
    commands = _our_commands(_read(root / ".claude" / "settings.local.json"))
    # Test the command that is really written in the settings, with its own interpreter path.
    test = self_test(root, commands[0]) if commands else None
    return {"server": server, "guard_hook": bool(commands), "self_test": test,
            "safe": not server or (bool(commands) and not test)}
