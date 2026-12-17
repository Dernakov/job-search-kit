"""Tool for the vacancies workbook (vacancies.xlsx) and the wave workflow.

Commands (python run.py <command> --help for details):
    init                 create an empty vacancies.xlsx
    relayout             rewrite all sheets in the current column order (after
                         changing COLUMNS)
    sync                 move rows between sheets by their status
    status ID STATUS     set a row's status, then sync (without arguments: a summary of the workbook)
    statuses FILE        set many statuses from a summary ("Откликнулся: 1, 2"), then sync
    reserve-return       bring "Резерв" rows back to "Новые" (--min-score, --role, --ids)
    prepare              start a wave (or report the unfinished one)
    candidates build|score  raw search files -> work/candidates.json; coarse scores from a text file
    dedup                move work/candidates.json into the queue
    merge KEEP OTHER     merge two queued candidates (same vacancy, two sites)
    drop KEY             remove a queued candidate (e.g. duplicate of a table row)
    select               pick the next vacancies for deep reading
    batch-draft          next selected vacancies -> work/batch.json with the mechanical fields filled
    validate             check work/batch.json without writing
    write                write work/batch.json into the workbook
    finish               close the wave and print a summary
    backup KIND          copy workbook + state.json (KIND = wave | batch | app)

Run through the single entry point: python run.py <command>.
All files live in the user's home folder (me/ or $JSK_HOME); settings come from
config/defaults.json with me/profile.json on top (see jobkit/config.py).
All commands print JSON for the assistant.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import zipfile
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.formatting.formatting import ConditionalFormattingList
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet

from . import config as cfg
from . import rules
from . import storage
from .storage import Paths, WorkbookBusy, WorkbookLocked

# Version of the workbook layout, stored on the hidden "_meta" sheet. Migrations (run.py migrate)
# compare it with this number when the layout changes.
WORKBOOK_SCHEMA_VERSION = 1
META_SHEET = "_meta"
CBR_URL = "https://www.cbr.ru/scripts/XML_daily.asp"

# How many rows get the status dropdown and the red-row rule. Plenty for a
# job search; rules on empty rows cost nothing. Writing past it is an error.
MAX_ROWS = 5000

# Excel limits: a cell holds up to 32767 characters, a hyperlink up to ~2079,
# a list validation formula up to 255.
MAX_TEXT = 32000
MAX_URL = 2000
MAX_LIST_FORMULA = 255
DATE_FORMAT = "DD.MM.YYYY"


@dataclass(frozen=True)
class Column:
    key: str          # stable internal name, used in code and wave.json
    title: str        # header shown in Excel
    width: int        # column width in characters
    kind: str = "text"  # text | number | link | status | date
    hidden: bool = False
    wrap: bool = False  # wrap long text inside the cell


# Column order of every sheet. All sheets share one schema so a row can move
# between sheets unchanged. Status comes right after № and date so the
# dropdown is visible without scrolling. Changing the order here needs a
# one-time `relayout` of the existing workbook.
COLUMNS: list[Column] = [
    Column("id", "№", 6, "number"),
    Column("published", "Дата", 11, "date"),
    Column("status", "Статус", 14, "status"),
    Column("wave", "Волна", 7, "number"),
    Column("priority", "Приоритет", 16, wrap=True),
    Column("company", "Компания", 22, wrap=True),
    Column("title", "Должность", 30, wrap=True),
    Column("score", "Оценка", 8, "number"),
    Column("verdict", "Вердикт", 18, wrap=True),
    Column("notes", "Заметки", 25, wrap=True),
    Column("salary", "Зарплата", 18, wrap=True),
    Column("format_location", "Формат и локация", 22, wrap=True),
    Column("pros", "Плюсы", 40, wrap=True),
    Column("cons", "Минусы / чего не хватает", 40, wrap=True),
    Column("source", "Источник", 10),
    Column("link_hh", "hh", 6, "link"),
    Column("link_habr", "Хабр", 6, "link"),
    Column("link_linkedin", "LinkedIn", 9, "link"),
    Column("link_hirify", "Hirify / TG", 10, "link"),
    Column("link_other", "Другие", 9, "link"),  # sources without their own column (getmatch, trudvsem, ...)
    Column("resume", "Резюме для отклика", 20, wrap=True),
    Column("recruiter", "Контакт рекрутера", 22, wrap=True),
    Column("how_to_apply", "Как просят откликаться", 25, wrap=True),
    Column("cover_letter", "Сопроводительное", 60, wrap=True),
    Column("outcome", "Итог", 25, wrap=True),
    Column("salary_top", "Зарплата верх", 10, "number", hidden=True),  # net, in the user's currency; analytics
    Column("key", "Ключ", 20, hidden=True),
]

COLUMN_INDEX = {c.key: i + 1 for i, c in enumerate(COLUMNS)}  # 1-based

# Sheets where the "Итог" (outcome) column is shown; elsewhere it is hidden.
OUTCOME_SHEETS = {"rejected", "archive"}

HEADER_FILL = PatternFill("solid", fgColor="DDEBF7")
RED_FILL = PatternFill("solid", fgColor="F8CBAD")
LINK_FONT = Font(color="0563C1", underline="single")


def load_config(home: Path | None = None, profile: dict | None = None) -> dict:
    """Defaults + the user's profile (or `profile` passed directly, e.g. in tests)."""
    config = cfg.merged_config(home, profile)
    validate_config(config)
    return config


def validate_config(config: dict) -> None:
    """Catch settings typos early instead of producing a broken workbook.

    Checks of the profile itself (schema, floor vs target, letter channels) run in config.merged_config.
    """
    sheets = config["sheets"]
    for status, sheet_code in config["statuses"].items():
        if sheet_code not in sheets:
            raise ValueError(f"Status {status!r} points to unknown sheet {sheet_code!r}")
        if "," in status or '"' in status:
            raise ValueError(f"Status {status!r} must not contain commas or quotes")
    if len(status_list_formula(config)) > MAX_LIST_FORMULA:
        raise ValueError("Status list is too long for an Excel dropdown (255 chars)")


def status_list_formula(config: dict) -> str:
    return '"' + ",".join(config["statuses"].keys()) + '"'


def col_letter(key: str) -> str:
    return get_column_letter(COLUMN_INDEX[key])


# ================================================================ layout and cells

def apply_layout(ws: Worksheet, sheet_code: str, config: dict) -> None:
    """Draw headers, widths, dropdown, red-row rule and freeze panes.

    Safe to call again on an existing sheet: openpyxl does not keep all
    formatting on load, so the layout is re-applied on every write.
    """
    for idx, col in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=idx, value=col.title)
        cell.font = Font(bold=True)
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        dim = ws.column_dimensions[get_column_letter(idx)]
        dim.width = col.width
        dim.hidden = col.hidden or (col.key == "outcome" and sheet_code not in OUTCOME_SHEETS)

    ws.freeze_panes = "D2"  # keep header row and the № / date / status columns visible
    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}1"

    # Status dropdown. Rebuilt from scratch so repeated calls do not stack rules.
    ws.data_validations.dataValidation = []
    dv = DataValidation(type="list", formula1=status_list_formula(config), allow_blank=True,
                        showErrorMessage=True, errorTitle="Статус",
                        error="Выберите статус из списка.")
    status_col = col_letter("status")
    dv.add(f"{status_col}2:{status_col}{MAX_ROWS}")
    ws.add_data_validation(dv)

    # Red rows for weak matches. A formula rule follows the rows when sorted.
    ws.conditional_formatting = ConditionalFormattingList()
    score_col = col_letter("score")
    last_col = get_column_letter(len(COLUMNS))
    threshold = config["score"]["red_below"]
    ws.conditional_formatting.add(
        f"A2:{last_col}{MAX_ROWS}",
        FormulaRule(formula=[f"AND(ISNUMBER(${score_col}2),${score_col}2<{threshold})"],
                    fill=RED_FILL, stopIfTrue=False),
    )


def sanitize_text(value: str) -> str:
    """Make foreign text safe for a cell: no control characters, Excel length limit."""
    value = ILLEGAL_CHARACTERS_RE.sub("", value)
    if len(value) > MAX_TEXT:
        value = value[:MAX_TEXT - 1] + "…"
    return value


