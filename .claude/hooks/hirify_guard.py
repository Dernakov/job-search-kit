"""PreToolUse guard for the Hirify MCP server.

Blocks every Hirify action that could act on the user's behalf (apply, reply,
profile edits, hiding, feeds, webhooks, feedback). Works as an allowlist:
anything not explicitly listed as read-only is blocked, so new tools or
capabilities added by Hirify later are blocked by default.

Protocol: Claude Code passes the tool call as JSON on stdin.
Exit code 0 lets the call through; exit code 2 blocks it and the stderr
message is shown to the model. Any other exit code would let the call
through, so every unexpected error is converted into a block (fail closed).
"""

import json
import sys

# Resident MCP tools that only read data (or spend a read/reveal allowance).
# Their input schemas were checked on 2026-12-11: ids, filters, paging only.
# Hirify Plus is required for MCP access (see docs/research.md).
# hirify_apply is intentionally absent.
ALLOWED_TOOLS = {
    "hirify_playbook_read",
    "hirify_me",
    "hirify_discover_capabilities",
    "hirify_list_feeds",
    "hirify_feed_vacancies",
    "hirify_search_vacancies",
    "hirify_read_vacancy",
    "hirify_reveal_contact",
    "hirify_list_profiles",
    "hirify_read_profile",
    "hirify_invoke_capability",  # further checked by capability_id below
}

# Capabilities reachable through hirify_invoke_capability that change nothing
# on the user's account. Compared exactly (no trimming or case folding), so the
# checked value is the same string the server receives.
ALLOWED_CAPABILITIES = {
    "setup.status",
    "filters.guide",
    "filters.preview",
    "applications.guidance",
    "applications.list",
    "applications.read",
    "applications.messages",
    "vacancies.read_original",
    "tracker.stages",
    "tracker.stats",
    "hidden.list",
    "webhooks.list",
    "webhooks.deliveries",
}

BLOCK_HINT = "Applying and other write actions are done by the user manually."


class Blocked(Exception):
    """Raised to stop the tool call with a message for the model."""


def is_hirify_tool(tool_name: str) -> bool:
    # Covers any server name that contains "hirify": mcp__hirify__*,
    # mcp__claude_ai_Hirify__*, mcp__plugin_x_hirify__* and so on.
    lowered = tool_name.lower()
    return lowered.startswith("mcp__") and "hirify" in lowered


def check(payload: object) -> None:
    if not isinstance(payload, dict):
        raise Blocked("Tool call is not a JSON object.")

    tool_name = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if not isinstance(tool_name, str):
        raise Blocked("Tool name is missing or not a string.")
    if tool_input is None:
        tool_input = {}
    if not isinstance(tool_input, dict):
        raise Blocked("Tool input is not a JSON object.")

    if not is_hirify_tool(tool_name):
        return  # not a Hirify tool, not our business

    # The tool's own name is the part after the last "__" separator.
    short_name = tool_name.rsplit("__", 1)[-1]
    if short_name not in ALLOWED_TOOLS:
        raise Blocked(f"Tool '{short_name}' is not in the read-only allowlist. {BLOCK_HINT}")

    if short_name == "hirify_invoke_capability":
        capability = tool_input.get("capability_id")
        if not isinstance(capability, str):
            raise Blocked(f"capability_id is missing or not a string. {BLOCK_HINT}")
        if capability not in ALLOWED_CAPABILITIES:
            raise Blocked(f"Capability '{capability}' is not in the read-only allowlist. {BLOCK_HINT}")


def main() -> int:
    try:
        check(json.load(sys.stdin))
    except Blocked as exc:
        print(f"hirify_guard: blocked. {exc}", file=sys.stderr)
        return 2
    except BaseException as exc:  # fail closed on any unexpected error
        print(f"hirify_guard: blocked, guard error: {type(exc).__name__}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
