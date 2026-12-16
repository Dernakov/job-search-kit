"""Write lock between processes, history sheet, numeric salary, full texts."""
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from openpyxl import load_workbook

from jobkit import storage
from jobkit import tool as vt
from test_mechanics import (TEST_PROFILE, TODAY, batch_item, candidate, config, paths, put_rows,  # noqa: F401 (fixtures)
                            sheet_rows, start_wave)

REPO = Path(__file__).resolve().parent.parent


def history(paths):
    return vt.read_history(load_workbook(paths.workbook))


# ---------------------------------------------------------------- lock

def test_lock_is_reentrant_in_one_process(paths):
    with storage.workbook_lock(paths, timeout=1):
        with storage.workbook_lock(paths, timeout=1):  # do_status -> do_sync style nesting
            pass
        assert len(storage._held) == 1
    assert storage._held == {}


HOLDER = textwrap.dedent("""
    import sys, time
    sys.path.insert(0, {repo!r})
    from jobkit import storage, tool as vt
    from pathlib import Path
    paths = storage.Paths(Path({root!r}), vt.load_config(Path({root!r})))
    with storage.workbook_lock(paths):
        print("locked", flush=True)
        time.sleep({hold})
""")


def _holder(paths, hold):
    code = HOLDER.format(repo=str(REPO), root=str(paths.home), hold=hold)
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "locked"
    return proc


def test_second_process_waits_then_fails_with_busy(paths):
    proc = _holder(paths, hold=3)
    try:
        start = time.monotonic()
        with pytest.raises(storage.WorkbookBusy):
            with storage.workbook_lock(paths, timeout=0.5):
                pass
        assert time.monotonic() - start >= 0.4
    finally:
        proc.wait(timeout=10)
    with storage.workbook_lock(paths, timeout=1):  # free again after the other process ends
        pass


def test_lock_of_killed_process_is_released(paths):
    proc = _holder(paths, hold=60)
    proc.kill()
    proc.wait(timeout=10)
    with storage.workbook_lock(paths, timeout=2):  # Windows dropped the lock with the process
        pass


WRITER = textwrap.dedent("""
    import sys
    sys.path.insert(0, {repo!r})
    from jobkit import storage, tool as vt
    from pathlib import Path
    config = vt.load_config(Path({root!r}))
    paths = storage.Paths(Path({root!r}), config)
    for row_id in {ids!r}:
        with storage.workbook_lock(paths):
            vt.do_status(paths, config, row_id, "Откликнулся", source="test")
""")


def test_two_processes_writing_lose_nothing(paths, config):
    put_rows(paths, config, "new", [{"id": i, "status": "Новая", "score": 7, "key": f"hh:{i}"} for i in range(1, 13)])
    procs = [subprocess.Popen([sys.executable, "-c", WRITER.format(repo=str(REPO), root=str(paths.home), ids=ids)])
             for ids in ([1, 3, 5, 7, 9, 11], [2, 4, 6, 8, 10, 12])]
    for p in procs:
        assert p.wait(timeout=120) == 0
    assert sorted(r["id"] for r in sheet_rows(paths, config, "applied")) == list(range(1, 13))
    assert sheet_rows(paths, config, "new") == []
    assert len([e for e in history(paths) if e["to"] == "Откликнулся"]) == 12


def test_save_refuses_when_file_changed_after_load(paths, config):
    put_rows(paths, config, "new", [{"id": 1, "status": "Новая", "score": 7, "key": "hh:1"}])
    wb = vt.open_workbook(paths, config)
    time.sleep(0.05)
    vt.do_status(paths, config, 1, "Пропустил", today=TODAY)  # another writer saves in between
    with pytest.raises(vt.WorkbookChanged):
        vt.save_workbook(wb, paths)
    assert [r["id"] for r in sheet_rows(paths, config, "archive")] == [1]


# ---------------------------------------------------------------- history

def test_status_changes_are_logged_once(paths, config):
    put_rows(paths, config, "new", [{"id": 1, "status": "Новая", "score": 7, "key": "hh:1 habr:1"},
                                    {"id": 2, "status": "Пропустил", "score": 7, "key": "hh:2"}])
    vt.do_status(paths, config, 1, "Откликнулся", today=TODAY)  # also syncs row 2, changed "in Excel"
    events = history(paths)
    assert [(e["id"], e["from"], e["to"], e["source"]) for e in events] == [
        (1, "Новая", "Откликнулся", "cli"), (2, "", "Пропустил", "excel")]  # no history yet: "Было" empty
    assert events[0]["key"] == "hh:1" and len(events[0]["event_id"]) == 32
    vt.do_bulk_status(paths, config, {"Интервью": [1]}, today=TODAY)  # not "Новая" any more: skipped
    vt.do_status(paths, config, 1, "Интервью", today=TODAY)
    assert [(e["from"], e["to"]) for e in history(paths)][-1] == ("Откликнулся", "Интервью")
    assert len(history(paths)) == 3


def test_reserve_return_and_write_are_logged(paths, config):
    start_wave(paths, config, [candidate("hh:1")])
    storage.write_json(paths.batch, [batch_item("hh:1", vacancy_text="Полный текст вакансии про DWH.")])
    vt.do_write(paths, config, TODAY)
    added = history(paths)
    assert [(e["id"], e["from"], e["to"], e["source"], e["note"]) for e in added] == [
        (1, "", "Новая", "wave", "волна 1")]
    vt.do_status(paths, config, 1, "В резерв", today=TODAY)
    vt.do_reserve_return(paths, config, today=TODAY)
    assert [(e["from"], e["to"]) for e in history(paths)][-1] == ("В резерв", "Новая")
    # The full text is saved next to the workbook, named after the first key.
    assert (paths.texts / "hh_1.txt").read_text(encoding="utf-8") == "Полный текст вакансии про DWH."