def write_row(ws: Worksheet, row: int, values: dict) -> None:
    """Write one vacancy row. Unknown keys are an error to catch typos early.

    Text always goes in as a plain string, never as a formula: vacancy text is
    foreign data and may start with "=", "+", "-" or "@".
    """
    if not 2 <= row <= MAX_ROWS:
        raise ValueError(f"Row {row} is outside 2..{MAX_ROWS}; extend MAX_ROWS first.")
    unknown = set(values) - set(COLUMN_INDEX)
    if unknown:
        raise KeyError(f"Unknown column keys: {sorted(unknown)}")
    for col in COLUMNS:
        if col.key not in values:
            continue
        value = values[col.key]
        cell = ws.cell(row=row, column=COLUMN_INDEX[col.key])
        if col.kind == "link":
            set_link(cell, value)
            continue
        if isinstance(value, str):
            cell.value = sanitize_text(value)
            cell.data_type = "s"  # store as text even if it looks like a formula
        else:
            cell.value = value
        if col.kind == "date" and isinstance(value, (date, datetime)):
            cell.number_format = DATE_FORMAT
        cell.alignment = Alignment(vertical="top", wrap_text=col.wrap)


def is_safe_url(url: str) -> bool:
    """Only plain http(s) links with a host, no spaces or control characters."""
    if not isinstance(url, str) or len(url) > MAX_URL:
        return False
    if any(ch.isspace() or ord(ch) < 32 or ch == '"' for ch in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    # No "user:password@host": such a link can pretend to be another site.
    return parts.scheme.lower() in {"http", "https"} and bool(parts.netloc) and "@" not in parts.netloc


def set_link(cell, url: str | None) -> bool:
    """Make a short clickable link (the column title is the label).

    A bad link does not stop the row: it is written as plain text instead and
    the function returns False, so the caller can mention it.
    """
    cell.hyperlink = None
    cell.font = Font()
    if not url:
        cell.value = None
        return True
    if not is_safe_url(url):
        cell.value = sanitize_text(str(url))
        cell.data_type = "s"
        return False
    cell.value = COLUMNS[cell.column - 1].title.split(" ")[0]
    cell.hyperlink = url
    cell.font = LINK_FONT
    return True


def create_workbook(path: Path, config: dict) -> None:
    """Create an empty workbook with all sheets. Never overwrites a file."""
    if path.exists():
        raise FileExistsError(f"{path} already exists, not overwriting it.")
    wb = Workbook()
    wb.remove(wb.active)
    for code, title in config["sheets"].items():
        ws = wb.create_sheet(title)
        apply_layout(ws, code, config)
    write_meta(wb)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.xlsx")
    try:
        wb.save(tmp)
        # os.link fails if the target appeared meanwhile, so nothing is overwritten.
        os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_meta(wb: Workbook) -> None:
    """Hidden service sheet with the layout version (for future migrations)."""
    ws = wb[META_SHEET] if META_SHEET in wb.sheetnames else wb.create_sheet(META_SHEET)
    ws["A1"], ws["B1"] = "schema_version", WORKBOOK_SCHEMA_VERSION
    ws.sheet_state = "hidden"


def workbook_schema_version(wb: Workbook) -> int | None:
    """Layout version stored in the workbook, None for a workbook without the _meta sheet."""
    if META_SHEET not in wb.sheetnames:
        return None
    value = wb[META_SHEET]["B1"].value
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    raise ValueError(f"Служебный лист {META_SHEET} повреждён (версия {value!r}): восстановите таблицу "
                     "из me/backups/")


# ================================================================ workbook I/O

def header_columns(ws: Worksheet) -> dict[str, int]:
    """Map column key -> column number using the header row of the sheet.

    Lets `relayout` read a sheet saved with an older column order.
    """
    by_title = {}
    for idx in range(1, ws.max_column + 1):
        title = ws.cell(row=1, column=idx).value
        if isinstance(title, str) and title not in by_title:
            by_title[title] = idx
    # Columns added to the schema later (OPTIONAL_COLUMNS) read as empty until `relayout`.
    missing = [c.title for c in COLUMNS if c.title not in by_title and c.key not in OPTIONAL_COLUMNS]
    if missing:
        raise ValueError(f"Sheet {ws.title!r} has no columns {missing}")
    return {c.key: by_title.get(c.title) for c in COLUMNS}


OPTIONAL_COLUMNS = {"salary_top"}


def layout_is_current(ws: Worksheet) -> bool:
    return all(ws.cell(row=1, column=i).value == c.title for i, c in enumerate(COLUMNS, start=1))


def read_rows(ws: Worksheet) -> list[dict]:
    """Read data rows as dicts keyed by column key. Links come back as URLs.

    Columns are found by their headers, so the old order is read correctly too.
    """
    index = header_columns(ws)
    rows = []
    for r in range(2, ws.max_row + 1):
        values = {}
        empty = True
        for col in COLUMNS:
            if index[col.key] is None:
                values[col.key] = None
                continue
            cell = ws.cell(row=r, column=index[col.key])
            value = cell.value
            if col.kind == "link" and cell.hyperlink is not None:
                value = cell.hyperlink.target
            if col.kind == "date" and isinstance(value, datetime):
                value = value.date()
            if value not in (None, ""):
                empty = False
            values[col.key] = value
        if not empty:
            rows.append(values)
    return rows


def rewrite_sheet(ws: Worksheet, sheet_code: str, rows: list[dict], config: dict) -> None:
    """Replace all data rows of a sheet and re-apply the layout."""
    if ws.max_row > 1:
        ws.delete_rows(2, ws.max_row - 1)
    for i, values in enumerate(rows, start=2):
        write_row(ws, i, values)
    apply_layout(ws, sheet_code, config)


class WorkbookChanged(RuntimeError):
    """The file on disk changed after we loaded it: saving would drop someone else's rows."""


def _file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return st.st_mtime_ns, st.st_size


def save_workbook(wb: Workbook, paths: Paths) -> None:
    """Atomic save with a lock check before and right before the replace.

    A workbook opened with `open_workbook` remembers the file's mtime and size;
    if the file changed since then, saving would overwrite another writer's work,
    so it fails with WorkbookChanged instead (repeat the command).
    """
    # Callers should hold the lock for the whole read-modify-save cycle; taking it
    # here too (it is re-entrant) at least keeps two writers off the same temp file.
    with storage.workbook_lock(paths):
        _save_locked(wb, paths)


def _save_locked(wb: Workbook, paths: Paths) -> None:
    loaded = getattr(wb, "_vt_loaded_stamp", None)
    if loaded is not None and _file_stamp(paths.workbook) != loaded:
        raise WorkbookChanged(f"{paths.workbook.name} изменился после чтения: повторите команду.")
    storage.check_unlocked(paths)
    tmp = paths.workbook.with_suffix(".tmp.xlsx")
    try:
        wb.save(tmp)
        storage.check_unlocked(paths)
        if loaded is not None and _file_stamp(paths.workbook) != loaded:
            raise WorkbookChanged(f"{paths.workbook.name} изменился во время записи: повторите команду.")
        try:
            os.replace(tmp, paths.workbook)
        except PermissionError as exc:  # Excel grabbed the file in the last instant
            raise WorkbookLocked(f"{paths.workbook.name} открыт в другой программе: закройте Excel.") from exc
        wb._vt_loaded_stamp = _file_stamp(paths.workbook)  # a second save of the same object is fine
    finally:
        tmp.unlink(missing_ok=True)


def open_workbook(paths: Paths, config: dict, check_layout: bool = True) -> Workbook:
    if not paths.workbook.exists():
        raise FileNotFoundError(f"{paths.workbook} not found, run `init` first.")
    storage.check_unlocked(paths)
    stamp = _file_stamp(paths.workbook)
    try:
        wb = load_workbook(paths.workbook)
    except PermissionError as exc:
        raise WorkbookLocked(f"{paths.workbook.name} открыт в другой программе: закройте Excel.") from exc
    except (zipfile.BadZipFile, InvalidFileException) as exc:
        raise ValueError(f"{paths.workbook.name} повреждён, восстановите его из backups/") from exc
    version = workbook_schema_version(wb)
    if version is not None and version > WORKBOOK_SCHEMA_VERSION:
        raise ValueError(f"{paths.workbook.name} was made by a newer version of the kit "
                         f"(layout {version}): update the kit with git pull")
    missing = [t for t in config["sheets"].values() if t not in wb.sheetnames]
    if missing and check_layout:
        raise ValueError(f"Sheets missing in the workbook: {missing}: run `relayout` first")
    if check_layout:
        # Writes go by column position, so an old column order would mix up data.
        stale = [t for t in config["sheets"].values() if not layout_is_current(wb[t])]
        if stale:
            raise ValueError(f"Column order is outdated on sheets {stale}: run `relayout` first")
    wb._vt_loaded_stamp = stamp
    return wb


def do_relayout(paths: Paths, config: dict) -> dict:
    """Rewrite every sheet in the current column order. Backs up first.

    Columns the user added by hand are not part of the schema and are lost;
    their headers are listed in the report (data stays in the backup).
    """
    wb = open_workbook(paths, config, check_layout=False)
    # Sheets added to the settings later (e.g. "Резерв") are created empty.
    created = [t for t in config["sheets"].values() if t not in wb.sheetnames]
    for title in created:
        wb.create_sheet(title)
    order = list(config["sheets"].values())
    for pos, title in enumerate(order):  # public API instead of the private wb._sheets
        wb.move_sheet(title, offset=pos - wb.sheetnames.index(title))
    wb.active = 0
    for ws in wb.worksheets:  # one selected tab, or Excel opens the sheets grouped
        ws.sheet_view.tabSelected = ws is wb.active
    sheets = {code: read_rows(wb[title]) if title not in created else []
              for code, title in config["sheets"].items()}
    known = {c.title for c in COLUMNS}
    dropped = {}
    for title in config["sheets"].values():
        ws = wb[title]
        extra = [h for h in (ws.cell(row=1, column=i).value for i in range(1, ws.max_column + 1))
                 if h not in (None, "") and h not in known]
        if extra:
            dropped[title] = extra
    for rows in sheets.values():
        for row in rows:
            # Recomputed from the text in the profile's current currency: after a currency change,
            # rows written in the old one get no number instead of a number in the wrong currency.
            row["salary_top"] = salary_top_from_text(row.get("salary"), rules.display_currency(config))
    backup = storage.backup(paths, "relayout", config["limits"].get("backups_keep_relayout", 5))
    for code, title in config["sheets"].items():
        rewrite_sheet(wb[title], code, sheets[code], config)
    write_meta(wb)
    save_workbook(wb, paths)
    return {"rows": {config["sheets"][c]: len(r) for c, r in sheets.items()}, "backup": str(backup),
            "dropped_columns": dropped, "created_sheets": created}


# ================================================================ history (for analytics)

# Every status change and every added vacancy is one row here. Not a vacancy
# sheet: rows never move, `relayout` and MAX_ROWS do not apply.
HISTORY_SHEET = "История"
HISTORY_COLUMNS = [("time", "Время", 18), ("event_id", "Событие", 34), ("id", "№", 6), ("key", "Ключ", 20),
                   ("from", "Было", 14), ("to", "Стало", 14), ("source", "Источник", 9), ("note", "Заметка", 30)]


def history_sheet(wb: Workbook) -> Worksheet:
    if HISTORY_SHEET in wb.sheetnames:
        return wb[HISTORY_SHEET]
    ws = wb.create_sheet(HISTORY_SHEET)
    for idx, (_, title, width) in enumerate(HISTORY_COLUMNS, start=1):
        cell = ws.cell(row=1, column=idx, value=title)
        cell.font = Font(bold=True)
        cell.fill = HEADER_FILL
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A2"
    return ws


def make_event(row: dict, old, new, source: str, note: str | None = None, event_id: str | None = None,
               when: datetime | None = None) -> dict:
    return {"time": (when or datetime.now()).replace(microsecond=0), "event_id": event_id or uuid.uuid4().hex,
            "id": row.get("id"), "key": str(row.get("key") or "").split(" ")[0], "from": old or "",
            "to": new or "", "source": source, "note": note or ""}


def add_history(wb: Workbook, events: list[dict]) -> None:
    if not events:
        return
    ws = history_sheet(wb)
    for ev in events:
        r = ws.max_row + 1
        for idx, (key, _, _) in enumerate(HISTORY_COLUMNS, start=1):
            value = ev.get(key)
            cell = ws.cell(row=r, column=idx)
            if isinstance(value, str):
                cell.value = sanitize_text(value)
                cell.data_type = "s"  # never a formula
            else:
                cell.value = value
            if key == "time":
                cell.number_format = "DD.MM.YYYY HH:MM:SS"


def read_history(wb: Workbook) -> list[dict]:
    if HISTORY_SHEET not in wb.sheetnames:
        return []
    ws = wb[HISTORY_SHEET]
    out = []
    for values in ws.iter_rows(min_row=2, max_col=len(HISTORY_COLUMNS), values_only=True):
        if any(v not in (None, "") for v in values):
            ev = {key: v for (key, _, _), v in zip(HISTORY_COLUMNS, values)}
            for key in ("event_id", "key", "from", "to", "source", "note"):
                ev[key] = "" if ev[key] is None else str(ev[key])  # Excel keeps "" as an empty cell
            out.append(ev)
    return out


def salary_top_from_text(text, currency: str) -> int | None:
    """Top of the range from the "Зарплата" text written by `rules.salary_text` in `currency`."""
    if not isinstance(text, str):
        return None
    sign = re.escape(rules.currency_sign(currency))
    m = re.match(r"^\s*(?:до |от )?([\d\s\u00a0]+?)(?:\s*–\s*([\d\s\u00a0]+?))?\s*" + sign + r"(?!\w)", text)
    if not m:
        return None
    top = m.group(2) or m.group(1)
    digits = re.sub(r"\D", "", top)
    return int(digits) if digits else None


def all_rows(wb: Workbook, config: dict) -> dict[str, list[dict]]:
    return {code: read_rows(wb[title]) for code, title in config["sheets"].items()}


def row_keys(row: dict) -> set[str]:
    return set(str(row.get("key") or "").split())


def score_sort_key(row: dict):
    score = row.get("score")
    return (-(score if isinstance(score, (int, float)) else -1), row.get("id") or 0)


# ================================================================ sync / status

def target_sheet(status, config: dict) -> str | None:
    """Sheet code for a status; empty status means "not seen yet" -> new."""
    status = (status or "").strip() if isinstance(status, str) else status
    if not status:
        return "new"
    return config["statuses"].get(status)


def sync_rows(sheets: dict[str, list[dict]], config: dict, today: date) -> dict:
    """Move rows to the sheet their status asks for. Mutates `sheets`.

    Moved rows go to the top of their new sheet (freshest first); rows
    coming back to "Новые" are sorted in by score. Rows with an unknown
    status stay where they are and are reported.
    """
    moved, unknown = [], []
    incoming: dict[str, list[dict]] = {code: [] for code in sheets}
    for code in list(sheets):
        keep = []
        for row in sheets[code]:
            target = target_sheet(row.get("status"), config)
            if target is None:
                unknown.append({"id": row.get("id"), "status": row.get("status")})
                keep.append(row)
            elif target == code:
                keep.append(row)
            else:
                if target in OUTCOME_SHEETS and not row.get("outcome"):
                    row["outcome"] = f"{str(row['status']).strip()}, {today:%d.%m.%Y}"
                incoming[target].append(row)
                moved.append({"id": row.get("id"), "from": code, "to": target})
        sheets[code] = keep
    for code, rows in incoming.items():
        sheets[code] = rows + sheets[code]
    if any(m["to"] == "new" for m in moved):
        sheets["new"].sort(key=score_sort_key)
    changed = sorted({m["from"] for m in moved} | {m["to"] for m in moved})
    return {"moved": moved, "unknown_status": unknown, "changed_sheets": changed}


def unlogged_changes(wb: Workbook, sheets: dict[str, list[dict]], report: dict, events: list[dict]) -> list[dict]:
    """History events for status changes nobody logged (made by hand in Excel), source "excel".

    "Было" is the last status known from history. A row with no history yet is
    logged only when it moved to another sheet (then "Было" is empty): rows from
    before the history sheet existed are not all logged at once. An erased status
    counts as "Новая".
    """
    logged = {ev["id"] for ev in events}
    last = {}
    for ev in read_history(wb):
        last[ev["id"]] = ev["to"]
    moved = {m["id"] for m in report["moved"]}
    out = []
    for rows in sheets.values():
        for row in rows:
            row_id, status = row.get("id"), (row.get("status") or "").strip() or "Новая"
            if row_id is None or row_id in logged:
                continue
            if row_id in last:
                if last[row_id] != status:
                    out.append(make_event(row, last[row_id], status, "excel"))
            elif row_id in moved:
                out.append(make_event(row, "", status, "excel"))
    return out


def do_sync(paths: Paths, config: dict, today: date | None = None, wb: Workbook | None = None,
            force_save: bool = False, events: list[dict] | None = None) -> dict:
    """Move rows by status. Only sheets that gained or lost rows are rewritten,
    so manual formatting on untouched sheets stays as the user left it.

    `events` are history rows the caller already made; moves of other rows
    (status changed in Excel by hand) are logged here with source "excel".
    """
    today = today or date.today()
    wb = wb or open_workbook(paths, config)
    events = list(events or [])
    sheets = all_rows(wb, config)
    report = sync_rows(sheets, config, today)
    events += unlogged_changes(wb, sheets, report, events)
    for code in report["changed_sheets"]:
        rewrite_sheet(wb[config["sheets"][code]], code, sheets[code], config)
    add_history(wb, events)
    if report["changed_sheets"] or force_save or events:
        save_workbook(wb, paths)
    return report


def do_status(paths: Paths, config: dict, row_id: int, status: str, note: str | None = None,
              today: date | None = None, source: str = "cli") -> dict:
    if status not in config["statuses"]:
        raise ValueError(f"Unknown status {status!r}. Allowed: {', '.join(config['statuses'])}")
    wb = open_workbook(paths, config)
    found = None
    for title in config["sheets"].values():
        ws = wb[title]
        for r in range(2, ws.max_row + 1):
            if ws.cell(row=r, column=COLUMN_INDEX["id"]).value == row_id:
                found = (ws, r)
                break
        if found:
            break
    if not found:
        raise KeyError(f"Row № {row_id} not found")
    ws, r = found
    previous = ws.cell(row=r, column=COLUMN_INDEX["status"]).value
    key = ws.cell(row=r, column=COLUMN_INDEX["key"]).value
    write_row(ws, r, {"status": status})
    if note:
        old = ws.cell(row=r, column=COLUMN_INDEX["notes"]).value
        write_row(ws, r, {"notes": f"{old}\n{note}" if old else note})
    events = [make_event({"id": row_id, "key": key}, previous, status, source, note)] if previous != status else []
    report = do_sync(paths, config, today, wb, force_save=True, events=events)
    report["updated"] = row_id
    return report


def parse_status_summary(text: str, config: dict) -> dict[str, list[int]]:
    """Parse lines like "Откликнулся: 8, 12, 40" (a summary the user pastes into the chat).

    Empty lines and lines without a colon are ignored; an unknown status or a
    non-numeric ID is an error, so a typo never changes the wrong rows.
    """
    result: dict[str, list[int]] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or ":" not in line:
            continue
        status, _, ids_text = line.partition(":")
        status = status.strip()
        if status not in config["statuses"]:
            raise ValueError(f"Unknown status {status!r}. Allowed: {', '.join(config['statuses'])}")
        for part in ids_text.replace(";", ",").split(","):
            part = part.strip().lstrip("№#").strip()
            if not part:
                continue
            if not part.isdigit():
                raise ValueError(f"Not a row number: {part!r} in line {line!r}")
            result.setdefault(status, []).append(int(part))
    seen: dict[int, str] = {}
    for status, ids in result.items():
        for row_id in ids:
            if seen.get(row_id, status) != status:
                raise ValueError(f"Row № {row_id} has two statuses: {seen[row_id]!r} and {status!r}")
            seen[row_id] = status
    if not result:
        raise ValueError("No 'Status: 1, 2, 3' lines found")
    return result


def do_bulk_status(paths: Paths, config: dict, summary: dict[str, list[int]],
                   today: date | None = None, source: str = "cli") -> dict:
    """Set statuses for many rows at once with a single save, then sync.

    Rows are looked up by № on every sheet; numbers that are not found are reported.
    Only rows still "Новая" (or empty) are changed: a status the user set in Excel
    after the page was built wins and is reported in `skipped_changed_status`.
    """
    wb = open_workbook(paths, config)
    wanted = {row_id: status for status, ids in summary.items() for row_id in ids}
    updated, found, skipped, events = [], set(), [], []
    for title in config["sheets"].values():
        ws = wb[title]
        for r in range(2, ws.max_row + 1):
            row_id = ws.cell(row=r, column=COLUMN_INDEX["id"]).value
            if row_id not in wanted or row_id in found:
                continue
            found.add(row_id)
            current = ws.cell(row=r, column=COLUMN_INDEX["status"]).value
            current = current.strip() if isinstance(current, str) else current
            if current in (None, "", "Новая"):
                write_row(ws, r, {"status": wanted[row_id]})
                updated.append(row_id)
                key = ws.cell(row=r, column=COLUMN_INDEX["key"]).value
                events.append(make_event({"id": row_id, "key": key}, current or "Новая", wanted[row_id], source))
            elif current != wanted[row_id]:
                skipped.append({"id": row_id, "status": current, "wanted": wanted[row_id]})
    report = do_sync(paths, config, today, wb, force_save=bool(updated), events=events)
    report["updated"] = sorted(updated)
    report["not_found"] = sorted(set(wanted) - found)
    report["skipped_changed_status"] = skipped
    return report


def do_reserve_return(paths: Paths, config: dict, min_score: float | None = None, role: str | None = None,
                      ids: list[int] | None = None, today: date | None = None) -> dict:
    """Bring reserve rows back to "Новые" (status "Новая" + a note), optionally filtered.

    Filters: score at least `min_score`, role code in the priority label (e.g. "DE"), or exact row numbers.
    Check that the vacancies are still open before calling this (wave rules in docs).
    """
    today = today or date.today()
    roles = config["priority"]["role"]
    if role and role.upper() not in roles:
        raise ValueError(f"Unknown role {role!r}. Allowed: {', '.join(roles)}")
    wb = open_workbook(paths, config)
    sheets = all_rows(wb, config)
    picked, changed_status, events = [], [], []
    for row in sheets["reserve"]:
        score = row.get("score")
        if target_sheet(row.get("status"), config) != "reserve":
            # The user already changed this row's status in Excel: sync moves it, never overwrite it.
            changed_status.append({"id": row.get("id"), "status": row.get("status")})
            continue
        if ids is not None and row.get("id") not in ids:
            continue
        if min_score is not None and not (isinstance(score, (int, float)) and score >= min_score):
            continue
        if role and f"-{role.upper()}-" not in f"{row.get('priority') or ''}-":
            continue
        events.append(make_event(row, row.get("status"), "Новая", "cli", "из резерва"))
        row["status"] = "Новая"
        note = f"из резерва {today:%d.%m.%Y}"
        row["notes"] = f"{row['notes']}\n{note}" if row.get("notes") else note
        picked.append(row.get("id"))
    report = sync_rows(sheets, config, today)
    events += unlogged_changes(wb, sheets, report, events)
    for code in report["changed_sheets"]:
        rewrite_sheet(wb[config["sheets"][code]], code, sheets[code], config)
    add_history(wb, events)
    if report["changed_sheets"] or events:
        save_workbook(wb, paths)
    # `sync` also shows other rows that moved by their status in the same run.
    return {"returned": picked, "left_in_reserve": len(sheets["reserve"]),
            "skipped_changed_status": changed_status, "sync": report}


# ================================================================ wave: prepare

def fetch_cbr_rates(url: str = CBR_URL) -> dict[str, float]:
    """Daily rates from the Central Bank of Russia (official source, HTTPS only).

    Python's own certificate store misses an intermediate certificate of
    cbr.ru on some Windows setups; then the same URL is fetched with curl,
    which uses the Windows store and still verifies the certificate.
    """
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
    except urllib.error.URLError as exc:
        curl = shutil.which("curl")
        if not curl or not isinstance(exc.reason, ssl.SSLCertVerificationError):
            raise
        raw = subprocess.run([curl, "-sSf", "--max-time", "20", url], capture_output=True,
                             check=True, timeout=30).stdout
    return rules.parse_cbr_rates(raw)


def known_keys(sheets: dict[str, list[dict]], state: dict, wave: dict | None) -> set[str]:
    keys = set()
    for rows in sheets.values():
        for row in rows:
            keys |= row_keys(row)
    for item in state["skipped"]:
        keys.add(item["key"])
        keys.update(item.get("also_keys", []))
    for cand in state["queue"] + (wave or {}).get("selected", []):
        keys.add(cand["key"])
        keys.update(cand.get("also_keys", []))
    return keys


def _outcome_date(text) -> date | None:
    """Outcome cells look like "Отказ, 11.12.2026"."""
    if not text:
        return None
    for part in str(text).replace(",", " ").split():
        try:
            return datetime.strptime(part, "%d.%m.%Y").date()
        except ValueError:
            continue
    return None


def company_history(sheets: dict[str, list[dict]], config: dict, today: date) -> dict:
    """Companies with a rejection within the memory window, and with active applications."""
    days = config["limits"]["rejection_memory_days"]
    rejected, active = {}, {}
    for row in sheets["rejected"]:
        name = rules.normalize_name(row.get("company"))
        when = _outcome_date(row.get("outcome")) or today
        if name and (today - when).days <= days:
            rejected.setdefault(name, []).append(
                {"id": row.get("id"), "title": row.get("title"), "date": when.isoformat()})
    for code in ("applied", "talk", "interview"):
        for row in sheets[code]:
            name = rules.normalize_name(row.get("company"))
            if name:
                active.setdefault(name, []).append({"id": row.get("id"), "title": row.get("title")})
    reserved = {}
    for row in sheets.get("reserve", []):
        name = rules.normalize_name(row.get("company"))
        if name:
            reserved.setdefault(name, []).append({"id": row.get("id"), "title": row.get("title")})
    return {"rejected": rejected, "active": active, "reserved": reserved}


def do_prepare(paths: Paths, config: dict, today: date | None = None, fetch_rates=fetch_cbr_rates) -> dict:
    today = today or date.today()
    wave = storage.read_json(paths.wave, None)
    if wave and not wave.get("finished"):
        done = set(wave["done"])
        remaining = [c["key"] for c in wave["selected"] if c["key"] not in done]
        return {"resume": True, "wave": wave["wave"], "remaining": remaining,
                "batch_pending": paths.batch.exists()}

    with storage.workbook_lock(paths):
        storage.check_unlocked(paths)
        storage.backup(paths, "wave", config["limits"]["backups_keep_wave"])
        sync_report = do_sync(paths, config, today)
        rates_date = storage.load_state(paths)["rates_date"]

    # The network call stays outside the lock, so the app is not blocked meanwhile.
    warnings, new_rates = [], None
    if rates_date != today.isoformat():
        try:
            new_rates = fetch_rates()
        except Exception as exc:  # network trouble must not stop the wave
            warnings.append(f"курсы ЦБ не обновлены ({exc}); используются от {rates_date}")

    with storage.workbook_lock(paths):
        # Re-read under the lock: another process may have changed state or opened a wave meanwhile.
        wave = storage.read_json(paths.wave, None)
        if wave and not wave.get("finished"):
            done = set(wave["done"])
            return {"resume": True, "wave": wave["wave"],
                    "remaining": [c["key"] for c in wave["selected"] if c["key"] not in done],
                    "batch_pending": paths.batch.exists(), "sync": sync_report, "warnings": warnings}
        state = storage.load_state(paths)
        if new_rates is not None:
            state["rates"], state["rates_date"] = new_rates, today.isoformat()
        state["wave"] += 1
        wave = {"wave": state["wave"], "started": today.isoformat(), "selected": [], "done": [],
                "finished": False}
        storage.write_json(paths.state, state)
        storage.write_json(paths.wave, wave)
        sheets = all_rows(open_workbook(paths, config), config)
        currency = rules.display_currency(config)
        if currency != "RUB" and currency not in state.get("rates", {}):
            warnings.append(f"нет курса ЦБ для валюты профиля {currency}: зарплаты в других валютах не пересчитаются; "
                            "проверьте код валюты в me/profile.json (salary.currency)")
    reserve_check = [{"id": r.get("id"), "company": r.get("company"), "title": r.get("title"),
                      "links": {k: r.get(f) for k, f in LINK_FIELDS.items() if r.get(f)}}
                     for r in sheets.get("reserve", [])]
    context = {
        "reserve_check": reserve_check,
        "wave": state["wave"],
        "blacklist": config["blacklist_companies"],
        "known_keys": len(known_keys(sheets, state, wave)),
        "queue": len(state["queue"]),
        "rates_date": state["rates_date"],
        "history": company_history(sheets, config, today),
    }
    storage.write_json(paths.work / "context.json", context)
    return {"resume": False, "sync": sync_report, "warnings": warnings, **context}


# ================================================================ wave: dedup / merge / select

CANDIDATE_REQUIRED = ("key", "source", "url", "title", "company", "geo", "role", "format_code")


def _is_key(value) -> bool:
    return isinstance(value, str) and bool(value) and not any(ch.isspace() for ch in value)


def candidate_problems(cand, config: dict) -> list[str]:
    """Type checks for one candidate: a bad one must not poison the queue."""
    if not isinstance(cand, dict):
        return ["кандидат не объект"]
    problems = [f"нет поля {f}" for f in CANDIDATE_REQUIRED if cand.get(f) in (None, "")]
    if problems:
        return problems
    pr = config["priority"]
    if not _is_key(cand["key"]):
        problems.append("key пустой или с пробелами")
    also = cand.get("also_keys", [])
    if not isinstance(also, list) or not all(_is_key(k) for k in also):
        problems.append("also_keys должен быть списком ключей без пробелов")
    if isinstance(cand["geo"], bool) or not isinstance(cand["geo"], int) or str(cand["geo"]) not in pr["geo"]:
        problems.append(f"geo должен быть числом из {sorted(pr['geo'])}")
    if cand["role"] not in pr["role"]:
        problems.append(f"role должен быть одним из {sorted(pr['role'])}")
    if cand["format_code"] not in pr["format"]:
        problems.append(f"format_code должен быть одним из {sorted(pr['format'])}")
    if not is_safe_url(cand["url"]):
        problems.append("url не http(s)")
    try:
        rules.parse_date(cand.get("published"))
    except (TypeError, ValueError):
        problems.append("published не дата YYYY-MM-DD")
    coarse = cand.get("coarse_score", 0)
    if isinstance(coarse, bool) or not isinstance(coarse, (int, float)):
        problems.append("coarse_score не число")
    for field in ("title", "company", "source"):
        if not isinstance(cand[field], str):
            problems.append(f"{field} не строка")
    return problems


def do_dedup(paths: Paths, config: dict, today: date | None = None) -> dict:
    today = today or date.today()
    candidates = storage.read_json(paths.candidates, None)
    if candidates is None:
        raise FileNotFoundError(f"{paths.candidates} not found")
    from .drafts import unscored
    missing = unscored(candidates)
    if missing:  # the file stays: nothing is lost, the agent scores and runs dedup again
        raise ValueError(f"у {len(missing)} кандидатов нет coarse_score (например {', '.join(missing[:5])}): "
                         "поставьте оценки командой `python run.py candidates score <файл>` и повторите dedup")
    state = storage.load_state(paths)
    wave = storage.read_json(paths.wave, None)
    sheets = all_rows(open_workbook(paths, config), config)
    known = known_keys(sheets, state, wave)
    history = company_history(sheets, config, today)

    added, errors = [], []
    counts = {"blacklisted": 0, "known": 0}
    if not isinstance(candidates, list):
        raise ValueError("candidates.json must be a list")
    for cand in candidates:
        problems = candidate_problems(cand, config)
        if problems:
            errors.append({"key": cand.get("key") if isinstance(cand, dict) else None, "problems": problems})
            continue
        if rules.is_blacklisted(cand["company"], config["blacklist_companies"]):
            counts["blacklisted"] += 1
            continue
        keys = {cand["key"], *cand.get("also_keys", [])}
        if keys & known:
            counts["known"] += 1
            continue
        known |= keys
        cand = dict(cand)
        cand["added"] = today.isoformat()
        cand["priority"] = rules.priority_label(cand["geo"], cand["role"], cand["format_code"])
        name = rules.normalize_name(cand["company"])
        history_notes = []
        if name in history["rejected"]:
            history_notes.append({"rejected_before": history["rejected"][name]})
        if name in history["active"]:
            history_notes.append({"has_application": history["active"][name]})
        if name in history["reserved"]:
            history_notes.append({"reserved_before": history["reserved"][name]})
        if history_notes:
            cand["history"] = history_notes
        added.append(cand)
    state["queue"].extend(added)

    # Same company and title under different keys: probably one vacancy on
    # two sites. The assistant decides and runs `merge`.
    by_name: dict[tuple, list[str]] = {}
    for cand in state["queue"]:
        sig = (rules.normalize_name(cand["company"]), rules.normalize_name(cand["title"]))
        by_name.setdefault(sig, []).append(cand["key"])
    reserve_ids: dict[tuple, list] = {}
    for code, rows in sheets.items():
        for row in rows:
            sig = (rules.normalize_name(row.get("company")), rules.normalize_name(row.get("title")))
            if sig in by_name:
                by_name[sig].append(f"row:{row.get('id')}")
                if code == "reserve":
                    reserve_ids.setdefault(sig, []).append(row.get("id"))
    # A match with a reserve row is a re-posted vacancy the user put aside:
    # it is not a duplicate to drop but a reason to show it again (wave rules in docs).
    suggestions = [{"company": sig[0], "title": sig[1], "keys": keys,
                    **({"in_reserve": reserve_ids[sig]} if sig in reserve_ids else {})}
                   for sig, keys in by_name.items() if len(keys) > 1]

    storage.write_json(paths.state, state)
    paths.candidates.unlink()
    return {"added": len(added), **counts, "errors": errors, "merge_suggestions": suggestions,
            "queue": len(state["queue"])}


def do_merge(paths: Paths, keep_key: str, other_key: str) -> dict:
    state = storage.load_state(paths)
    queue = state["queue"]
    keep = next((c for c in queue if c["key"] == keep_key), None)
    other = next((c for c in queue if c["key"] == other_key), None)
    if not keep or not other or keep is other:
        raise KeyError("Both keys must be different candidates in the queue")
    keep["also_keys"] = sorted(set(keep.get("also_keys", [])) | {other["key"], *other.get("also_keys", [])})
    links = keep.setdefault("extra_links", {})
    links.setdefault(other["source"], other["url"])
    for src, url in other.get("extra_links", {}).items():
        links.setdefault(src, url)
    state["queue"] = [c for c in queue if c is not other]
    storage.write_json(paths.state, state)
    return {"kept": keep_key, "also_keys": keep["also_keys"]}


def do_drop(paths: Paths, key: str, reason: str, today: date | None = None) -> dict:
    """Remove a queued candidate (e.g. a duplicate of an existing row) into the skip log."""
    today = today or date.today()
    state = storage.load_state(paths)
    cand = next((c for c in state["queue"] if c["key"] == key), None)
    if not cand:
        raise KeyError(f"{key} is not in the queue")
    state["queue"] = [c for c in state["queue"] if c is not cand]
    _log_skip(state, cand, reason, today)
    storage.write_json(paths.state, state)
    return {"dropped": key, "queue": len(state["queue"])}


def _log_skip(state: dict, cand: dict, reason: str, today: date) -> None:
    """Add to the skip log once per key (a rerun after a crash adds nothing)."""
    logged = {s["key"] for s in state["skipped"]}
    if cand["key"] in logged:
        return
    state["skipped"].append({"key": cand["key"], "also_keys": cand.get("also_keys", []), "reason": reason,
                             "date": today.isoformat(), "company": cand["company"],
                             "title": cand["title"], "url": cand["url"]})


def expired(cand: dict, config: dict, today: date) -> bool:
    lim = config["limits"]
    ttl = lim["queue_ttl_days_home"] if int(cand.get("geo", 4)) == 1 else lim["queue_ttl_days"]
    start = rules.parse_date(cand.get("published")) or rules.parse_date(cand.get("added")) or today
    return (today - start).days > ttl


def do_select(paths: Paths, config: dict, limit: int | None = None, today: date | None = None) -> dict:
    today = today or date.today()
    wave = storage.read_json(paths.wave, None)
    if not wave or wave.get("finished"):
        raise RuntimeError("No open wave: run `prepare` first")
    state = storage.load_state(paths)
    limit = limit or config["limits"]["deep_per_wave"]
    room = max(limit - len(wave["selected"]), 0)

    fresh, gone = [], []
    for cand in state["queue"]:
        (gone if expired(cand, config, today) else fresh).append(cand)
    for cand in gone:
        _log_skip(state, cand, "expired", today)
    fresh.sort(key=lambda c: rules.priority_sort_key(c, config))
    picked, state["queue"] = fresh[:room], fresh[room:]
    wave["selected"].extend(picked)

    storage.write_json(paths.state, state)
    storage.write_json(paths.wave, wave)
    return {"selected": [_selected_view(c) for c in picked],
            "expired": len(gone), "queue_left": len(state["queue"])}


SELECT_FIELDS = ("key", "priority", "company", "title", "url", "published", "coarse_score", "geo", "role",
                 "format_code", "salary", "salary_text", "location", "also_keys", "extra_links", "history")


def _selected_view(cand: dict) -> dict:
    return {k: cand[k] for k in SELECT_FIELDS if cand.get(k) not in (None, "", [], {})}


# ================================================================ wave: validate / write

ROW_REQUIRED = ("key", "company", "title", "components", "source", "resume", "cover_letter")
LINK_FIELDS = {"hh": "link_hh", "habr": "link_habr", "linkedin": "link_linkedin", "hirify": "link_hirify",
               "other": "link_other"}


def build_row(item: dict, config: dict, rates: dict, facts_text: str, wave_no: int) -> tuple[dict | None, list[str]]:
    """Turn one batch item into workbook values; return (row, problems)."""
    problems = [f"нет поля {f}" for f in ROW_REQUIRED if item.get(f) in (None, "", {})]
    comps = item.get("components")
    if isinstance(comps, dict) and comps and any(v is None for v in comps.values()):
        # a draft from batch-draft: name every empty part at once
        problems.append("не заполнены составляющие: " + ", ".join(k for k, v in comps.items() if v is None))
    if problems:
        return None, problems
    flags = item.get("flags", [])
    comps, links = item["components"], item.get("links", {})
    if not isinstance(flags, list) or not isinstance(comps, dict) or not isinstance(links, dict):
        return None, ["flags — список, components и links — объекты"]
    flags = list(flags)
    for k in config["score"]["weights"]:
        v = comps.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 1 <= v <= 10:
            problems.append(f"составляющая {k} должна быть числом 1–10")
    try:
        net = rules.net_salary(item.get("salary"), rates, config)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        problems.append(f"зарплата: {exc}")
        net = None
    flags = [f for f in flags if f not in rules.AUTO_FLAGS] + rules.salary_flags(net, config)
    score = None
    if not problems:
        try:
            score = rules.compute_score(comps, flags, config)
        except KeyError as exc:
            problems.append(str(exc))
    vacancy_text = item.get("vacancy_text") or ""
    if not isinstance(vacancy_text, str):
        problems.append("vacancy_text должен быть строкой")
        vacancy_text = ""
    channel = item.get("channel") or "hh"
    problems += rules.letter_problems(str(item.get("cover_letter", "")), facts_text, config["letter"],
                                      vacancy_text, channel if isinstance(channel, str) else "?")
    try:
        rules.parse_date(item.get("published"))
    except (TypeError, ValueError):
        problems.append("published не дата YYYY-MM-DD")
    needs_input = item.get("needs_input")
    if needs_input is not None and not isinstance(needs_input, str):
        problems.append("needs_input должен быть строкой: что именно спрашивает работодатель")
        needs_input = None
    bad_links = [k for k, url in links.items() if k not in LINK_FIELDS or (url and not is_safe_url(url))]
    if bad_links:
        problems.append(f"плохие ссылки: {bad_links}")
    if problems:
        return None, problems

    cons = item.get("cons", "") or ""
    extra = []
    if net and net["top_is_min"]:
        extra.append("верх вилки не указан")
    if "region_locked" in flags and "регион" not in cons:
        extra.append("требуют работать из другого региона")
    if extra:
        cons = (cons + "\n" if cons else "") + "; ".join(extra)

    priority = item.get("priority") or rules.priority_label(item.get("geo", 4), item.get("role", "?"),
                                                            item.get("format_code", "?"))
    row = {
        "published": rules.parse_date(item.get("published")),
        "wave": wave_no,
        "priority": priority,
        "company": item["company"],
        "title": item["title"],
        "score": score,
        "verdict": rules.verdict(score, config),
        "status": "Новая",
        "notes": _notes(item.get("notes"), needs_input),
        "salary": rules.salary_text(item.get("salary"), net),
        "format_location": item.get("format_location"),
        "pros": item.get("pros"),
        "cons": cons,
        "source": item["source"],
        "resume": item["resume"],
        "recruiter": item.get("recruiter") or "не раскрыт",
        "how_to_apply": item.get("how_to_apply"),
        "cover_letter": item["cover_letter"],
        "salary_top": net["top"] if net else None,
        "key": " ".join(item["keys"]),
    }
    for src, field in LINK_FIELDS.items():
        row[field] = links.get(src)
    return row, []


NEEDS_INPUT_PREFIX = "Нужен ответ человека: "


def _notes(notes, needs_input: str | None):
    """The employer's question goes first in the notes: Job Desk marks rows with notes."""
    if not needs_input or not needs_input.strip():
        return notes
    first = NEEDS_INPUT_PREFIX + needs_input.strip()
    return f"{first}\n{notes}" if notes else first


def read_facts(paths: Paths, config: dict) -> tuple[str, list[str]]:
    """All texts a letter may take facts from: me/facts.md and the approved resumes me/resumes/*.md.

    Returns the joined text and warnings (e.g. no resumes yet).
    """
    if not paths.facts.exists():
        raise FileNotFoundError("me/facts.md not found: letters cannot be checked")
    parts = [paths.facts.read_text(encoding="utf-8-sig")]
    resumes = sorted(paths.resumes.glob("*.md")) if paths.resumes.is_dir() else []
    parts += [f.read_text(encoding="utf-8-sig") for f in resumes]
    warnings = [] if resumes else ["в me/resumes/ нет резюме (*.md): числа сверяются только с facts.md"]
    return "\n".join(parts), warnings


def do_validate(paths: Paths, config: dict) -> dict:
    """Check work/batch.json. Returns rows ready to write, skips and problems."""
    batch = storage.read_json(paths.batch, None)
    if batch is None:
        raise FileNotFoundError(f"{paths.batch} not found")
    wave = storage.read_json(paths.wave, None)
    if not wave or wave.get("finished"):
        raise RuntimeError("No open wave: run `prepare` first (this batch.json is left over from a finished wave)")
    state = storage.load_state(paths)
    facts_text, fact_warnings = read_facts(paths, config)

    if not isinstance(batch, list):
        raise ValueError("batch.json must be a list")
    selected = {c["key"]: c for c in wave["selected"]}
    rows, skips, problems = [], [], {}
    for item in batch:
        key = item.get("key") if isinstance(item, dict) else None
        if key not in selected:
            problems[str(key)] = ["ключа нет в отборе этой волны"]
            continue
        cand = selected[key]
        if "lead" in (item.get("flags") or []) and not item.get("skip"):
            item = {**item, "skip": "lead: не берём"}
        if item.get("skip"):
            skips.append(item)
            continue
        # Keys merged earlier live on the candidate; the batch cannot drop them.
        extra = item.get("also_keys", [])
        item = {**item, "keys": [key, *sorted((set(cand.get("also_keys", [])) |
                                               set(extra if isinstance(extra, list) else [])) - {key})]}
        row, errs = build_row(item, config, state["rates"], facts_text, wave["wave"])
        if errs:
            problems[key] = errs
        else:
            rows.append(row)
    warnings = fact_warnings
    return {"rows": rows, "skips": skips, "problems": problems, "warnings": warnings}


def do_write(paths: Paths, config: dict, today: date | None = None) -> dict:
    today = today or date.today()
    result = do_validate(paths, config)
    if result["problems"]:
        return {"written": 0, "problems": result["problems"]}

    wave = storage.read_json(paths.wave, None)
    state = storage.load_state(paths)
    storage.check_unlocked(paths)
    storage.backup(paths, "batch", config["limits"]["backups_keep_batch"])
    wb = open_workbook(paths, config)
    sheets = all_rows(wb, config)

    present, max_id = set(), 0
    for rows in sheets.values():
        for row in rows:
            present |= row_keys(row)
            if isinstance(row.get("id"), int):
                max_id = max(max_id, row["id"])
    next_id = max(state["next_id"], max_id + 1)

    written, already, added = [], [], []
    for row in result["rows"]:
        if row_keys(row) & present:  # written before a crash: do not duplicate
            already.append(row["key"])
            continue
        row["id"] = next_id
        next_id += 1
        added.append(make_event(row, "", "Новая", "wave", f"волна {wave['wave']}"))
        sheets["new"].append(row)
        present |= row_keys(row)
        written.append(row["key"])
    sheets["new"].sort(key=score_sort_key)
    rewrite_sheet(wb[config["sheets"]["new"]], "new", sheets["new"], config)
    add_history(wb, added)
    save_workbook(wb, paths)
    texts = {str(i.get("key")): i.get("vacancy_text") for i in (storage.read_json(paths.batch, []) or [])
             if isinstance(i, dict)}
    for key in written + already:
        save_vacancy_text(paths, key, texts.get(key.split()[0]))

    # Only after the workbook is safely saved: mark progress.
    selected = {c["key"]: c for c in wave["selected"]}
    for item in result["skips"]:
        _log_skip(state, selected[item["key"]], str(item["skip"]), today)
    done_now = [k.split()[0] for k in written + already] + [i["key"] for i in result["skips"]]
    wave["done"] = sorted(set(wave["done"]) | set(done_now))
    state["next_id"] = next_id
    storage.write_json(paths.state, state)
    storage.write_json(paths.wave, wave)
    paths.batch.unlink()
    done = set(wave["done"])
    return {"written": len(written), "already_present": already, "skipped": len(result["skips"]),
            "remaining": sum(1 for k in selected if k not in done), "warnings": result["warnings"]}


_TEXT_NAME_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_.-]{0,120}$")


