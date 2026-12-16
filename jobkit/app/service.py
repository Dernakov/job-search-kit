"""Read model and actions for the app, on top of vacancies_tool and the click journal."""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from datetime import date, datetime
from pathlib import Path

from .. import journal
from .. import storage
from .. import tool as vt
from .links import LINK_NAMES, extra_links
from ..storage import Paths

PAGE_SIZE = 200
NOTE_MAX = 5000
ROWS_WARN = 4000
# Status buttons per tab: the app offers only what makes sense at that stage.
STAGE_ACTIONS = {
    "new": ["Откликнулся", "В резерв", "Пропустил", "Не актуально"],  # last: closed before applying
    "applied": ["Общение", "Интервью", "Отказ", "Не актуально"],
    # "Общение": the employer replied (form, questions in chat) but no real interview yet;
    # these rows need the user's attention, so they get their own tab.
    "talk": ["Интервью", "Отказ", "Не актуально", "Откликнулся"],
    "interview": ["Оффер", "Отказ"],
    "reserve": ["Откликнулся", "Новая", "Закрыта"],
    "rejected": ["Новая"],
    "archive": ["Новая"],
}
SUMMARY_FIELDS = ("id", "status", "score", "verdict", "company", "title", "salary", "format_location", "priority",
                  "source", "notes", "published", "wave", "pending")


def _link_name(key: str, row: dict) -> str:
    # The "Hirify / TG" column holds both: name the link by the row's source.
    if key == "link_hirify" and (row.get("source") == "telegram" or "t.me/" in str(row.get(key))):
        return "Telegram"
    return LINK_NAMES[key]


def _links(row: dict) -> list[dict]:
    """Platform links of a row (hh, Хабр, ...), only safe http(s) URLs."""
    return [{"name": _link_name(k, row), "url": row[k]} for k in LINK_NAMES
            if row.get(k) and vt.is_safe_url(str(row[k]))]