def test_history_text_is_never_a_formula(paths, config):
    put_rows(paths, config, "new", [{"id": 1, "status": "Новая", "score": 7, "key": "hh:1"}])
    vt.do_status(paths, config, 1, "Пропустил", note="=HYPERLINK(\"http://x\")", today=TODAY)
    ws = load_workbook(paths.workbook)[vt.HISTORY_SHEET]
    note_cell = ws.cell(row=2, column=[k for k, _, _ in vt.HISTORY_COLUMNS].index("note") + 1)
    assert note_cell.data_type == "s"


# ---------------------------------------------------------------- salary and texts

@pytest.mark.parametrize("text,top", [
    ("до 2 778 $ на руки (230000 RUB на руки)", 2778),
    ("1 088–1 196 $ на руки (100000–110000 RUB до налогов)", 1196),
    ("от 1 500 $ на руки", 1500),
    ("3 000–4 000 $ до вычета налогов (как указано)", 4000),
    ("не указана", None), (None, None),
])
def test_salary_top_from_text(text, top):
    assert vt.salary_top_from_text(text, "USD") == top


def test_write_stores_numeric_salary(paths, config):
    start_wave(paths, config, [candidate("hh:1")])
    storage.write_json(paths.batch, [batch_item("hh:1", salary={"min": 2000, "max": 2500, "currency": "USD"})])
    vt.do_write(paths, config, TODAY)
    assert sheet_rows(paths, config, "new")[0]["salary_top"] == 2500


def test_relayout_adds_salary_column_and_fills_it(paths, config):
    put_rows(paths, config, "new", [{"id": 1, "status": "Новая", "score": 7, "key": "hh:1",
                                     "salary": "до 2 778 $ на руки"}])
    wb = load_workbook(paths.workbook)  # simulate a workbook saved before the column existed
    for ws in wb.worksheets:
        ws.delete_cols(vt.COLUMN_INDEX["salary_top"])
    wb.save(paths.workbook)
    with pytest.raises(ValueError, match="relayout"):
        vt.open_workbook(paths, config)
    assert sheet_rows(paths, config, "new")[0]["salary_top"] is None  # old layout still readable
    vt.do_relayout(paths, config)
    assert sheet_rows(paths, config, "new")[0]["salary_top"] == 2778


@pytest.mark.parametrize("key,name", [("hh:139511983 habr:5", "hh_139511983.txt"),
                                      ("linkedin:44/../x", "linkedin_44_.._x.txt"), ("", None), ("..", None)])
def test_text_path_is_safe(paths, key, name):
    p = vt.text_path(paths, key)
    assert (p.name if p else None) == name
    if p:
        assert p.parent == paths.texts


# ---------------------------------------------------------------- after review

def test_manual_change_inside_one_sheet_is_logged(paths, config):
    put_rows(paths, config, "archive", [{"id": 1, "status": "Пропустил", "score": 7, "key": "hh:1"}])
    put_rows(paths, config, "new", [{"id": 2, "status": "Новая", "score": 7, "key": "hh:2"}])
    vt.do_status(paths, config, 1, "Пропустил", today=TODAY)  # no change: nothing logged
    assert history(paths) == []
    vt.do_bulk_status(paths, config, {"Пропустил": [2]}, today=TODAY)
    wb = load_workbook(paths.workbook)  # the user edits Excel by hand: Пропустил -> Закрыта, same sheet
    ws = wb[config["sheets"]["archive"]]
    for r in range(2, ws.max_row + 1):
        if ws.cell(row=r, column=vt.COLUMN_INDEX["id"]).value == 2:
            ws.cell(row=r, column=vt.COLUMN_INDEX["status"]).value = "Закрыта"
    wb.save(paths.workbook)
    vt.do_sync(paths, config, TODAY)
    assert [(e["id"], e["from"], e["to"], e["source"]) for e in history(paths)] == [
        (2, "Новая", "Пропустил", "cli"), (2, "Пропустил", "Закрыта", "excel")]
    vt.do_sync(paths, config, TODAY)  # nothing new
    assert len(history(paths)) == 2


def test_reserve_return_logs_manual_moves_too(paths, config):
    put_rows(paths, config, "reserve", [{"id": 1, "status": "В резерв", "score": 7, "key": "hh:1"},
                                        {"id": 2, "status": "Откликнулся", "score": 7, "key": "hh:2"}])
    vt.do_reserve_return(paths, config, ids=[1], today=TODAY)
    got = {(e["id"], e["from"], e["to"], e["source"]) for e in history(paths)}
    assert got == {(1, "В резерв", "Новая", "cli"), (2, "", "Откликнулся", "excel")}


def test_prepare_does_not_open_a_second_wave(paths, config, monkeypatch):
    storage.write_json(paths.state, {**storage.default_state(), "rates": {"USD": 1}, "rates_date": "2000-01-01"})

    def rates_while_another_prepare_runs():
        # Another process opens wave 1 while we wait for the network.
        storage.write_json(paths.state, {**storage.load_state(paths), "wave": 1, "next_id": 50})
        storage.write_json(paths.wave, {"wave": 1, "started": "x", "selected": [], "done": [], "finished": False})
        return {"USD": 80.0}

    report = vt.do_prepare(paths, config, TODAY, fetch_rates=rates_while_another_prepare_runs)
    assert report["resume"] is True and report["wave"] == 1
    assert storage.load_state(paths)["next_id"] == 50  # the other process's state is kept


def test_lock_key_ignores_path_spelling(paths, config, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    other = storage.Paths(Path("."), config)  # relative spelling of the same folder
    with storage.workbook_lock(paths, timeout=1):
        with storage.workbook_lock(other, timeout=1):
            pass