def text_path(paths: Paths, key: str) -> Path | None:
    """File with the full vacancy text: first key of the row, ':' and other symbols -> '_'."""
    first = str(key or "").split(" ")[0]
    name = re.sub(r"[^0-9A-Za-z_.-]", "_", first)
    if not _TEXT_NAME_RE.match(name):
        return None
    return paths.texts / f"{name}.txt"


def save_vacancy_text(paths: Paths, key: str, text) -> bool:
    if not isinstance(text, str) or not text.strip():
        return False
    target = text_path(paths, key)
    if target is None:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, target)
    return True


def do_finish(paths: Paths, config: dict | None = None) -> dict:
    wave = storage.read_json(paths.wave, None)
    if not wave or wave.get("finished"):
        raise RuntimeError("No open wave: nothing to finish, run `prepare` to start a new one")
    if paths.batch.exists():
        raise RuntimeError("work/batch.json is not written yet: run `write` first")
    # Rows waiting for the person's answer to an employer: read them first, so a workbook locked
    # by Excel never leaves a closed wave without its report.
    talk, warnings = [], []
    if config is not None and paths.workbook.exists():
        try:
            rows = read_rows(open_workbook(paths, config)[config["sheets"]["talk"]])
            talk = [{"id": r.get("id"), "company": r.get("company"), "title": r.get("title")} for r in rows]
        except (WorkbookLocked, ValueError, OSError) as exc:
            talk = None
            warnings.append(f"список «Общение» не прочитан ({exc}); волна закрыта, посмотрите лист «Общение» позже")
    state = storage.load_state(paths)
    done = set(wave["done"])
    left = [c for c in wave["selected"] if c["key"] not in done]
    queued = {c["key"] for c in state["queue"]}
    # Unprocessed picks go back to the queue; a rerun after a crash adds nothing twice.
    state["queue"].extend(c for c in left if c["key"] not in queued)
    this_wave = [s for s in state["skipped"] if s["date"] >= wave["started"]]
    wave["finished"] = True
    storage.write_json(paths.state, state)
    storage.write_json(paths.wave, wave)
    return {"wave": wave["wave"], "processed": len(done), "returned_to_queue": len(left),
            "queue": len(state["queue"]),
            "skipped_as_repeat": [s for s in this_wave if str(s["reason"]).startswith("repeat")],
            "in_talk": talk, "warnings": warnings}


