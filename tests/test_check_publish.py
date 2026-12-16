"""Tests for tools/check_publish.py on throwaway git repositories.

Suspicious values (tokens, paths, e-mails) are glued from parts at runtime,
so this file itself stays clean for the real pre-publication check.
"""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "check_publish.py"
PERSONAL = "Zyxwvut Qwertyson"  # fictional "personal" string planted by the tests
TOKEN = "gh" + "p_" + "A" * 36  # fake GitHub token

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def git(repo: Path, *args: str, name: str = "Test") -> None:
    subprocess.run(
        ["git", "-c", f"user.name={name}", "-c", "user.email=test@example.com", *args],
        cwd=repo, check=True, capture_output=True,
    )


def commit_all(repo: Path, msg: str = "c", name: str = "Test") -> None:
    git(repo, "add", "-A", name=name)
    git(repo, "commit", "-q", "-m", msg, name=name)


def run_check(repo: Path, *extra: str, blocklist: Path | None = None) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(SCRIPT), "--root", str(repo), *extra]
    cmd += ["--blocklist", str(blocklist)] if blocklist else ["--no-blocklist"]
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q")
    (r / ".gitignore").write_text("/me/\n", encoding="utf-8")
    (r / "README.md").write_text("# demo\n", encoding="utf-8")
    commit_all(r, "init")
    return r


