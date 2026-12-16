"""Pre-publication check: make sure nothing personal or secret goes to the public repository.

What it scans:
  * every file git would publish (tracked + untracked but not ignored): names and contents,
    including binary files (their readable strings, e.g. image metadata);
  * the whole git history: file names, diffs (merges included), commit messages,
    author and committer names and e-mails; tags and branch names (skip all of it with --no-history).

What it looks for:
  * forbidden files: the personal folder me/, spreadsheets, PDFs, Word files, local agent settings;
  * strings from a local blocklist (names, contacts, employers...). The blocklist lives OUTSIDE
    the repository and is passed with --blocklist or the JSK_BLOCKLIST environment variable.
    Running without it requires the explicit flag --no-blocklist;
  * secrets: API tokens, private keys, hard-coded passwords;
  * absolute local paths (home folders, drive-letter paths) and e-mail addresses.

Exit code: 0 = clean, 1 = findings, 2 = usage or git error.
Matched values and sensitive file names are masked in the output so the report does not leak them.
"""
from __future__ import annotations

import argparse
import os
import re
import struct
import subprocess
import sys
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path

FORBIDDEN_DIRS = ("me",)
FORBIDDEN_SUFFIXES = (".xlsx", ".xlsm", ".pdf", ".doc", ".docx")
FORBIDDEN_NAMES = (".mcp.json", "settings.local.json", "no-user-profile")

SECRET_PATTERNS = {
    "github token": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}"),
    "api key (sk-)": re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}"),
    "google api key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),
    "aws key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "telegram bot token": re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "private key": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "hard-coded secret": re.compile(
        r"(?i)\b(?:password|passwd|secret|token|api[_-]?key)\b\s*[:=]\s*[\"'][^\"'\s]{8,}[\"']"
    ),
}
# Absolute paths that reveal a local machine or a user name.
PATH_PATTERNS = (
    re.compile(r"/(?:home|Users)/[A-Za-z0-9._-]+"),
    # Any path that starts with a drive letter and a slash; the lookbehind skips URLs like https://
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\[A-Za-z0-9_.-]"),
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:/[A-Za-z0-9_.-]"),
)
EMAIL_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)\b")
# Placeholder domains and service addresses that are fine to publish.
ALLOWED_EMAIL_DOMAINS = ("example.com", "example.org", "example.net", "users.noreply.github.com")
ALLOWED_EMAILS = ("noreply@anthropic.com",)

MAX_FILE_BYTES = 50_000_000
GIT_TIMEOUT = 300


@dataclass
class Finding:
    where: str
    kind: str
    sample: str = ""


def mask(value: str) -> str:
    """Show only the first two characters, so the report does not repeat the leak."""
    value = value.strip()
    return value[:2] + "***" if len(value) > 2 else "***"


def load_blocklist(path: str) -> list[str]:
    entries = []
    # utf-8-sig: Notepad and other editors may add a BOM, which would break the first entry.
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            entries.append(line.casefold())
    return entries


class GitError(Exception):
    pass


