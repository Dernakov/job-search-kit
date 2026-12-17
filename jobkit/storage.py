"""Files around the workbook: state.json, work/*.json, lock checks, backups."""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

class WorkbookLocked(Exception):
    """vacancies.xlsx is open in Excel (or a stale ~$ lock file is left)."""


class WorkbookBusy(WorkbookLocked):
    """Another process of ours (the app or a CLI command) is writing the workbook right now."""


class Paths:
    """All file locations in one place. Everything lives in the user's home folder
    (me/ or $JSK_HOME), which is never committed; tests point it at a temp folder."""

    def __init__(self, home: Path | str, config: dict | None = None):
        # `config` is accepted for call-site compatibility; locations no longer depend on it.
        home = Path(home)
        self.home = home
        self.workbook = home / "vacancies.xlsx"
        self.state = home / "state.json"
        self.work = home / "work"
        self.candidates = self.work / "candidates.json"
        self.wave = self.work / "wave.json"
        self.batch = self.work / "batch.json"
        self.backups = home / "backups"
        self.profile = home / "profile.json"
        self.facts = home / "facts.md"  # confirmed facts about the user: the source of truth for letters
        self.resumes = home / "resumes"  # approved resumes (*.md), also allowed as a source of facts
        self.texts = home / "texts"  # full vacancy texts, one file per vacancy
        self.journal = home / "pending.jsonl"  # app clicks not yet written to the workbook

    @property
    def owner_lock_files(self) -> list[Path]:
        """Files an office program creates next to an open workbook: Excel and LibreOffice."""
        return [self.workbook.with_name("~$" + self.workbook.name),
                self.workbook.with_name(".~lock." + self.workbook.name + "#")]

    @property
    def lock_file(self) -> Path:
        """The owner lock file that exists now (Excel's ~$ file if none)."""
        return next((f for f in self.owner_lock_files if f.exists()), self.owner_lock_files[0])

    @property
    def write_lock_file(self) -> Path:
        """Our own inter-process lock (the app and CLI commands), not Excel's ~$ file."""
        return self.workbook.with_name(self.workbook.name + ".lock")


# ---------------------------------------------------------------- json

def read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except ValueError as exc:  # broken JSON or not UTF-8: say which file and what to do
        raise ValueError(f"{path} повреждён ({exc.__class__.__name__}): восстановите его из backups/ "
                         f"или удалите, если это рабочий файл волны") from exc


def write_json(path: Path, data) -> None:
    """Write via a temp file so a crash never leaves half a JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, default=str)
    os.replace(tmp, path)


def default_state() -> dict:
    return {"next_id": 1, "wave": 0, "rates": {}, "rates_date": None, "queue": [], "skipped": []}


def load_state(paths: Paths) -> dict:
    state = default_state()
    state.update(read_json(paths.state, {}))
    return state


# ---------------------------------------------------------------- lock

def check_unlocked(paths: Paths) -> None:
    """Raise WorkbookLocked if Excel holds the workbook.

    Two signals: the ~$ owner file Excel creates next to an open workbook,
    and Windows refusing to open the file for writing.
    """
    if paths.lock_file.exists():
        raise WorkbookLocked(
            f"Найден {paths.lock_file.name}: закройте Excel или LibreOffice. Если программа закрыта, удалите этот файл.")
    if not paths.workbook.exists():
        return
    try:
        fd = os.open(paths.workbook, os.O_RDWR)
    except PermissionError as exc:
        raise WorkbookLocked(f"{paths.workbook.name} открыт в другой программе: закройте Excel.") from exc
    os.close(fd)


# ---------------------------------------------------------------- write lock between processes

# One lock per file per process: re-entrant for nested calls (do_status -> do_sync)
# and shared by threads, so the app's threads take turns. Each file has its own
# thread lock, so waiting for the journal never waits for a workbook save.
_thread_locks: dict[str, threading.RLock] = {}
_thread_locks_guard = threading.Lock()
_held: dict[str, list] = {}  # lock path -> [depth, open file]


def _try_os_lock(fh) -> bool:
    fh.seek(0)
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _os_unlock(fh) -> None:
    fh.seek(0)
    if sys.platform == "win32":
        import msvcrt
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


@contextmanager
def file_lock(lock_path: Path, busy_message: str, timeout: float = 30.0, poll: float = 0.1):
    """Exclusive lock between processes and threads on `lock_path`.

    The OS lock lives on an open file handle, so Windows releases it by itself
    when the process dies: a crashed process never leaves a stale lock behind.
    """
    deadline = time.monotonic() + timeout
    # One key per real file, however the path is spelled (relative, other case).
    key = os.path.normcase(str(lock_path.resolve()))
    with _thread_locks_guard:
        rlock = _thread_locks.setdefault(key, threading.RLock())
    if not rlock.acquire(timeout=timeout):
        raise WorkbookBusy(busy_message)
    try:
        entry = _held.get(key)
        if entry is None:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(lock_path, "a+b")
            try:
                while not _try_os_lock(fh):
                    if time.monotonic() >= deadline:
                        raise WorkbookBusy(busy_message)
                    time.sleep(poll)
            except BaseException:
                fh.close()
                raise
            entry = _held[key] = [0, fh]
        entry[0] += 1
        try:
            yield
        finally:
            entry[0] -= 1
            if entry[0] == 0:
                del _held[key]
                try:
                    _os_unlock(entry[1])
                finally:
                    entry[1].close()
    finally:
        rlock.release()


def workbook_lock(paths: Paths, timeout: float = 30.0, poll: float = 0.1):
    """Hold the workbook for a whole read-modify-save cycle."""
    return file_lock(paths.write_lock_file, "Таблицу сейчас записывает другая программа (приложение или волна), "
                     "повторите через минуту.", timeout, poll)


def journal_lock(paths: Paths, timeout: float = 10.0):
    """Short lock for appending to / compacting the app's click journal."""
    return file_lock(paths.journal.with_name(paths.journal.name + ".lock"),
                     "Журнал кликов занят, повторите.", timeout)


# ---------------------------------------------------------------- backups

def backup(paths: Paths, kind: str, keep: int) -> Path | None:
    """Copy the workbook and state.json together into backups/<kind>/<timestamp>/.

    Each kind rotates separately, so batch or relayout backups never push
    out the backup taken before the wave.
    """
    if kind not in {"wave", "batch", "relayout", "app", "migrate"}:
        raise ValueError(f"Unknown backup kind: {kind}")
    files = [p for p in (paths.workbook, paths.state) if p.exists()]
    if not files:
        return None
    root = paths.backups / kind
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    root.mkdir(parents=True, exist_ok=True)
    # The Windows clock is coarse: two backups in a row can get the same stamp. Add a counter then;
    # the counter keeps the names in time order for the rotation below.
    for n in range(1000):
        target = root / (stamp if n == 0 else f"{stamp}-{n:03d}")
        try:
            target.mkdir()
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError(f"cannot create a backup folder in {root}")
    for f in files:
        shutil.copy2(f, target / f.name)
    folders = sorted(p for p in root.iterdir() if p.is_dir())
    for old in folders[:-keep]:
        shutil.rmtree(old)
    return target