@pytest.fixture
def blocklist(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.txt"
    p.write_text("# comment\n\n" + PERSONAL.lower() + "\n", encoding="utf-8")
    return p


def test_clean_repo_passes(repo, blocklist):
    res = run_check(repo, blocklist=blocklist)
    assert res.returncode == 0, res.stdout


def test_blocklist_is_required(repo):
    res = subprocess.run([sys.executable, str(SCRIPT), "--root", str(repo)],
                         capture_output=True, text=True, encoding="utf-8",
                         env={k: v for k, v in __import__("os").environ.items() if k != "JSK_BLOCKLIST"})
    assert res.returncode == 2


def test_no_blocklist_is_flagged_in_summary(repo):
    res = run_check(repo)
    assert res.returncode == 0 and "blocklist NOT checked" in res.stdout


def test_blocklist_string_in_file_is_found_and_masked(repo, blocklist):
    (repo / "notes.md").write_text(f"Автор: {PERSONAL}\n", encoding="utf-8")
    res = run_check(repo, blocklist=blocklist)
    assert res.returncode == 1
    assert "notes.md:1: blocklist" in res.stdout
    assert PERSONAL.lower() not in res.stdout.lower()  # the report must not repeat the leak


def test_blocklist_with_bom_works_for_first_entry(repo, tmp_path):
    bl = tmp_path / "bom.txt"
    bl.write_text(PERSONAL + "\n", encoding="utf-8-sig")
    (repo / "notes.md").write_text(PERSONAL + "\n", encoding="utf-8")
    assert run_check(repo, blocklist=bl).returncode == 1


def test_string_only_in_history_is_found_with_commit(repo, blocklist):
    f = repo / "old.md"
    f.write_text(PERSONAL + "\n", encoding="utf-8")
    commit_all(repo, "add")
    f.unlink()
    commit_all(repo, "remove")
    res = run_check(repo, blocklist=blocklist)
    assert res.returncode == 1
    assert "history:" in res.stdout and ":old.md: blocklist" in res.stdout
    assert run_check(repo, "--no-history", blocklist=blocklist).returncode == 0


def test_author_identity_in_history_is_checked(repo, blocklist):
    (repo / "a.txt").write_text("x\n", encoding="utf-8")
    commit_all(repo, "x", name=PERSONAL)
    assert run_check(repo, blocklist=blocklist).returncode == 1


def test_forbidden_files(repo):
    (repo / "data.XLSX").write_bytes(b"PK\x03\x04")
    res = run_check(repo)
    assert res.returncode == 1 and "forbidden file: personal file type" in res.stdout


def test_ignored_me_folder_is_fine_but_forced_add_is_not(repo):
    (repo / "me").mkdir()
    (repo / "me" / "profile.json").write_text("{}", encoding="utf-8")
    assert run_check(repo).returncode == 0  # ignored, would not be published
    git(repo, "add", "-f", "me/profile.json")
    res = run_check(repo)
    assert res.returncode == 1 and "personal folder me/" in res.stdout
    assert "profile.json" not in res.stdout  # sensitive paths are masked


def test_non_ascii_me_file_in_history_is_found(repo):
    (repo / "me").mkdir()
    (repo / "me" / "Резюме.txt").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-f", "me/Резюме.txt")
    git(repo, "commit", "-q", "-m", "oops")
    git(repo, "rm", "-q", "--cached", "me/Резюме.txt")
    git(repo, "commit", "-q", "-m", "fix")
    res = run_check(repo)
    assert res.returncode == 1 and "history:" in res.stdout and "personal folder me/" in res.stdout


def test_file_name_is_checked_against_blocklist(repo, blocklist):
    (repo / "Zyxwvut_Qwertyson_CV.md").write_text("cv\n", encoding="utf-8")
    bl = blocklist.parent / "names.txt"
    bl.write_text("zyxwvut\n", encoding="utf-8")
    res = run_check(repo, blocklist=bl)
    assert res.returncode == 1 and "file name: blocklist" in res.stdout
    assert "Qwertyson" not in res.stdout


def test_utf16_file_is_scanned(repo):
    (repo / "out.txt").write_bytes(("token " + TOKEN + "\n").encode("utf-16"))
    res = run_check(repo, "--no-history")
    assert res.returncode == 1 and "secret: github token" in res.stdout


def test_token_inside_binary_file_is_found(repo):
    (repo / "pic.png").write_bytes(b"\x89PNG\x00\x00\x01" + TOKEN.encode() + b"\x00\xff")
    res = run_check(repo, "--no-history")
    assert res.returncode == 1 and "secret: github token" in res.stdout


def test_root_may_be_a_subfolder(repo):
    (repo / "sub").mkdir()
    (repo / "sub" / "keep.txt").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-f", ".")
    (repo / "me").mkdir()
    (repo / "me" / "p.json").write_text("{}", encoding="utf-8")
    git(repo, "add", "-f", "me/p.json")
    res = run_check(repo / "sub")
    assert res.returncode == 1 and "personal folder me/" in res.stdout


@pytest.mark.parametrize("planted, kind", [
    (TOKEN, "secret: github token"),
    ("-----BEGIN " + "PRIVATE KEY-----", "secret: private key"),
    ("password = " + "'" + "hunter2hunter2" + "'", "secret: hard-coded secret"),
    ("C:" + "\\Users\\" + "someone\\file.txt", "local path"),
    ("/ho" + "me/someone", "local path"),
    ("see D:" + "\\work\\notes", "local path"),
    ("someone" + "@" + "mail.test", "e-mail"),
    ("anyone" + "@" + "anthropic.com", "e-mail"),
])
def test_secrets_paths_emails(repo, planted, kind):
    (repo / "x.txt").write_text(planted + "\n", encoding="utf-8")
    res = run_check(repo, "--no-history")
    assert res.returncode == 1 and kind in res.stdout


@pytest.mark.parametrize("text", [
    "user" + "@" + "example.com",
    "Co-Authored-By: Claude <noreply" + "@" + "anthropic.com>",
    "see https://example.com/page",
])
def test_allowed_text(repo, text):
    (repo / "x.txt").write_text(text + "\n", encoding="utf-8")
    assert run_check(repo, "--no-history").returncode == 0


def test_not_a_repo(tmp_path):
    res = run_check(tmp_path)
    assert res.returncode == 2


def test_png_metadata_is_scanned_but_pixels_are_not(repo):
    import struct
    import zlib

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    # Pixel data that happens to look like a path and an e-mail must not count...
    pixels = zlib.compress(b"x" * 100) + b"D:" + b"\\zz " + b"ab" + b"@cd.ef"
    clean = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", b"\0" * 13) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    (repo / "shot.png").write_bytes(clean)
    assert run_check(repo, "--no-history").returncode == 0
    # ...while a token hidden in the metadata does.
    leaky = clean.replace(chunk(b"IEND", b""), chunk(b"tEXt", b"Comment\0" + TOKEN.encode()) + chunk(b"IEND", b""))
    (repo / "shot.png").write_bytes(leaky)
    res = run_check(repo, "--no-history")
    assert res.returncode == 1 and "secret: github token" in res.stdout


def test_png_in_history_is_read_like_in_the_tree(repo):
    # Pixels that look like a path pass in the history too; a token in the metadata of an old version is found.
    import zlib
    clean = _png((b"IDAT", zlib.compress(b"x" * 100) + b"r:" + b"/e " + b"ab" + b"@cd.ef"))
    (repo / "shot.png").write_bytes(_png((b"tEXt", b"Comment\0" + TOKEN.encode())))
    commit_all(repo, "leaky")
    (repo / "shot.png").write_bytes(clean)
    commit_all(repo, "clean")
    res = run_check(repo)
    assert res.returncode == 1 and "history:" in res.stdout and "secret: github token" in res.stdout
    assert "local path" not in res.stdout and "e-mail" not in res.stdout


def test_png_pixels_in_history_are_not_flagged(repo):
    import zlib
    (repo / "shot.png").write_bytes(_png((b"IDAT", zlib.compress(b"x" * 100) + b"r:" + b"/e " + b"ab" + b"@cd.ef")))
    commit_all(repo, "shot")
    assert run_check(repo).returncode == 0


def _png(*chunks):
    import struct
    import zlib

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", b"\0" * 13) + b"".join(chunk(k, b) for k, b in chunks) + \
        chunk(b"IEND", b"")


@pytest.mark.parametrize("make", [
    lambda: _png((b"eXIf", b"Exif\0\0" + TOKEN.encode())),                       # EXIF block
    lambda: _png((b"iTXt", b"Comment\0\x01\0en\0\0" + __import__("zlib").compress(TOKEN.encode()))),  # compressed iTXt
    lambda: _png((b"zTXt", b"Comment\0\0" + __import__("zlib").compress(TOKEN.encode()))),             # compressed zTXt
    lambda: _png((b"prIv", TOKEN.encode())),                                      # a private chunk
    lambda: _png()[:-12] + b"\x00\x00\xff\xffjunk " + TOKEN.encode(),             # bad length, no IEND
])
def test_png_metadata_of_any_kind_is_scanned(repo, make):
    (repo / "shot.png").write_bytes(make())
    res = run_check(repo, "--no-history")
    assert res.returncode == 1 and "secret: github token" in res.stdout