# ================================================================ CLI

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Vacancies workbook tool")
    parser.add_argument("--home", help=argparse.SUPPRESS)  # tests; normally me/ or $JSK_HOME
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create an empty vacancies.xlsx")
    p.add_argument("--path", help="workbook path (default: vacancies.xlsx in the home folder)")
    p.set_defaults(func=lambda a, pt, c: create_workbook(Path(a.path) if a.path else pt.workbook, c)
                   or {"created": str(a.path or pt.workbook)})

    sub.add_parser("relayout", help="rewrite all sheets in the current column order").set_defaults(
        func=lambda a, pt, c: do_relayout(pt, c))

    p = sub.add_parser("reserve-return", help="bring reserve rows back to the new sheet")
    p.add_argument("--min-score", type=float)
    p.add_argument("--role", help="role code from the profile")
    p.add_argument("--ids", type=int, nargs="+")
    p.set_defaults(func=lambda a, pt, c: do_reserve_return(pt, c, a.min_score, a.role, a.ids))

    sub.add_parser("sync", help="move rows by status").set_defaults(func=lambda a, pt, c: do_sync(pt, c))

    p = sub.add_parser("status", help="set a row's status and sync; without arguments: a summary")
    p.add_argument("id", type=int, nargs="?", help="row number (column №)")
    p.add_argument("status", nargs="?", help="new status, e.g. Откликнулся")
    p.add_argument("--note")
    p.set_defaults(func=lambda a, pt, c: do_summary(pt, c) if a.id is None and a.status is None
                   else do_status(pt, c, a.id, a.status, a.note) if a.id is not None and a.status
                   else _usage("status <№> <статус> [--note текст]; без аргументов — сводка"))

    p = sub.add_parser("candidates", help="raw search files -> work/candidates.json; coarse scores")
    csub = p.add_subparsers(dest="action", required=True)
    b = csub.add_parser("build", help="work/raw/*.json -> work/candidates.json")
    b.add_argument("files", nargs="+", help="raw files from `collect ... --out` (relative to the personal folder)")
    b.add_argument("--geo", type=int, required=True, help="geography level 1-5 of these searches")
    b.add_argument("--role", help="role code; by default from the file name (hh-rop.json -> ROP)")
    b.set_defaults(func=lambda a, pt, c: _drafts().build_candidates(pt, c, a.files, a.geo, a.role))
    s = csub.add_parser("score", help="coarse scores from lines '<key> <score> [geo=N] [role=X] [format=Y]'")
    s.add_argument("file", help="text file with the scores (relative to the personal folder), '-' for stdin")
    s.set_defaults(func=lambda a, pt, c: _drafts().score_candidates(pt, c, _read_text_arg(a.file)))

    p = sub.add_parser("batch-draft", help="next selected vacancies -> work/batch.json (mechanical fields)")
    p.add_argument("--count", type=int, help="how many (default: limits.batch_size)")
    p.add_argument("--keys", nargs="+", help="these vacancies of the selection instead of the next ones")
    p.add_argument("--fresh", action="store_true", help="read the sites even if the texts are cached")
    p.set_defaults(func=lambda a, pt, c: _drafts().batch_draft(pt, c, a.count, a.keys, a.fresh))

    p = sub.add_parser("statuses", help="set statuses from a summary (\"Откликнулся: 1, 2\") and sync")
    p.add_argument("file", help="text file with the summary, '-' for stdin")
    p.set_defaults(func=lambda a, pt, c: do_bulk_status(pt, c, parse_status_summary(
        sys.stdin.read() if a.file == "-" else Path(a.file).read_text(encoding="utf-8"), c)))

    sub.add_parser("prepare", help="start or resume a wave").set_defaults(
        func=lambda a, pt, c: do_prepare(pt, c))
    sub.add_parser("dedup", help="queue work/candidates.json").set_defaults(
        func=lambda a, pt, c: do_dedup(pt, c))

    p = sub.add_parser("merge", help="merge two queued candidates")
    p.add_argument("keep")
    p.add_argument("other")
    p.set_defaults(func=lambda a, pt, c: do_merge(pt, a.keep, a.other))

    p = sub.add_parser("drop", help="remove a queued candidate into the skip log")
    p.add_argument("key")
    p.add_argument("--reason", default="duplicate")
    p.set_defaults(func=lambda a, pt, c: do_drop(pt, a.key, a.reason))

    p = sub.add_parser("select", help="pick vacancies for deep reading")
    p.add_argument("--limit", type=int)
    p.set_defaults(func=lambda a, pt, c: do_select(pt, c, a.limit))

    sub.add_parser("validate", help="check work/batch.json").set_defaults(
        func=lambda a, pt, c: do_validate(pt, c))
    sub.add_parser("write", help="write work/batch.json").set_defaults(
        func=lambda a, pt, c: do_write(pt, c))
    sub.add_parser("finish", help="close the wave").set_defaults(func=lambda a, pt, c: do_finish(pt, c))

    p = sub.add_parser("backup", help="copy workbook and state.json")
    p.add_argument("kind", choices=["wave", "batch", "app"])
    p.set_defaults(func=lambda a, pt, c: {"backup": str(storage.backup(
        pt, a.kind, c["limits"][f"backups_keep_{a.kind}"]))})
    return parser


