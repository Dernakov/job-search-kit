"""Documentation must not point to files that do not exist (paths in `backticks` in *.md)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATH_RE = re.compile(r"`((?:docs|templates|sources|config|jobkit|tools|\.claude)/[^`\s*<>]+?)`")
DOCS = [p for p in ROOT.rglob("*.md")
        if not any(part in {".venv", "me", "tests", "sandbox-demo"} or part.startswith("sandbox") for part in p.parts)
        and p.name not in {"PLAN.md", "BRIEF.md"}]
# Machine-local files: created on the user's computer, never in the repository.
LOCAL_ONLY = {".claude/settings.local.json"}


def test_paths_in_docs_exist():
    missing = []
    for doc in DOCS:
        for m in PATH_RE.finditer(doc.read_text(encoding="utf-8")):
            rel = m.group(1).rstrip("/.,:;")
            if rel not in LOCAL_ONLY and not (ROOT / rel).exists():
                missing.append(f"{doc.relative_to(ROOT).as_posix()}: {rel}")
    assert missing == []


def test_agents_md_mentions_every_playbook_and_agent_doc():
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    for doc in list((ROOT / "docs" / "playbook").glob("*.md")) + list((ROOT / "docs" / "agents").glob("*.md")):
        assert doc.relative_to(ROOT).as_posix() in agents, doc.name
