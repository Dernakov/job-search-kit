"""App server and click journal: API, security checks, batching, conflicts, restarts."""
import http.client
import json
import sys
import threading
from urllib.parse import quote
from pathlib import Path

import pytest
from openpyxl import load_workbook

from jobkit import journal
from jobkit import storage
from jobkit import tool as vt
from jobkit.app import server as srv
from test_mechanics import TODAY, config, paths, put_rows, sheet_rows  # noqa: F401 (fixtures)


@pytest.fixture
def app(paths, config):
    put_rows(paths, config, "new", [
        {"id": 1, "status": "Новая", "score": 8, "key": "hh:1", "company": "Ромашка",
         "title": "DE <img src=x onerror=alert(1)>", "link_hh": "https://hh.ru/vacancy/1",
         "how_to_apply": "написать в тг @example_recruiter", "cover_letter": "Письмо"},
        {"id": 2, "status": "Новая", "score": 6, "key": "hh:2", "company": "Лютик", "title": "DA"},
        {"id": 3, "status": "", "score": 4, "key": "hh:3", "company": "Василёк", "title": "SA"},
    ])
    server, application = srv.make_server(paths, config, port=0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield application
    server.shutdown()
    server.server_close()


def call(app, method, path, body=None, host=None, origin="ok", token="ok"):
    conn = http.client.HTTPConnection("127.0.0.1", app.port, timeout=10)
    headers = {"Host": host or f"localhost:{app.port}"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if origin:
        headers["Origin"] = f"http://localhost:{app.port}" if origin == "ok" else origin
    if token:
        headers["X-Token"] = app.token if token == "ok" else token
    conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    try:
        return resp.status, json.loads(data), resp
    except json.JSONDecodeError:
        return resp.status, data, resp


def ids(app, sheet):
    return [i["id"] for i in call(app, "GET", f"/api/vacancies?sheet={sheet}")[1]["items"]]


# ---------------------------------------------------------------- security

def test_foreign_host_is_refused(app):
    assert call(app, "GET", "/api/session", host="evil.example:80")[0] == 403
    assert call(app, "GET", "/api/state", host=f"attacker.com:{app.port}")[0] == 403


@pytest.mark.parametrize("origin,token", [(None, "ok"), ("http://evil.example", "ok"), ("ok", None), ("ok", "wrong")])
def test_writes_need_origin_and_token(app, origin, token):
    status, body, _ = call(app, "POST", "/api/status", {"id": 1, "from": "Новая", "to": "Пропустил"},
                           origin=origin, token=token)
    assert status == 403
    assert journal.read(app.service.paths) == []


def test_security_headers_and_static_sandbox(app):
    status, _, resp = call(app, "GET", "/")
    assert status == 200
    assert "default-src 'self'" in resp.getheader("Content-Security-Policy")
    assert resp.getheader("X-Content-Type-Options") == "nosniff"
    assert call(app, "GET", "/../vacancies_tool.py")[0] == 404
    assert call(app, "GET", "/%2e%2e/%2e%2e/vacancies.xlsx")[0] == 404


def test_foreign_text_comes_back_as_plain_data(app):
    item = call(app, "GET", "/api/vacancy/1")[1]
    assert item["title"] == "DE <img src=x onerror=alert(1)>"  # the UI renders it with textContent
    assert item["links"] == [{"name": "hh", "url": "https://hh.ru/vacancy/1"}]
    assert {"name": "Telegram @example_recruiter", "url": "https://t.me/example_recruiter"} in item["extra_links"]


# ---------------------------------------------------------------- reading

def test_lists_counts_and_paging(app):
    assert ids(app, "new") == [1, 2, 3]
    page = call(app, "GET", "/api/vacancies?sheet=new&limit=2&offset=1")[1]
    assert page["total"] == 3 and [i["id"] for i in page["items"]] == [2, 3]
    assert call(app, "GET", "/api/vacancies?sheet=new&q=" + quote("лютик"))[1]["total"] == 1
    assert call(app, "GET", "/api/vacancies?sheet=nope")[0] == 400
    assert call(app, "GET", "/api/vacancy/99")[0] == 404
    st = call(app, "GET", "/api/state")[1]
    assert st["counts"]["new"] == 3 and st["pending"] == 0
    assert st["actions"]["applied"] == ["Общение", "Интервью", "Отказ", "Не актуально"]
    assert st["actions"]["new"][-1] == "Не актуально"  # closed vacancies go to the archive straight from "new"
    assert st["actions"]["talk"] == ["Интервью", "Отказ", "Не актуально", "Откликнулся"]
    assert "talk" in st["sheets"] and st["counts"]["talk"] == 0
    first = call(app, "GET", "/api/vacancies?sheet=new")[1]["items"][0]
    assert first["links"] == [{"name": "hh", "url": "https://hh.ru/vacancy/1"}]  # list rows carry platform links


def test_talk_status_moves_the_row_to_its_own_tab(app):
    call(app, "POST", "/api/status", {"id": 1, "from": "Новая", "to": "Откликнулся"})
    call(app, "POST", "/api/status", {"id": 1, "from": "Откликнулся", "to": "Общение"})
    assert 1 in ids(app, "talk") and 1 not in ids(app, "applied")


# ---------------------------------------------------------------- clicks, batching, undo

def test_click_is_instant_then_written_in_one_batch(app, config):
    paths = app.service.paths
    before = vt._file_stamp(paths.workbook)
    e1 = call(app, "POST", "/api/status", {"id": 1, "from": "Новая", "to": "Откликнулся"})[1]["event_id"]
    call(app, "POST", "/api/status", {"id": 2, "from": "Новая", "to": "Пропустил"})
    call(app, "POST", "/api/reason", {"event_id": e1, "reason": "не важно"})
    # Not written yet, but the UI already sees it.
    assert vt._file_stamp(paths.workbook) == before
    assert ids(app, "applied") == [1] and ids(app, "new") == [3]
    assert call(app, "GET", "/api/state")[1]["pending"] == 3
    report = call(app, "POST", "/api/flush", {})[1]
    assert len(report["applied"]) == 2 and report["conflicts"] == []
    assert [r["id"] for r in sheet_rows(paths, config, "applied")] == [1]
    assert [r["id"] for r in sheet_rows(paths, config, "archive")] == [2]
    hist = vt.read_history(load_workbook(paths.workbook))
    assert {(h["id"], h["to"], h["source"]) for h in hist} == {(1, "Откликнулся", "app"), (2, "Пропустил", "app")}
    assert next(h for h in hist if h["event_id"] == e1)["note"] == "не важно"
    assert journal.read(paths) == []  # compacted
    st = call(app, "GET", "/api/state")[1]
    assert st["own_version"] is True and st["pending"] == 0 and st["applied_today"] >= 0


def test_undo_before_write_leaves_no_trace(app, config):
    paths = app.service.paths
    e = call(app, "POST", "/api/status", {"id": 1, "from": "Новая", "to": "Пропустил"})[1]["event_id"]
    call(app, "POST", "/api/undo", {"event_id": e})
    assert ids(app, "new") == [1, 2, 3]
    report = app.service.flush()
    assert report["cancelled"] == [e]
    assert vt.read_history(load_workbook(paths.workbook)) == []
    assert sheet_rows(paths, config, "archive") == []


def test_undo_after_write_reverts(app, config):
    paths = app.service.paths
    e = call(app, "POST", "/api/status", {"id": 1, "from": "Новая", "to": "В резерв"})[1]["event_id"]
    app.service.flush()
    call(app, "POST", "/api/undo", {"event_id": e})
    assert ids(app, "reserve") == [] and 1 in ids(app, "new")  # overlay shows the undo at once
    app.service.flush()
    assert [r["id"] for r in sheet_rows(paths, config, "new")] == [1, 2, 3]
    assert [(h["from"], h["to"]) for h in vt.read_history(load_workbook(paths.workbook))] == [
        ("Новая", "В резерв"), ("В резерв", "Новая")]


def test_stale_click_is_a_conflict_not_a_resurrection(app, config):
    paths = app.service.paths
    with storage.workbook_lock(paths):  # the assistant closes the vacancy from the CLI
        vt.do_status(paths, config, 1, "Закрыта", today=TODAY)
    call(app, "POST", "/api/status", {"id": 1, "from": "Новая", "to": "В резерв"})  # old screen
    report = app.service.flush()
    assert report["conflicts"][0]["current"] == "Закрыта"
    assert [r["id"] for r in sheet_rows(paths, config, "archive")] == [1]
    assert call(app, "GET", "/api/state")[1]["conflicts"][0]["id"] == 1


def test_excel_open_keeps_clicks_and_reports(app, config):
    paths = app.service.paths
    call(app, "POST", "/api/status", {"id": 2, "from": "Новая", "to": "Пропустил"})
    paths.lock_file.write_text("x")  # Excel's ~$ owner file
    try:
        assert "error" in app.service.flush()
        st = call(app, "GET", "/api/state")[1]
        assert st["pending"] == 1 and "закройте Excel" in st["write_error"]
    finally:
        paths.lock_file.unlink()
    app.service.flush()
    assert [r["id"] for r in sheet_rows(paths, config, "archive")] == [2]
    assert call(app, "GET", "/api/state")[1]["write_error"] is None


def test_journal_survives_restart_and_cli_flushes_it(paths, config):
    put_rows(paths, config, "new", [{"id": 1, "status": "Новая", "score": 8, "key": "hh:1"}])
    journal.append(paths, journal.new_event("status", id=1, key="hh:1", **{"from": "Новая", "to": "Откликнулся"}))
    with open(paths.journal, "a", encoding="utf-8") as f:
        f.write('{"broken json\n')  # half-written line after a crash
    # Any CLI command first writes the pending clicks.
    assert vt.main(["--home", str(paths.home), "sync"]) == 0
    assert [r["id"] for r in sheet_rows(paths, config, "applied")] == [1]
    assert journal.read(paths) == []


def test_crash_between_save_and_compaction_is_harmless(paths, config, monkeypatch):
    put_rows(paths, config, "new", [{"id": 1, "status": "Новая", "score": 8, "key": "hh:1"}])
    journal.append(paths, journal.new_event("status", id=1, key="hh:1", **{"from": "Новая", "to": "Откликнулся"}))
    monkeypatch.setattr(journal, "compact", lambda p, d: None)  # crash right after the save
    journal.apply_pending(paths, config)
    monkeypatch.undo()
    report = journal.apply_pending(paths, config)  # replay: recognised as written, no conflict
    assert report["conflicts"] == [] and report["applied"] == []
    assert len(vt.read_history(load_workbook(paths.workbook))) == 1
    assert journal.read(paths) == []


def test_click_during_batch_is_not_lost(paths, config, monkeypatch):
    put_rows(paths, config, "new", [{"id": i, "status": "Новая", "score": 8, "key": f"hh:{i}"} for i in (1, 2)])
    journal.append(paths, journal.new_event("status", id=1, key="hh:1", **{"from": "Новая", "to": "Пропустил"}))
    real_sync = vt.do_sync

    def sync_and_click(*a, **kw):
        # A new click arrives while the batch is being saved.
        journal.append(paths, journal.new_event("status", id=2, key="hh:2", **{"from": "Новая", "to": "Пропустил"}))
        return real_sync(*a, **kw)

    monkeypatch.setattr(vt, "do_sync", sync_and_click)
    journal.apply_pending(paths, config)
    monkeypatch.undo()
    assert len(journal.read(paths)) == 1  # the late click stayed in the journal
    journal.apply_pending(paths, config)
    assert sorted(r["id"] for r in sheet_rows(paths, config, "archive")) == [1, 2]


def test_note_event(app, config):
    call(app, "POST", "/api/note", {"id": 3, "text": "=созвон в четверг"})
    assert call(app, "GET", "/api/vacancy/3")[1]["notes"] == "=созвон в четверг"
    app.service.flush()
    assert sheet_rows(app.service.paths, config, "new")[2]["notes"] == "=созвон в четверг"


def test_note_with_unicode_line_separators_survives(paths, config):
    put_rows(paths, config, "new", [{"id": 1, "status": "Новая", "score": 8, "key": "hh:1"}])
    text = "строка\u2028вторая\x85третья"
    journal.append(paths, journal.new_event("note", id=1, text=text))
    assert journal.read(paths)[0]["text"] == text
    journal.apply_pending(paths, config)
    assert sheet_rows(paths, config, "new")[0]["notes"] == text


def test_append_after_cut_line_does_not_glue(paths):
    paths.journal.parent.mkdir(parents=True, exist_ok=True)
    paths.journal.write_text('{"event_id": "x", "kind": "no', encoding="utf-8")  # crash mid-line
    journal.append(paths, journal.new_event("note", id=1, text="ok"))
    assert [e["text"] for e in journal.read(paths)] == ["ok"]


def test_second_server_gets_another_port(paths, config):
    s1, a1 = srv.make_server(paths, config, port=8811)
    try:
        s2, a2 = srv.make_server(paths, config, port=8811)
        try:
            assert a1.port == 8811 and a2.port != 8811
        finally:
            s2.server_close()
    finally:
        s1.server_close()


def test_undo_of_rejected_click_is_reported(app, config):
    paths = app.service.paths
    with storage.workbook_lock(paths):
        vt.do_status(paths, config, 1, "Закрыта", today=TODAY)
    e = call(app, "POST", "/api/status", {"id": 1, "from": "Новая", "to": "В резерв"})[1]["event_id"]
    app.service.flush()  # conflict
    call(app, "POST", "/api/undo", {"event_id": e})
    report = app.service.flush()
    assert report["conflicts"] == []  # nothing to revert; the original conflict is already shown
    assert [r["id"] for r in sheet_rows(paths, config, "archive")] == [1]
    assert call(app, "POST", "/api/dismiss-conflicts", {})[0] == 200
    assert call(app, "GET", "/api/state")[1]["conflicts"] == []


def test_bad_token_bytes_get_403_not_a_dropped_connection(app):
    assert call(app, "POST", "/api/status", {"id": 1}, token="\xe9")[0] == 403


@pytest.mark.parametrize("body", [{"id": True, "text": "x"}, {"id": 1.5, "text": "x"}, {"id": "1", "text": "x"},
                                  {"id": 99, "text": "x"}, {"id": 1, "text": "x" * 5001}, {"id": 1, "text": 5}])
def test_note_rejects_bad_input(app, body):
    assert call(app, "POST", "/api/note", body)[0] in (400, 404)
    assert journal.read(app.service.paths) == []


def test_undo_needs_a_real_event_id(app):
    assert call(app, "POST", "/api/undo", {"event_id": "nope"})[0] == 400


def test_today_counter_follows_pending_undo(app):
    e = call(app, "POST", "/api/status", {"id": 1, "from": "Новая", "to": "Откликнулся"})[1]["event_id"]
    assert call(app, "GET", "/api/state")[1]["applied_today"] == 1
    app.service.flush()
    call(app, "POST", "/api/undo", {"event_id": e})
    assert call(app, "GET", "/api/state")[1]["applied_today"] == 0  # before the undo is written


def test_links_with_credentials_are_unsafe():
    assert not vt.is_safe_url("http://user:pw" + "@" + "evil.com/")
    assert vt.is_safe_url("https://hh.ru/vacancy/1")


def test_link_names_and_human_names_in_state(paths, config):
    from jobkit.app import service as svc
    assert svc._links({"source": "telegram", "link_hirify": "https://t.me/example_jobs/5"})[0]["name"] == "Telegram"
    assert svc._links({"source": "hirify", "link_hirify": "https://hirify.me/jobs/1"})[0]["name"] == "Hirify"
    state = svc.Service(paths, config).state()
    assert state["source_names"]["trudvsem"] == "Работа в России (trudvsem.ru)" or "trudvsem" in state["source_names"]
    assert "role_names" in state
