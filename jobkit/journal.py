"""Click journal of the app: clicks are appended here at once, written to the workbook in batches.

Each line is one JSON event with a unique `event_id`. The journal is append-only:
undo is a new event pointing at another one, never a deleted line. An event is
"done" when it is in the «История» sheet (status changes), was cancelled by an
undo before being written, or was rejected as a conflict. Done lines are removed
only under the journal lock, after the workbook is saved.

Event kinds:
    status  {id, key, from, to}       change a status if it still is `from`
    undo    {target}                  cancel or revert a status event
    reason  {target, reason}          why a vacancy was skipped (goes to history)
    note    {id, text}                replace the row's notes
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import date, datetime
from pathlib import Path

from . import storage
from . import tool as vt
from .storage import Paths

KINDS = {"status", "undo", "reason", "note"}
BACKUP_EVERY_S = 600  # app backups: before the first write after start, then at most every 10 minutes
_last_backup: dict[str, float] = {}


def new_event(kind: str, **fields) -> dict:
    if kind not in KINDS:
        raise ValueError(f"Unknown event kind {kind!r}")
    return {"event_id": uuid.uuid4().hex, "kind": kind, "time": datetime.now().replace(microsecond=0).isoformat(),
            **fields}


def append(paths: Paths, event: dict) -> None:
    """Add one event; it is on disk (fsync) before the click gets its answer."""
    # ASCII-only JSON: no U+2028/U+0085 inside a line that a reader could take for a line break.
    line = json.dumps(event, ensure_ascii=True)
    with storage.journal_lock(paths):
        paths.journal.parent.mkdir(parents=True, exist_ok=True)
        prefix = ""
        if paths.journal.exists() and paths.journal.stat().st_size:
            with open(paths.journal, "rb") as f:
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":  # a crash cut the last line: do not glue to it
                    prefix = "\n"
        with open(paths.journal, "a", encoding="utf-8", newline="\n") as f:
            f.write(prefix + line + "\n")
            f.flush()
            os.fsync(f.fileno())


def read(paths: Paths) -> list[dict]:
    """All events in order. A broken line (e.g. a crash mid-write) is skipped, not fatal."""
    if not paths.journal.exists():
        return []
    with storage.journal_lock(paths):
        lines = paths.journal.read_text(encoding="utf-8").split("\n")
    out = []
    for line in lines:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict) and ev.get("kind") in KINDS and ev.get("event_id"):
            out.append(ev)
    return out


def compact(paths: Paths, done: set[str]) -> None:
    """Drop done events. Lines appended meanwhile are kept (re-read under the lock)."""
    if not done or not paths.journal.exists():
        return
    with storage.journal_lock(paths):
        lines = paths.journal.read_text(encoding="utf-8").split("\n")
        keep = []
        for line in lines:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict) and ev.get("event_id") not in done:
                keep.append(line)
        tmp = paths.journal.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(line + "\n" for line in keep))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, paths.journal)


def _status(value) -> str:
    value = value.strip() if isinstance(value, str) else value
    return value or "Новая"


def _locate(wb, config: dict) -> dict:
    """Row number -> (sheet, row index)."""
    found = {}
    for title in config["sheets"].values():
        ws = wb[title]
        for r in range(2, ws.max_row + 1):
            row_id = ws.cell(row=r, column=vt.COLUMN_INDEX["id"]).value
            if row_id is not None and row_id not in found:
                found[row_id] = (ws, r)
    return found


def _maybe_backup(paths: Paths, config: dict) -> None:
    key = str(paths.workbook)
    now = datetime.now().timestamp()
    if now - _last_backup.get(key, 0) >= BACKUP_EVERY_S:
        storage.backup(paths, "app", config["limits"].get("backups_keep_app", 10))
        _last_backup[key] = now


def apply_pending(paths: Paths, config: dict, today: date | None = None) -> dict:
    """Write all pending events to the workbook in one save. Safe to call from any process."""
    report = {"applied": [], "conflicts": [], "cancelled": [], "already": []}
    if not paths.journal.exists():
        return report
    with storage.workbook_lock(paths):
        events = read(paths)
        if not events:
            return report
        wb = vt.open_workbook(paths, config)
        history = vt.read_history(wb)
        applied = {h["event_id"] for h in history}
        by_hist = {h["event_id"]: h for h in history}
        rows = _locate(wb, config)
        undone = {e.get("target") for e in events if e["kind"] == "undo"}
        status_events = {e["event_id"]: e for e in events if e["kind"] == "status"}
        new_hist: dict[str, dict] = {}
        done: set[str] = set()
        notes_changed = False

        def key_of(row_id):
            loc = rows.get(row_id)
            return loc[0].cell(row=loc[1], column=vt.COLUMN_INDEX["key"]).value if loc else ""

        for ev in events:
            eid, kind = ev["event_id"], ev["kind"]
            if eid in applied:
                done.add(eid)
                continue
            if kind == "status":
                if eid in undone:  # undone before it was written: neither is applied
                    done.add(eid)
                    report["cancelled"].append(eid)
                    continue
                loc = rows.get(ev.get("id"))
                if loc is None:
                    done.add(eid)
                    report["conflicts"].append({**ev, "current": None, "reason": "строка не найдена"})
                    continue
                ws, r = loc
                current = _status(ws.cell(row=r, column=vt.COLUMN_INDEX["status"]).value)
                if current == ev.get("to"):
                    done.add(eid)
                    report["already"].append(eid)
                    continue
                if current != _status(ev.get("from")):
                    done.add(eid)
                    report["conflicts"].append({**ev, "current": current, "reason": "статус уже изменён"})
                    continue
                vt.write_row(ws, r, {"status": ev["to"]})
                new_hist[eid] = vt.make_event({"id": ev["id"], "key": key_of(ev["id"])}, current, ev["to"], "app",
                                              event_id=eid)
                done.add(eid)
                report["applied"].append(eid)
            elif kind == "undo":
                target = ev.get("target")
                done.add(eid)
                if target in status_events and target not in applied:
                    continue  # cancelled together with its target above
                old = by_hist.get(target)
                if not old:  # the click was rejected earlier (its conflict is shown): nothing to revert
                    continue
                loc = rows.get(old["id"])
                if loc is None:
                    continue
                ws, r = loc
                current = _status(ws.cell(row=r, column=vt.COLUMN_INDEX["status"]).value)
                back = _status(old["from"])
                if current != old["to"]:
                    report["conflicts"].append({**ev, "current": current, "reason": "статус уже изменён"})
                    continue
                vt.write_row(ws, r, {"status": back})
                new_hist[eid] = vt.make_event({"id": old["id"], "key": old["key"]}, current, back, "app", "отмена",
                                              event_id=eid)
                report["applied"].append(eid)
            elif kind == "reason":
                target = ev.get("target")
                done.add(eid)
                if target in new_hist:
                    new_hist[target]["note"] = str(ev.get("reason") or "")
                elif target in by_hist and target not in undone:
                    h = by_hist[target]
                    new_hist[eid] = vt.make_event({"id": h["id"], "key": h["key"]}, h["to"], h["to"], "reason",
                                                  str(ev.get("reason") or ""), event_id=eid)
            elif kind == "note":
                done.add(eid)
                loc = rows.get(ev.get("id"))
                if loc is not None:
                    ws, r = loc
                    vt.write_row(ws, r, {"notes": str(ev.get("text") or "")})
                    notes_changed = True
                    report["applied"].append(eid)

        if new_hist or notes_changed:
            _maybe_backup(paths, config)
            vt.do_sync(paths, config, today, wb, force_save=True, events=list(new_hist.values()))
        compact(paths, done)
    return report


def overlay(paths: Paths, rows: list[dict], history: list[dict]) -> tuple[list[dict], int]:
    """Rows as the user sees them: pending clicks already applied (flag `pending`).

    Returns new row dicts and the number of pending events. Conflicts are left to
    the writer; here a click whose `from` no longer matches is simply not shown.
    """
    events = read(paths)
    applied = {h["event_id"] for h in history}
    by_hist = {h["event_id"]: h for h in history}
    undone = {e.get("target") for e in events if e["kind"] == "undo"}
    by_id = {r.get("id"): dict(r) for r in rows}
    pending = 0
    for ev in events:
        if ev["event_id"] in applied:
            continue
        pending += 1
        if ev["kind"] == "status" and ev["event_id"] not in undone:
            row = by_id.get(ev.get("id"))
            if row is not None and _status(row.get("status")) == _status(ev.get("from")):
                row["status"], row["pending"] = ev["to"], True
        elif ev["kind"] == "undo" and ev.get("target") in by_hist:
            old = by_hist[ev["target"]]
            row = by_id.get(old["id"])
            if row is not None and _status(row.get("status")) == old["to"]:
                row["status"], row["pending"] = _status(old["from"]), True
        elif ev["kind"] == "note":
            row = by_id.get(ev.get("id"))
            if row is not None:
                row["notes"], row["pending"] = str(ev.get("text") or ""), True
    return list(by_id.values()), pending