class Service:
    def __init__(self, paths: Paths, config: dict):
        self.paths, self.config = paths, config
        self._cache_stamp = None
        self._cache = None
        self._cache_guard = threading.Lock()
        self.own_versions: deque[str] = deque(maxlen=20)  # versions from our own writes: no "new data" banner
        self.conflicts: deque[dict] = deque(maxlen=50)
        self.write_error: str | None = None  # e.g. "close Excel"; cleared after a good write

    # ------------------------------------------------------------ reading

    def version(self) -> str:
        stamp = vt._file_stamp(self.paths.workbook)
        return f"{stamp[0]}-{stamp[1]}" if stamp else "none"

    def _snapshot(self) -> tuple[dict, list[dict]]:
        """Sheets and history, re-read only when the file changed."""
        stamp = vt._file_stamp(self.paths.workbook)
        with self._cache_guard:
            if stamp != self._cache_stamp or self._cache is None:
                from openpyxl import load_workbook
                # Cache only data read while the file stayed the same: a writer may replace it mid-read.
                for attempt in range(6):
                    before = vt._file_stamp(self.paths.workbook)
                    try:
                        wb = load_workbook(self.paths.workbook)  # reading does not need any lock
                    except PermissionError:
                        if attempt == 5:
                            raise
                        time.sleep(0.2)
                        continue
                    data = (vt.all_rows(wb, self.config), vt.read_history(wb))
                    if vt._file_stamp(self.paths.workbook) == before:
                        self._cache, self._cache_stamp = data, before
                        break
                else:
                    return data  # file keeps changing: serve this read, do not cache it
            return self._cache

    def rows(self, snapshot=None) -> tuple[list[dict], int]:
        sheets, history = snapshot or self._snapshot()
        flat = [r for rows in sheets.values() for r in rows]
        rows, pending = journal.overlay(self.paths, flat, history)
        for r in rows:
            r["sheet"] = vt.target_sheet(r.get("status"), self.config) or "new"
        return rows, pending

    def state(self) -> dict:
        from . import analytics
        snap = self._snapshot()
        rows, pending = self.rows(snap)
        history = snap[1]
        counts = {code: 0 for code in self.config["sheets"]}
        for r in rows:
            counts[r["sheet"]] = counts.get(r["sheet"], 0) + 1
        today = date.today()
        applied_today = sum(1 for d in analytics.applications(history + self._pending_history(history)).values()
                            if d == today)
        version = self.version()
        warnings = []
        biggest = max(counts.values()) if counts else 0
        if biggest >= ROWS_WARN:
            warnings.append(f"На одном листе {biggest} строк из 5000: пора выносить архив в отдельный файл.")
        if self.paths.lock_file.exists():
            warnings.append(f"Найден {self.paths.lock_file}: если Excel закрыт, удалите этот файл.")
        return {"version": version, "own_version": version in self.own_versions, "counts": counts,
                "pending": pending, "applied_today": applied_today, "conflicts": list(self.conflicts)[-20:],
                "write_error": self.write_error, "warnings": warnings,
                "sheets": self.config["sheets"], "actions": STAGE_ACTIONS,
                # Human names for role codes (profile "role_names") and for source ids (source.json "name").
                "role_names": self.config.get("role_names") or {},
                "source_names": self.source_names,
                # Role filter buttons: the user's role codes from the profile, by priority.
                "roles": sorted(self.config["priority"]["role"], key=lambda r: (self.config["priority"]["role"][r], r))}

    @property
    def source_names(self) -> dict:
        """id -> human name from source.json; read once (the app asks for the state every few seconds)."""
        if getattr(self, "_source_names", None) is None:
            from .. import sources
            try:
                self._source_names = {sid: str(m.get("name") or sid)
                                      for sid, m in sources.manifests(self.paths.home).items()}
            except OSError:
                self._source_names = {}
        return self._source_names

    def _pending_history(self, history: list[dict]) -> list[dict]:
        """Clicks not written yet, shaped like history rows (for today's counter)."""
        applied = {h["event_id"] for h in history}
        by_hist = {h["event_id"]: h for h in history}
        events = journal.read(self.paths)
        undone = {e.get("target") for e in events if e["kind"] == "undo"}
        now = datetime.now()
        out = []
        for ev in events:
            if ev["event_id"] in applied:
                continue
            if ev["kind"] == "status" and ev["event_id"] not in undone:
                out.append({"time": now, "id": ev.get("id"), "from": ev.get("from"), "to": ev.get("to"), "note": ""})
            elif ev["kind"] == "undo" and ev.get("target") in by_hist:
                old = by_hist[ev["target"]]
                out.append({"time": now, "id": old["id"], "from": old["to"], "to": old["from"] or "Новая",
                            "note": "отмена"})
        return out

    def dismiss_conflicts(self) -> dict:
        self.conflicts.clear()
        return {"ok": True}

    def vacancies(self, sheet: str, q: str = "", sort: str = "score", role: str = "", min_score: float | None = None,
                  source: str = "", limit: int = PAGE_SIZE, offset: int = 0) -> dict:
        if sheet not in self.config["sheets"]:
            raise ValueError(f"Unknown sheet {sheet!r}")
        rows, _ = self.rows()
        items = [r for r in rows if r["sheet"] == sheet]
        if q:
            needle = q.lower()
            items = [r for r in items if needle in " ".join(str(r.get(k) or "") for k in
                                                           ("company", "title", "notes", "pros", "cons")).lower()]
        if role:
            # The priority label looks like "2-ACC-удалёнка"; role codes are Latin capitals without "-".
            items = [r for r in items if f"-{role.upper()}-" in f"{r.get('priority') or ''}-"]
        if min_score is not None:
            items = [r for r in items if isinstance(r.get("score"), (int, float)) and r["score"] >= min_score]
        if source:
            items = [r for r in items if (r.get("source") or "") == source]
        if sort == "date":
            items.sort(key=lambda r: (str(r.get("published") or ""), r.get("id") or 0), reverse=True)
        elif sort == "company":
            items.sort(key=lambda r: str(r.get("company") or "").lower())
        else:
            items.sort(key=vt.score_sort_key)
        limit = max(1, min(int(limit), PAGE_SIZE))
        offset = max(0, int(offset))
        page = items[offset:offset + limit]
        return {"total": len(items), "offset": offset,
                "items": [{k: _json(r.get(k)) for k in SUMMARY_FIELDS} | {"warn": bool(r.get("notes")), "links": _links(r)}
                          for r in page]}

    def vacancy(self, row_id: int) -> dict:
        rows, _ = self.rows()
        row = next((r for r in rows if r.get("id") == row_id), None)
        if row is None:
            raise KeyError(f"Row № {row_id} not found")
        _, history = self._snapshot()
        links = _links(row)
        text = None
        path = vt.text_path(self.paths, row.get("key") or "")
        if path is not None and path.is_file():
            text = path.read_text(encoding="utf-8")
        out = {k: _json(v) for k, v in row.items() if not k.startswith("link_") and k != "key"}
        out.update({"links": links, "extra_links": extra_links(row), "text": text,
                    "history": [{k: _json(h[k]) for k in ("time", "from", "to", "source", "note")}
                                for h in history if h["id"] == row_id]})
        return out

    def analytics(self, period: str = "30") -> dict:
        from . import analytics
        if period not in analytics.PERIODS:
            raise ValueError(f"Unknown period {period!r}")
        snap = self._snapshot()
        rows, _ = self.rows(snap)
        return analytics.compute(rows, snap[1], self.config, period)

    # ------------------------------------------------------------ actions (journal only, instant)

    def set_status(self, row_id: int, from_status: str, to_status: str) -> dict:
        if to_status not in self.config["statuses"]:
            raise ValueError(f"Unknown status {to_status!r}")
        rows, _ = self.rows()
        row = next((r for r in rows if r.get("id") == row_id), None)
        if row is None:
            raise KeyError(f"Row № {row_id} not found")
        ev = journal.new_event("status", id=row_id, key=str(row.get("key") or "").split(" ")[0],
                               **{"from": from_status or "Новая", "to": to_status})
        journal.append(self.paths, ev)
        return {"event_id": ev["event_id"]}

    def undo(self, event_id: str) -> dict:
        if not re.fullmatch(r"[0-9a-f]{32}", str(event_id)):
            raise ValueError("bad event_id")
        ev = journal.new_event("undo", target=str(event_id))
        journal.append(self.paths, ev)
        return {"event_id": ev["event_id"]}

    def reason(self, event_id: str, reason: str) -> dict:
        if not re.fullmatch(r"[0-9a-f]{32}", str(event_id)):
            raise ValueError("bad event_id")
        ev = journal.new_event("reason", target=str(event_id), reason=str(reason)[:200])
        journal.append(self.paths, ev)
        return {"event_id": ev["event_id"]}

    def note(self, row_id: int, text: str) -> dict:
        if len(text) > NOTE_MAX:
            raise ValueError(f"Заметка длиннее {NOTE_MAX} символов")
        rows, _ = self.rows()
        if not any(r.get("id") == row_id for r in rows):
            raise KeyError(f"Row № {row_id} not found")
        ev = journal.new_event("note", id=row_id, text=text)
        journal.append(self.paths, ev)
        return {"event_id": ev["event_id"]}

    # ------------------------------------------------------------ background writer

    def flush(self) -> dict:
        """Write pending clicks. Errors are kept for the UI instead of raised."""
        for attempt in range(3):
            try:
                report = journal.apply_pending(self.paths, self.config)
                break
            except storage.WorkbookBusy:
                return {"busy": True}
            except storage.WorkbookLocked as exc:
                # Excel, or a reader holding the file for a moment: retry before alarming the user.
                if attempt == 2 or self.paths.lock_file.exists():
                    self.write_error = str(exc)
                    return {"error": str(exc)}
                time.sleep(0.3)
            except vt.WorkbookChanged:
                return {"retry": True}
        self.write_error = None
        if report["applied"]:
            self.own_versions.append(self.version())
        self.conflicts.extend(report["conflicts"])
        return report


def _json(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value
