"""Hirify guard (read-only allowlist) and its safe connection with a self-test."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from jobkit import hirify

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / ".claude" / "hooks" / "hirify_guard.py"


def call(stdin: str) -> int:
    return subprocess.run([sys.executable, "-I", str(GUARD)], input=stdin, capture_output=True, text=True).returncode


def tool(name, tool_input=None) -> str:
    return json.dumps({"tool_name": name, "tool_input": tool_input})


@pytest.mark.parametrize("stdin, expected", [
    (tool("mcp__hirify__hirify_apply", {"slug": "x"}), 2),
    (tool("mcp__hirify__hirify_invoke_capability", {"capability_id": "applications.reply"}), 2),
    (tool("mcp__hirify__hirify_invoke_capability", {"capability_id": "profiles.update"}), 2),
    (tool("mcp__hirify__hirify_invoke_capability", {"capability_id": " filters.preview"}), 2),
    (tool("mcp__hirify__hirify_invoke_capability", {}), 2),
    (tool("mcp__hirify__hirify_invoke_capability", {"capability_id": ["filters.preview"]}), 2),
    (tool("mcp__hirify__hirify_new_write_tool", {}), 2),
    (tool("mcp__claude_ai_Hirify__hirify_apply", {}), 2),
    (json.dumps({"tool_name": 5, "tool_input": {}}), 2),
    (tool("mcp__hirify__hirify_read_vacancy", "x"), 2),
    ("[1, 2]", 2),
    ("garbage", 2),
    (tool("mcp__hirify__hirify_invoke_capability", {"capability_id": "filters.preview"}), 0),
    (tool("mcp__hirify__hirify_reveal_contact", {"vacancy_id": 1}), 0),
    (tool("mcp__claude_ai_Hirify__hirify_read_vacancy", {"vacancy_id": 1}), 0),
    (tool("mcp__hirify__hirify_me", None), 0),
    (tool("Bash", {"command": "ls"}), 0),
])
def test_guard(stdin, expected):
    assert call(stdin) == expected


@pytest.fixture
def repo(tmp_path):
    """A throwaway copy of the parts enable-hirify touches."""
    (tmp_path / ".claude" / "hooks").mkdir(parents=True)
    shutil.copy2(GUARD, tmp_path / hirify.GUARD_REL)
    return tmp_path


def test_enable_writes_hook_then_server_and_disable_removes(repo):
    (repo / ".claude" / "settings.local.json").write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}}),
                                                          encoding="utf-8")
    result = hirify.enable(repo)
    assert result["enabled"] is True
    local = json.loads((repo / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert local["permissions"]["allow"] == ["Bash(ls)"]  # the user's own settings are kept
    hook = local["hooks"]["PreToolUse"][0]
    assert hook["matcher"] == hirify.MATCHER
    assert hook["hooks"][0]["onFailure"] == "block"
    assert "mcp__hirify__hirify_apply" in local["permissions"]["deny"]
    mcp = json.loads((repo / ".mcp.json").read_text(encoding="utf-8"))
    assert mcp["mcpServers"]["hirify"]["url"].startswith("https://")
    assert hirify.status(repo) == {"server": True, "guard_hook": True, "safe": True, "self_test": []}
    assert hook["hooks"][0]["command"].endswith("|| exit 2")

    hirify.enable(repo)  # running twice does not duplicate the hook
    local = json.loads((repo / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert len(local["hooks"]["PreToolUse"]) == 1

    result = hirify.disable(repo)
    assert result["server_removed"] is True and result["guard_hook_kept"] is True  # the guard stays
    assert hirify.status(repo)["server"] is False


def test_server_is_not_added_when_the_guard_fails(repo):
    (repo / hirify.GUARD_REL).write_text("import sys\nsys.exit(0)\n", encoding="utf-8")  # lets everything through
    result = hirify.enable(repo)
    assert result["enabled"] is False and result["problems"]
    assert not (repo / ".mcp.json").exists()


def test_moved_interpreter_is_caught_by_status(repo):
    assert hirify.enable(repo)["enabled"] is True
    local = repo / ".claude" / "settings.local.json"
    settings = json.loads(local.read_text(encoding="utf-8"))
    settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = hirify.hook_command(str(repo / "gone" / "python"))
    local.write_text(json.dumps(settings), encoding="utf-8")
    st = hirify.status(repo)
    assert st["server"] and st["safe"] is False and st["self_test"]


def test_broken_interpreter_still_blocks_thanks_to_exit_2(repo):
    shell = hirify.find_shell()
    if shell is None:
        pytest.skip("no POSIX shell")
    command = hirify.hook_command(str(repo / "gone" / "python"))
    env = {**__import__("os").environ, "CLAUDE_PROJECT_DIR": repo.as_posix()}
    res = subprocess.run([shell, "-c", command], input="{}", capture_output=True, text=True, env=env)
    assert res.returncode == 2


def test_tracked_settings_deny_apply_and_browser_clicks():
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    deny = settings["permissions"]["deny"]
    assert "mcp__hirify__hirify_apply" in deny and "Bash(orca click *)" in deny
    assert "Write(.claude/hooks/**)" in deny