def git(root: Path, *args: str) -> str:
    try:
        res = subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            cwd=root, capture_output=True, timeout=GIT_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(str(exc)) from exc
    if res.returncode != 0:
        raise GitError(res.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return res.stdout.decode("utf-8", "replace")


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


PIXEL_CHUNKS = {b"IHDR", b"PLTE", b"IDAT", b"IEND"}  # the picture itself: compressed noise for the checks
MAX_INFLATE = 1_000_000


def _strings(blob: bytes) -> str:
    """Readable strings of a binary blob in common encodings (UTF-8, UTF-16 at both alignments)."""
    return "\n".join((blob.decode("utf-8", "ignore"), blob.decode("utf-16-le", "ignore"),
                      blob[1:].decode("utf-16-le", "ignore")))


def _inflate(blob: bytes) -> bytes:
    try:
        return zlib.decompressobj().decompress(blob, MAX_INFLATE)
    except zlib.error:
        return b""


def png_text(data: bytes) -> str:
    """Everything a PNG carries besides the picture: tEXt/zTXt/iTXt, eXIf (EXIF: author, GPS, paths),
    private chunks, data after IEND. Compressed text is inflated. A broken or truncated file makes
    the rest of it scanned as a whole, so nothing can hide behind a bad chunk length."""
    out, pos = [], len(PNG_SIGNATURE)
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        if pos + 12 + length > len(data):
            break  # bad length: scan the remainder below
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IEND":
            break
        if kind in PIXEL_CHUNKS:
            continue
        out.append(_strings(body))
        if kind == b"zTXt":
            out.append(_strings(_inflate(body.partition(b"\0")[2][1:])))
        elif kind == b"iTXt":
            # keyword \0 compression-flag compression-method language \0 translated-keyword \0 text
            keyword, _, rest = body.partition(b"\0")
            if len(rest) >= 2 and rest[0] == 1:
                text = rest[2:].split(b"\0", 2)[-1]
                out.append(_strings(_inflate(text)))
    out.append(_strings(data[pos:]))  # after IEND, or everything left in a broken file
    return "\n".join(out)


def decode(data: bytes) -> tuple[str, bool]:
    """Return (text, is_binary). UTF-16 text (e.g. PowerShell output) is decoded, not skipped."""
    if data.startswith(PNG_SIGNATURE):
        return png_text(data), True
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace"), False
    head = data[:8192]
    if b"\0" not in head:
        return data.decode("utf-8", "replace"), False
    # UTF-16 without BOM: about half of the bytes are zero, all at odd or all at even positions.
    if head[1::2].count(0) > len(head) // 4 and head[0::2].count(0) == 0:
        return data.decode("utf-16-le", "replace"), False
    if head[0::2].count(0) > len(head) // 4 and head[1::2].count(0) == 0:
        return data.decode("utf-16-be", "replace"), False
    # Real binary (image, archive...): extract readable strings in common encodings.
    # UTF-16 strings may start at an even or an odd offset, so decode both alignments.
    parts = [data.decode("utf-8", "ignore"), data.decode("utf-16-le", "ignore"), data[1:].decode("utf-16-le", "ignore")]
    return "\n".join(parts), True


def is_email_allowed(address: str, domain: str) -> bool:
    if address.lower() in ALLOWED_EMAILS:
        return True
    domain = domain.lower()
    return any(domain == d or domain.endswith("." + d) for d in ALLOWED_EMAIL_DOMAINS)


def scan_line(line: str, blocklist: list[str]) -> list[tuple[str, str]]:
    """Return (kind, sample) pairs for one line of text."""
    hits = []
    folded = line.casefold()
    for entry in blocklist:
        if entry in folded:
            hits.append(("blocklist", mask(entry)))
    for kind, pattern in SECRET_PATTERNS.items():
        for m in pattern.finditer(line):
            hits.append((f"secret: {kind}", mask(m.group(0))))
    for pattern in PATH_PATTERNS:
        for m in pattern.finditer(line):
            hits.append(("local path", mask(m.group(0))))
    for m in EMAIL_PATTERN.finditer(line):
        if not is_email_allowed(m.group(0), m.group(1)):
            hits.append(("e-mail", mask(m.group(0))))
    return hits


def check_path(path: str) -> str | None:
    """Reason why a file must never be published, or None. Case-insensitive (Windows, macOS)."""
    parts = path.replace("\\", "/").lower().split("/")
    if parts and parts[0] in FORBIDDEN_DIRS:
        return "personal folder me/"
    if parts[-1].endswith(FORBIDDEN_SUFFIXES):
        return "personal file type"
    if parts[-1] in FORBIDDEN_NAMES:
        return "local settings file"
    return None


class Report:
    """Collects findings; file names that are themselves sensitive are shown masked."""

    def __init__(self, blocklist: list[str]):
        self.blocklist = blocklist
        self.findings: list[Finding] = []

    def display(self, path: str) -> str:
        if check_path(path) or scan_line(path, self.blocklist):
            return f"<masked path {mask(path)}>"
        return path

    def check_name(self, path: str, prefix: str = "") -> None:
        shown = prefix + self.display(path)
        reason = check_path(path)
        if reason:
            self.findings.append(Finding(shown, f"forbidden file: {reason}"))
        for kind, sample in scan_line(path, self.blocklist):
            self.findings.append(Finding(shown, f"file name: {kind}", sample))

    def check_text(self, text: str, where: str) -> None:
        for lineno, line in enumerate(text.splitlines(), 1):
            for kind, sample in scan_line(line, self.blocklist):
                self.findings.append(Finding(f"{where}:{lineno}", kind, sample))


def scan_tree(root: Path, report: Report) -> None:
    out = git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    for rel in sorted({p for p in out.split("\0") if p}):
        report.check_name(rel)
        if check_path(rel):
            continue
        full = root / rel
        if not full.is_file():
            continue
        if full.stat().st_size > MAX_FILE_BYTES:
            report.findings.append(Finding(report.display(rel), "not scanned: file too large, check it manually"))
            continue
        text, _ = decode(full.read_bytes())
        report.check_text(text, report.display(rel))


def scan_history(root: Path, report: Report) -> None:
    try:
        git(root, "rev-parse", "--verify", "-q", "HEAD")
    except GitError:
        return  # no commits yet
    # File names that were ever committed (-z: no quoting of non-ASCII names).
    names = git(root, "log", "--all", "-m", "--name-only", "--format=", "-z")
    for rel in sorted({p.strip("\n") for p in names.split("\0") if p.strip("\n")}):
        report.check_name(rel, prefix="history:")
    # Diffs, messages and identities, read line by line to keep memory low.
    cmd = ["git", "-c", "core.quotepath=false", "log", "--all", "-p", "-m", "--text", "--no-textconv",
           "--format=commit %H%nauthor %an <%ae>%ncommitter %cn <%ce>%n%B"]
    commit, path, skip = "?", "", False
    # stderr goes to a temp file (not a pipe), so a chatty git cannot block while we read stdout.
    with tempfile.TemporaryFile() as err, \
            subprocess.Popen(cmd, cwd=root, stdout=subprocess.PIPE, stderr=err) as proc:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("commit ") and len(line) >= 47:
                commit, path, skip = line[7:14], "", False
                continue
            if line.startswith("diff --git "):
                path = line.rsplit(" b/", 1)[-1]
                # Compressed pixels may look like a path or an e-mail by chance: PNG files from the
                # history are read below the same way as in the tree (metadata only).
                skip = path.lower().endswith(".png")
                continue
            if skip:
                continue
            hits = scan_line(line, report.blocklist)
            if hits:  # build the location only when needed: display() is not free
                where = f"history:{commit}:" + (report.display(path) if path else "message")
                report.findings += [Finding(where, kind, sample) for kind, sample in hits]
        try:
            code = proc.wait(timeout=GIT_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            raise GitError("git log timed out") from exc
        if code != 0:
            # A failed or interrupted git must not end with a false "OK".
            err.seek(0)
            raise GitError(err.read().decode("utf-8", "replace").strip() or f"git log exited with {code}")
    scan_history_pngs(root, report)
    # Tags and branches: names, tagger identity and tag messages.
    refs = git(root, "for-each-ref",
               "--format=%(refname)%0a%(taggername) %(taggeremail)%0a%(contents)")
    report.check_text(refs, "refs")


def scan_history_pngs(root: Path, report: Report) -> None:
    """Every PNG version that was ever committed: metadata, text chunks and data after IEND."""
    for entry in git(root, "rev-list", "--all", "--objects").splitlines():
        blob, _, path = entry.partition(" ")
        if not path.lower().endswith(".png"):
            continue
        try:
            data = subprocess.run(["git", "cat-file", "blob", blob], cwd=root, capture_output=True,
                                  timeout=GIT_TIMEOUT, check=True).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            raise GitError(f"cannot read {path} from the history: {exc}") from exc
        text, _ = decode(data)  # not a real PNG inside: scanned as any other file
        for line in text.splitlines():
            for kind, sample in scan_line(line, report.blocklist):
                report.findings.append(Finding(f"history:{blob[:7]}:{report.display(path)}", kind, sample))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the repository for personal data and secrets before publishing.")
    parser.add_argument("--root", default=".", help="any folder inside the repository (default: current folder)")
    parser.add_argument("--blocklist", default=os.environ.get("JSK_BLOCKLIST") or None,
                        help="local file with personal strings, one per line (default: $JSK_BLOCKLIST)")
    parser.add_argument("--no-blocklist", action="store_true",
                        help="run without a blocklist (e.g. in CI); personal strings are then NOT checked")
    parser.add_argument("--no-history", action="store_true", help="scan only the files, not the git history")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if not args.blocklist and not args.no_blocklist:
        print("error: no blocklist given; pass --blocklist FILE, set JSK_BLOCKLIST, or use --no-blocklist",
              file=sys.stderr)
        return 2
    try:
        root = Path(git(Path(args.root).resolve(), "rev-parse", "--show-toplevel").strip())
    except GitError as exc:
        print(f"error: git failed in {args.root}: {exc}", file=sys.stderr)
        return 2
    try:
        blocklist = load_blocklist(args.blocklist) if args.blocklist else []
    except OSError as exc:
        print(f"error: cannot read blocklist: {exc}", file=sys.stderr)
        return 2

    report = Report(blocklist)
    try:
        scan_tree(root, report)
        if not args.no_history:
            scan_history(root, report)
    except GitError as exc:
        print(f"error: git failed: {exc}", file=sys.stderr)
        return 2

    suffix = "" if blocklist else " (blocklist NOT checked)"
    if not report.findings:
        print("OK: nothing personal or secret found" + suffix)
        return 0
    for f in report.findings:
        print(f"{f.where}: {f.kind}" + (f" [{f.sample}]" if f.sample else ""))
    print(f"FAILED: {len(report.findings)} finding(s)" + suffix)
    return 1


if __name__ == "__main__":
    sys.exit(main())