def _drafts():
    from . import drafts
    return drafts


def _usage(text: str):
    raise ValueError(f"использование: {text}")


def _read_text_arg(name: str) -> str:
    if name == "-":
        return sys.stdin.read()
    from .drafts import input_file
    return input_file(name).read_text(encoding="utf-8-sig")


def do_summary(paths: Paths, config: dict) -> dict:
    """`status` without arguments: rows per sheet, the open wave and the queue."""
    sheets = all_rows(open_workbook(paths, config), config)
    wave = storage.read_json(paths.wave, None)
    state = storage.load_state(paths)
    out = {"sheets": {config["sheets"][code]: len(rows) for code, rows in sheets.items()},
           "queue": len(state["queue"]),
           "hint": "сменить статус строки: status <№> <статус>; много сразу: statuses <файл>"}
    if wave:
        done = set(wave.get("done") or [])
        out["wave"] = {"number": wave.get("wave"), "finished": bool(wave.get("finished")),
                       "selected": len(wave.get("selected") or []),
                       "left": sum(1 for c in wave.get("selected") or [] if c["key"] not in done)}
    return out


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    home = Path(args.home).resolve() if args.home else cfg.home_dir()
    try:
        config = load_config(home)
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False),
              file=sys.stderr)
        return 1
    paths = Paths(home, config)
    try:
        if paths.journal.exists() and paths.workbook.exists():
            # Clicks the app has not written yet go first, so this command sees them.
            from . import journal
            journal.apply_pending(paths, config)
        if args.command == "prepare":
            result = args.func(args, paths, config)
        else:
            with storage.workbook_lock(paths):
                result = args.func(args, paths, config)
    except (WorkbookLocked, OSError, KeyError, ValueError, RuntimeError) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False),
              file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=1, default=str))
    return 1 if isinstance(result, dict) and result.get("problems") else 0


if __name__ == "__main__":
    sys.exit(main())
