"""Stage 2 tests: sync, status, lock, backups, dedup, queue, select, write, resume, rules."""

import json
from datetime import date, timedelta

import pytest
from openpyxl import load_workbook

from jobkit import rules
from jobkit import storage
from jobkit import tool as vt

TODAY = date(2026, 12, 11)
RATES = {"RUB": 1.0, "USD": 80.0, "EUR": 90.0, "BYN": 25.0, "KZT": 0.16}
FACTS = "Витрина около 12 млн строк. Отчёт: около 4 часов вручную, после — 10 минут. Сверка 1 час."
# Fictional test profile: signature token and role priorities of a made-up candidate.
TEST_PROFILE = {
    "schema_version": 1,
    "blacklist_companies": ["Vektor", "Вектор", "Вектор Софт"],
    "priority": {"role": {"DE": 1, "DA": 2, "SA": 3, "BA": 3}},
    "salary": {"currency": "USD", "floor": 1200, "target": 1500},
    "letter": {"channels": {"hh": {"must_contain": ["@example_candidate"]},
                            "email": {"must_contain": ["@example_candidate"]}}},
}


# ---------------------------------------------------------------- fixtures

@pytest.fixture
def config():
    return vt.load_config(profile=TEST_PROFILE)


@pytest.fixture
def paths(tmp_path, config):
    p = storage.Paths(tmp_path, config)
    vt.create_workbook(p.workbook, config)
    p.facts.write_text(FACTS, encoding="utf-8")
    return p


def letter(extra=""):
    base = ("Здравствуйте! Увидел у вас задачу по развитию хранилища и сразу узнал свою работу. "
            "В компании «Василёк» я строил витрины в PostgreSQL, самая большая — около 12 млн строк в месяц, "
            "и отвечал за их загрузку через Airflow. Ещё автоматизировал сверку двух хранилищ: "
            "раньше она занимала 1 час ручной работы, скрипт делает её за 10 минут.\n\n"
            "В розничной сети перевёл ручные отчёты на автоматическую сборку: было около 4 часов, "
            "стало 10 минут на проверку. Буду рад обсудить задачи команды и рассказать подробнее. ")
    text = base + extra
    return text + "\n\nАлекс, Telegram @example_candidate"


def candidate(key, company="Ромашка", title="Data Engineer", geo=1, role="DE", fmt="удалёнка", **kw):
    c = {"key": key, "source": key.split(":")[0], "url": f"https://example.com/{key}", "title": title,
         "company": company, "geo": geo, "role": role, "format_code": fmt, "coarse_score": 7}
    c.update(kw)
    return c


def batch_item(key, score=8, **kw):
    item = {"key": key, "company": "Ромашка", "title": "Data Engineer",
            "components": {"role": score, "conditions": score, "company": score},
            "source": "hh", "resume": "DE", "cover_letter": letter(),
            "links": {"hh": f"https://hh.ru/vacancy/{key.split(':')[1]}"}}
    item.update(kw)
    return item


def put_rows(paths, config, sheet_code, rows):
    wb = load_workbook(paths.workbook)
    vt.rewrite_sheet(wb[config["sheets"][sheet_code]], sheet_code, rows, config)
    wb.save(paths.workbook)


def sheet_rows(paths, config, sheet_code):
    return vt.read_rows(load_workbook(paths.workbook)[config["sheets"][sheet_code]])


def start_wave(paths, config, cands):
    state = storage.default_state()
    state["rates"], state["rates_date"] = RATES, TODAY.isoformat()
    storage.write_json(paths.state, state)
    vt.do_prepare(paths, config, TODAY, fetch_rates=lambda: RATES)
    storage.write_json(paths.candidates, cands)
    vt.do_dedup(paths, config, TODAY)
    return vt.do_select(paths, config, today=TODAY)


# ---------------------------------------------------------------- sync and status

@pytest.mark.parametrize("status,target", [
    ("Откликнулся", "applied"), ("Интервью", "interview"), ("Оффер", "interview"),
    ("Отказ", "rejected"), ("Не актуально", "archive"), ("Пропустил", "archive"), ("Закрыта", "archive"),
])
def test_status_moves_row_and_keeps_notes(paths, config, status, target):
    put_rows(paths, config, "new", [{"id": 1, "company": "А", "score": 7, "status": status,
                                     "notes": "моя заметка", "key": "hh:1",
                                     "link_hh": "https://hh.ru/vacancy/1"}])
    report = vt.do_sync(paths, config, TODAY)
    assert report["moved"] == [{"id": 1, "from": "new", "to": target}]
    assert sheet_rows(paths, config, "new") == []
    row = sheet_rows(paths, config, target)[0]
    assert row["notes"] == "моя заметка"
    assert row["link_hh"] == "https://hh.ru/vacancy/1"
    if target in vt.OUTCOME_SHEETS:
        assert row["outcome"] == f"{status}, 11.12.2026"


def test_new_status_or_empty_returns_row(paths, config):
    put_rows(paths, config, "archive", [{"id": 1, "status": "Новая", "score": 5, "key": "hh:1"},
                                        {"id": 2, "status": None, "score": 6, "key": "hh:2"}])
    vt.do_sync(paths, config, TODAY)
    assert [r["id"] for r in sheet_rows(paths, config, "new")] == [2, 1]  # sorted by score
    assert sheet_rows(paths, config, "archive") == []


def test_unknown_status_stays_and_is_reported(paths, config):
    put_rows(paths, config, "new", [{"id": 1, "status": "Думаю", "key": "hh:1"}])
    report = vt.do_sync(paths, config, TODAY)
    assert report["unknown_status"] == [{"id": 1, "status": "Думаю"}]
    assert len(sheet_rows(paths, config, "new")) == 1


def test_status_command_by_id(paths, config):
    put_rows(paths, config, "new", [{"id": 5, "company": "Б", "status": "Новая", "key": "hh:5"}])
    vt.do_status(paths, config, 5, "Отказ", note="написали в TG", today=TODAY)
    row = sheet_rows(paths, config, "rejected")[0]
    assert row["status"] == "Отказ" and row["notes"] == "написали в TG"
    with pytest.raises(KeyError):
        vt.do_status(paths, config, 99, "Отказ")
    with pytest.raises(ValueError):
        vt.do_status(paths, config, 5, "Супер")


# ---------------------------------------------------------------- lock

def test_lock_file_blocks(paths, config):
    paths.lock_file.write_text("x")
    with pytest.raises(storage.WorkbookLocked):
        vt.do_sync(paths, config, TODAY)


def test_open_in_excel_blocks(paths, config, monkeypatch):
    real_open = storage.os.open

    def fake_open(path, flags, *a):
        if str(path) == str(paths.workbook):
            raise PermissionError("in use")
        return real_open(path, flags, *a)

    monkeypatch.setattr(storage.os, "open", fake_open)
    with pytest.raises(storage.WorkbookLocked):
        vt.do_sync(paths, config, TODAY)


def test_lock_appearing_during_save_keeps_old_file(paths, config, monkeypatch):
    put_rows(paths, config, "new", [{"id": 1, "status": "Отказ", "key": "hh:1"}])
    before = paths.workbook.read_bytes()
    calls = {"n": 0}
    real = storage.check_unlocked

    def second_call_locked(p):
        calls["n"] += 1
        if calls["n"] >= 3:  # open, save-before, save-after-tmp
            raise storage.WorkbookLocked("Excel opened meanwhile")
        real(p)

    monkeypatch.setattr(storage, "check_unlocked", second_call_locked)
    with pytest.raises(storage.WorkbookLocked):
        vt.do_sync(paths, config, TODAY)
    assert paths.workbook.read_bytes() == before
    assert not paths.workbook.with_suffix(".tmp.xlsx").exists()


# ---------------------------------------------------------------- backups

def test_wave_backup_not_pushed_out_by_batches(paths, config):
    storage.write_json(paths.state, storage.default_state())
    wave_dir = storage.backup(paths, "wave", 10)
    for _ in range(8):
        storage.backup(paths, "batch", 5)
    assert wave_dir.exists()
    assert {p.name for p in wave_dir.iterdir()} == {"vacancies.xlsx", "state.json"}
    assert len(list((paths.backups / "batch").iterdir())) == 5


# ---------------------------------------------------------------- blacklist, dedup, merge

@pytest.mark.parametrize("company,hit", [
    ("Vektor", True), ("ООО «Вектор Софт»", True), ("Vektor Group", True), ("vektor", True),
    ("Vektorius Games", False), ("Ромашка", False), (None, False),
])
def test_blacklist_by_company_only(company, hit):
    assert rules.is_blacklisted(company, ["Vektor", "Вектор", "Вектор Софт"]) is hit


def test_dedup_drops_blacklisted_known_and_repeats(paths, config):
    put_rows(paths, config, "new", [{"id": 1, "company": "Старая", "key": "hh:1"}])
    state = storage.default_state()
    state["skipped"] = [{"key": "hh:2", "reason": "junk", "date": "2026-12-01"}]
    storage.write_json(paths.state, state)
    storage.write_json(paths.candidates, [
        candidate("hh:1"), candidate("hh:2"), candidate("hh:3", company="Vektor"),
        # The blacklisted name only in the text: must stay
        candidate("hh:4", company="Ромашка", title="DE (ex-Vektor team)"),
        candidate("hh:4"), candidate("hh:5", title=""),
    ])
    report = vt.do_dedup(paths, config, TODAY)
    assert report["blacklisted"] == 1
    assert report["known"] == 3  # hh:1 in table, hh:2 skipped, hh:4 repeated
    assert report["added"] == 1
    assert report["errors"] == [{"key": "hh:5", "problems": ["нет поля title"]}]
    assert [c["key"] for c in storage.load_state(paths)["queue"]] == ["hh:4"]
    assert not paths.candidates.exists()


def test_merge_suggestion_and_merge(paths, config):
    storage.write_json(paths.state, storage.default_state())
    storage.write_json(paths.candidates, [
        candidate("hh:10", company="ООО «Ромашка»", title="Data Engineer"),
        candidate("habr:20", company="Romashka", title="Data engineer"),
    ])
    report = vt.do_dedup(paths, config, TODAY)
    assert report["merge_suggestions"][0]["keys"] == ["hh:10", "habr:20"]
    vt.do_merge(paths, "hh:10", "habr:20")
    queue = storage.load_state(paths)["queue"]
    assert len(queue) == 1
    assert queue[0]["also_keys"] == ["habr:20"]
    assert queue[0]["extra_links"] == {"habr": "https://example.com/habr:20"}


def test_dedup_flags_company_history(paths, config):
    put_rows(paths, config, "rejected", [{"id": 1, "company": "Ромашка", "title": "DE",
                                          "status": "Отказ", "outcome": "Отказ, 01.12.2026", "key": "hh:1"}])
    storage.write_json(paths.state, storage.default_state())
    storage.write_json(paths.candidates, [candidate("hh:2", company="ООО Ромашка")])
    vt.do_dedup(paths, config, TODAY)
    cand = storage.load_state(paths)["queue"][0]
    assert cand["history"][0]["rejected_before"][0]["date"] == "2026-12-01"


# ---------------------------------------------------------------- queue and select

def test_select_orders_by_priority_and_expires(paths, config):
    old = (TODAY - timedelta(days=20)).isoformat()
    picked = start_wave(paths, config, [
        candidate("hh:1", geo=4, role="DE", fmt="удалёнка"),
        candidate("hh:2", geo=1, role="BA", fmt="офис"),
        candidate("hh:3", geo=1, role="DE", fmt="офис"),
        candidate("hh:4", geo=1, role="DE", fmt="удалёнка"),
        candidate("hh:5", geo=2, role="DA", fmt="удалёнка"),
        candidate("hh:6", geo=4, role="DE", published=old),   # 20 days, not the home city: expired
        candidate("hh:7", geo=1, role="DA", published=old),   # 20 days, home city: still fine
    ])
    keys = [c["key"] for c in picked["selected"]]
    assert keys == ["hh:4", "hh:3", "hh:7", "hh:2", "hh:5", "hh:1"]
    assert picked["expired"] == 1
    assert storage.load_state(paths)["skipped"][-1]["reason"] == "expired"


def test_select_respects_limit(paths, config):
    start_wave(paths, config, [])
    storage.write_json(paths.candidates, [candidate(f"hh:{i}") for i in range(5)])
    vt.do_dedup(paths, config, TODAY)
    assert len(vt.do_select(paths, config, limit=3, today=TODAY)["selected"]) == 3
    assert len(vt.do_select(paths, config, limit=3, today=TODAY)["selected"]) == 0
    assert storage.load_state(paths)["queue"].__len__() == 2


# ---------------------------------------------------------------- validate, write, resume

def test_write_assigns_ids_scores_and_links(paths, config):
    start_wave(paths, config, [candidate("hh:1"), candidate("hh:2"), candidate("hh:3")])
    storage.write_json(paths.batch, [
        batch_item("hh:1", score=9),
        batch_item("hh:2", score=4, salary={"min": 100000, "max": 110000, "currency": "RUB", "gross": True}),
        {"key": "hh:3", "skip": "repeat of rejection"},
    ])
    report = vt.do_write(paths, config, TODAY)
    counts = {k: report[k] for k in ("written", "already_present", "skipped", "remaining")}
    assert counts == {"written": 2, "already_present": [], "skipped": 1, "remaining": 0}
    assert any("me/resumes" in w for w in report["warnings"])
    rows = sheet_rows(paths, config, "new")
    assert [(r["id"], r["score"]) for r in rows] == [(1, 9.0), (2, 3.0)]  # 4 - 1.0 salary penalty
    assert rows[0]["link_hh"] == "https://hh.ru/vacancy/1"
    assert rows[0]["status"] == "Новая" and rows[0]["wave"] == 1
    # 110000 RUB gross * 0.87 / 80 = 1196 $ net: below 1200, penalty 1.0
    assert rows[1]["salary"].startswith("1 088–1 196 $ на руки") and "до налогов" in rows[1]["salary"]
    state = storage.load_state(paths)
    assert state["next_id"] == 3
    assert state["skipped"][-1]["reason"] == "repeat of rejection"
    assert not paths.batch.exists()
    assert vt.do_finish(paths)["skipped_as_repeat"][0]["key"] == "hh:3"


def test_problems_block_whole_batch(paths, config):
    start_wave(paths, config, [candidate("hh:1"), candidate("hh:2")])
    bad = batch_item("hh:2", cover_letter=letter("Сэкономил 40 часов в неделю. "))
    storage.write_json(paths.batch, [batch_item("hh:1"), bad, batch_item("hh:9")])
    report = vt.do_write(paths, config, TODAY)
    assert report["written"] == 0
    assert "числа не из фактов и не из вакансии: 40" in report["problems"]["hh:2"][0]
    assert report["problems"]["hh:9"] == ["ключа нет в отборе этой волны"]
    assert sheet_rows(paths, config, "new") == []
    assert paths.batch.exists()


def test_crash_after_write_before_marking_does_not_duplicate(paths, config, monkeypatch):
    start_wave(paths, config, [candidate("hh:1"), candidate("hh:2")])
    storage.write_json(paths.batch, [batch_item("hh:1"), batch_item("hh:2")])

    real_write_json = storage.write_json

    def crash_on_state(path, data):
        if path == paths.state:
            raise OSError("power cut")
        real_write_json(path, data)

    monkeypatch.setattr(storage, "write_json", crash_on_state)
    with pytest.raises(OSError):
        vt.do_write(paths, config, TODAY)
    monkeypatch.setattr(storage, "write_json", real_write_json)

    # The wave is still open and resumes; the batch is still there.
    resume = vt.do_prepare(paths, config, TODAY, fetch_rates=lambda: RATES)
    assert resume["resume"] is True and resume["batch_pending"] is True
    report = vt.do_write(paths, config, TODAY)
    assert report["written"] == 0
    assert sorted(report["already_present"]) == ["hh:1", "hh:2"]
    assert len(sheet_rows(paths, config, "new")) == 2
    assert report["remaining"] == 0


def test_finish_returns_unprocessed_to_queue(paths, config):
    start_wave(paths, config, [candidate("hh:1"), candidate("hh:2")])
    storage.write_json(paths.batch, [batch_item("hh:1")])
    vt.do_write(paths, config, TODAY)
    report = vt.do_finish(paths)
    assert report["returned_to_queue"] == 1
    assert [c["key"] for c in storage.load_state(paths)["queue"]] == ["hh:2"]
    assert vt.do_prepare(paths, config, TODAY, fetch_rates=lambda: RATES)["wave"] == 2


def test_prepare_survives_rates_failure(paths, config):
    def broken():
        raise OSError("no network")
    report = vt.do_prepare(paths, config, TODAY, fetch_rates=broken)
    assert report["warnings"] and "курсы ЦБ не обновлены" in report["warnings"][0]
    assert (paths.backups / "wave").exists()


# ---------------------------------------------------------------- rules

def test_score_formula_and_penalties(config):
    comps = {"role": 8, "conditions": 6, "company": 7}
    assert rules.compute_score(comps, [], config) == 7.4  # 4.8 + 1.5 + 1.05 = 7.35 -> 7.4
    assert rules.compute_score(comps, ["english_vacancy", "level_mismatch"], config) == 6.4
    assert rules.compute_score({"role": 1, "conditions": 1, "company": 1}, ["region_locked"], config) == 1
    with pytest.raises(KeyError):
        rules.compute_score(comps, ["typo"], config)


@pytest.mark.parametrize("salary,top", [
    ({"min": 200000, "max": 250000, "currency": "RUB", "gross": True}, round(250000 * 0.87 / 80)),
    ({"min": 200000, "max": 250000, "currency": "RUB", "gross": False}, round(250000 / 80)),
    ({"min": 4000, "max": None, "currency": "BYN", "gross": True}, round(4000 * 0.87 * 25 / 80)),
    ({"min": 1000000, "max": 1500000, "currency": "KZT", "gross": True}, round(1500000 * 0.80 * 0.16 / 80)),
    ({"min": 2000, "max": 3500, "currency": "USD", "gross": True}, 3500),
])
def test_tax_factors_and_conversion(config, salary, top):
    assert rules.net_salary(salary, RATES, config)["top"] == top


def test_salary_flags_and_only_min(paths, config):
    start_wave(paths, config, [candidate("hh:1")])
    storage.write_json(paths.batch, [batch_item(
        "hh:1", salary={"min": 1300, "max": None, "currency": "USD", "gross": False})])
    vt.do_write(paths, config, TODAY)
    row = sheet_rows(paths, config, "new")[0]
    assert row["score"] == 7.6  # 8 - 0.4
    assert "верх вилки не указан" in row["cons"]


def test_letter_checks(config):
    lc = config["letter"]
    assert rules.letter_problems(letter(), FACTS, lc) == []
    probs = rules.letter_problems("Уважаемый HR! " + letter("Ускорил на 70%. "), FACTS, lc)
    assert any("70" in p for p in probs)
    assert any("уважаем" in p for p in probs)
    short = rules.letter_problems("Коротко.", FACTS, lc)
    assert any("длина" in p for p in short) and any("@example_candidate" in p for p in short)
    assert any("абзаца" in p for p in short)


def test_letter_channels(config):
    lc = config["letter"]
    tg = "Здравствуйте! Откликаюсь на Data Engineer: вёл витрины на PostgreSQL, самая большая — около 12 млн строк в месяц. Живу в этом городе, подходят удалёнка, гибрид или офис. Резюме прикладываю, буду рад созвониться."
    assert rules.letter_problems(tg, FACTS, lc, channel="telegram") == []
    assert any("длина" in p for p in rules.letter_problems(tg, FACTS, lc, channel="hh"))
    assert any("канал" in p for p in rules.letter_problems(tg, FACTS, lc, channel="fax"))
    assert any("длина" in p for p in rules.letter_problems(letter(), FACTS, lc, channel="telegram"))


def test_letter_numbers_may_come_from_vacancy(config):
    lc = config["letter"]
    text = letter("Вижу, что нужен опыт от 3 лет. ")
    assert any("3" in p for p in rules.letter_problems(text, FACTS, lc))
    assert rules.letter_problems(text, FACTS, lc, vacancy_text="Опыт работы от 3 лет") == []


def test_resume_numbers_count_as_facts(paths, config):
    paths.resumes.mkdir()
    (paths.resumes / "de-ru.md").write_text("Вёл 25+ витрин.", encoding="utf-8")
    start_wave(paths, config, [candidate("hh:1")])
    storage.write_json(paths.batch, [batch_item("hh:1", cover_letter=letter("Сам вёл 25 витрин. "))])
    assert vt.do_write(paths, config, TODAY)["written"] == 1


def test_parse_cbr_rates():
    xml = ('<?xml version="1.0" encoding="windows-1251"?><ValCurs Date="11.12.2026">'
           '<Valute><CharCode>USD</CharCode><Nominal>1</Nominal><Value>80,5</Value></Valute>'
           '<Valute><CharCode>KZT</CharCode><Nominal>100</Nominal><Value>16,0</Value></Valute></ValCurs>')
    rates = rules.parse_cbr_rates(xml)
    assert rates == {"RUB": 1.0, "USD": 80.5, "KZT": 0.16}


def test_parse_cbr_rates_from_cp1251_bytes():
    xml = ('<?xml version="1.0" encoding="windows-1251"?><ValCurs Date="11.12.2026">'
           '<Valute><CharCode>BYN</CharCode><Nominal>1</Nominal><Name>Белорусский рубль</Name>'
           '<Value>27,378</Value></Valute>'
           '<Valute><CharCode>USD</CharCode><Nominal>1</Nominal><Value>80</Value></Valute>'
           '</ValCurs>').encode("windows-1251")
    assert rules.parse_cbr_rates(xml)["BYN"] == 27.378



# ---------------------------------------------------------------- review round 1 fixes

def test_sync_without_moves_does_not_touch_file(paths, config):
    put_rows(paths, config, "applied", [{"id": 1, "status": "Откликнулся", "key": "hh:1"}])
    before = paths.workbook.stat().st_mtime_ns
    report = vt.do_sync(paths, config, TODAY)
    assert report["changed_sheets"] == []
    assert paths.workbook.stat().st_mtime_ns == before


def test_sync_rewrites_only_changed_sheets(paths, config):
    put_rows(paths, config, "new", [{"id": 1, "status": "Отказ", "key": "hh:1"}])
    put_rows(paths, config, "applied", [{"id": 2, "status": "Откликнулся", "key": "hh:2"}])
    wb = load_workbook(paths.workbook)
    wb[config["sheets"]["applied"]].row_dimensions[2].height = 77  # user formatting
    wb.save(paths.workbook)
    report = vt.do_sync(paths, config, TODAY)
    assert report["changed_sheets"] == ["new", "rejected"]
    assert load_workbook(paths.workbook)[config["sheets"]["applied"]].row_dimensions[2].height == 77


def test_finish_twice_after_crash_does_not_duplicate_queue(paths, config, monkeypatch):
    start_wave(paths, config, [candidate("hh:1"), candidate("hh:2")])
    real = storage.write_json

    def crash_on_wave(path, data):
        if path == paths.wave:
            raise OSError("power cut")
        real(path, data)

    monkeypatch.setattr(storage, "write_json", crash_on_wave)
    with pytest.raises(OSError):
        vt.do_finish(paths)
    monkeypatch.setattr(storage, "write_json", real)
    vt.do_finish(paths)
    assert sorted(c["key"] for c in storage.load_state(paths)["queue"]) == ["hh:1", "hh:2"]


def test_skips_logged_once_after_crash(paths, config, monkeypatch):
    start_wave(paths, config, [candidate("hh:1")])
    storage.write_json(paths.batch, [{"key": "hh:1", "skip": "repeat"}])
    real = storage.write_json

    def crash_on_wave(path, data):
        if path == paths.wave:
            raise OSError("power cut")
        real(path, data)

    monkeypatch.setattr(storage, "write_json", crash_on_wave)
    with pytest.raises(OSError):
        vt.do_write(paths, config, TODAY)
    monkeypatch.setattr(storage, "write_json", real)
    vt.do_write(paths, config, TODAY)
    assert [s["key"] for s in storage.load_state(paths)["skipped"]] == ["hh:1"]


@pytest.mark.parametrize("bad", [
    {"geo": "x"}, {"geo": 9}, {"geo": True}, {"published": "вчера"}, {"key": "hh: 1"},
    {"also_keys": "habr:1"}, {"role": "QA"}, {"format_code": "вахта"}, {"url": "javascript:x"},
    {"coarse_score": "high"},
])
def test_bad_candidates_do_not_poison_queue(paths, config, bad):
    storage.write_json(paths.state, storage.default_state())
    storage.write_json(paths.candidates, [{**candidate("hh:1"), **bad}, candidate("hh:2")])
    report = vt.do_dedup(paths, config, TODAY)
    assert report["added"] == 1 and len(report["errors"]) == 1
    vt.do_prepare(paths, config, TODAY, fetch_rates=lambda: RATES)
    assert [c["key"] for c in vt.do_select(paths, config, today=TODAY)["selected"]] == ["hh:2"]


def test_replace_permission_error_becomes_locked(paths, config, monkeypatch):
    put_rows(paths, config, "new", [{"id": 1, "status": "Отказ", "key": "hh:1"}])

    def denied(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr(vt.os, "replace", denied)
    with pytest.raises(storage.WorkbookLocked):
        vt.do_sync(paths, config, TODAY)


def test_broken_workbook_is_a_clear_error(paths, config):
    paths.workbook.write_bytes(b"not a zip")
    with pytest.raises(ValueError, match="повреждён"):
        vt.do_sync(paths, config, TODAY)


def test_merged_keys_survive_even_if_batch_forgets_them(paths, config):
    start_wave(paths, config, [])
    storage.write_json(paths.candidates, [candidate("hh:1"), candidate("habr:2")])
    vt.do_dedup(paths, config, TODAY)
    vt.do_merge(paths, "hh:1", "habr:2")
    vt.do_select(paths, config, today=TODAY)
    storage.write_json(paths.batch, [batch_item("hh:1")])  # no also_keys here
    vt.do_write(paths, config, TODAY)
    assert sheet_rows(paths, config, "new")[0]["key"] == "hh:1 habr:2"
    # The same vacancy found again on Habr is known now.
    storage.write_json(paths.candidates, [candidate("habr:2")])
    assert vt.do_dedup(paths, config, TODAY)["known"] == 1


def test_lead_becomes_skip_not_blocker(paths, config):
    start_wave(paths, config, [candidate("hh:1"), candidate("hh:2")])
    storage.write_json(paths.batch, [batch_item("hh:1"), batch_item("hh:2", flags=["lead"])])
    report = vt.do_write(paths, config, TODAY)
    assert report["written"] == 1 and report["skipped"] == 1


@pytest.mark.parametrize("salary", [
    {"min": 1, "max": 2, "currency": None}, {"min": 5, "max": 1, "currency": "USD"},
    {"min": 1, "max": 2, "currency": "USD", "gross": "false"}, {"min": "много", "currency": "USD"},
    "200k",
])
def test_bad_salary_is_a_problem_not_a_crash(paths, config, salary):
    start_wave(paths, config, [candidate("hh:1")])
    storage.write_json(paths.batch, [batch_item("hh:1", salary=salary)])
    report = vt.do_write(paths, config, TODAY)
    assert report["written"] == 0 and "зарплата" in report["problems"]["hh:1"][0]


def test_bad_published_date_is_a_problem(paths, config):
    start_wave(paths, config, [candidate("hh:1")])
    storage.write_json(paths.batch, [batch_item("hh:1", published="11 декабря")])
    assert "published" in vt.do_write(paths, config, TODAY)["problems"]["hh:1"][0]


def test_drop_moves_candidate_to_skip_log(paths, config):
    storage.write_json(paths.state, storage.default_state())
    storage.write_json(paths.candidates, [candidate("hh:1")])
    vt.do_dedup(paths, config, TODAY)
    vt.do_drop(paths, "hh:1", "duplicate of row 5", TODAY)
    state = storage.load_state(paths)
    assert state["queue"] == [] and state["skipped"][0]["reason"] == "duplicate of row 5"


def test_cbr_without_rates_is_rejected_but_usd_is_not_required():
    with pytest.raises(ValueError):
        rules.parse_cbr_rates('<ValCurs></ValCurs>')
    xml = '<ValCurs><Valute><CharCode>EUR</CharCode><Nominal>1</Nominal><Value>90</Value></Valute></ValCurs>'
    assert rules.parse_cbr_rates(xml) == {"RUB": 1.0, "EUR": 90.0}


def test_digits_in_links_are_not_claims(config):
    lc = config["letter"]
    tg = ("Здравствуйте! Откликаюсь на https://hh.ru/vacancy/100000001 — вёл витрины на PostgreSQL, "
          "самая большая около 12 млн строк в месяц. Живу в этом городе, офис подходит. "
          "Резюме: hh.ru/resume/0f0f0f0f, буду рад созвониться.")
    assert rules.letter_problems(tg, FACTS, lc, channel="telegram") == []
    assert any("777" in p for p in rules.letter_problems(tg + " Сделал 777 витрин.", FACTS, lc,
                                                         channel="telegram"))


@pytest.mark.parametrize("salary,text", [
    ({"min": 2000, "max": 3500, "currency": "USD", "gross": True}, "2 000–3 500 $ до вычета налогов (как указано)"),
    ({"min": 2000, "max": 3500, "currency": "USD", "gross": False}, "2 000–3 500 $ на руки"),
    ({"min": None, "max": 230000, "currency": "RUB", "gross": False}, "до 2 875 $ на руки (230000 RUB на руки)"),
    ({"min": 1000, "max": 2000, "currency": "EUR", "gross": True},
     "1 125–2 250 $ до вычета налогов (1000–2000 EUR, как указано)"),
])
def test_salary_text_labels(config, salary, text):
    net = rules.net_salary(salary, RATES, config)
    assert rules.salary_text(salary, net) == text


# ---------------------------------------------------------------- reserve ("В резерв")

def test_reserve_status_moves_row_and_back(paths, config):
    put_rows(paths, config, "new", [{"id": 1, "status": "В резерв", "score": 6.5, "key": "hh:1",
                                     "priority": "1-DE-офис", "company": "Ромашка", "title": "DE"},
                                    {"id": 2, "status": "В резерв", "score": 4.0, "key": "hh:2",
                                     "priority": "1-BA-офис", "company": "Лютик", "title": "BA"},
                                    {"id": 3, "status": "В резерв", "score": 7.0, "key": "hh:3",
                                     "priority": "4-DA-удалёнка", "company": "Мак", "title": "DA"}])
    vt.do_sync(paths, config, TODAY)
    assert [r["id"] for r in sheet_rows(paths, config, "reserve")] == [1, 2, 3]
    assert sheet_rows(paths, config, "new") == []

    # Filters: score and role; row 2 (low score) and row 3 (DA) stay.
    report = vt.do_reserve_return(paths, config, min_score=5, role="de", today=TODAY)
    assert report["returned"] == [1]
    new = sheet_rows(paths, config, "new")
    assert [r["id"] for r in new] == [1] and new[0]["status"] == "Новая"
    assert "из резерва 11.12.2026" in new[0]["notes"]
    assert [r["id"] for r in sheet_rows(paths, config, "reserve")] == [2, 3]

    assert vt.do_reserve_return(paths, config, ids=[3], today=TODAY)["returned"] == [3]
    assert [r["id"] for r in sheet_rows(paths, config, "reserve")] == [2]


def test_dedup_marks_reposted_reserve_vacancy(paths, config):
    put_rows(paths, config, "reserve", [{"id": 7, "company": "Ромашка", "title": "Data Engineer",
                                         "status": "В резерв", "key": "hh:7"}])
    storage.write_json(paths.state, storage.default_state())
    # Same company and title under a new id: re-posted, not known by key.
    storage.write_json(paths.candidates, [candidate("hh:8", company="ООО Ромашка")])
    report = vt.do_dedup(paths, config, TODAY)
    assert report["added"] == 1
    cand = storage.load_state(paths)["queue"][0]
    assert {"reserved_before": [{"id": 7, "title": "Data Engineer"}]} in cand["history"]
    sugg = [s for s in report["merge_suggestions"] if "row:7" in s["keys"]]
    assert sugg and sugg[0]["in_reserve"] == [7]


def test_prepare_lists_reserve_for_check(paths, config):
    put_rows(paths, config, "reserve", [{"id": 5, "company": "Ромашка", "title": "DE", "status": "В резерв",
                                         "key": "hh:5", "link_hh": "https://hh.ru/vacancy/5"}])
    state = storage.default_state()
    state["rates"], state["rates_date"] = RATES, TODAY.isoformat()
    storage.write_json(paths.state, state)
    out = vt.do_prepare(paths, config, TODAY, fetch_rates=lambda: RATES)
    assert out["reserve_check"] == [{"id": 5, "company": "Ромашка", "title": "DE",
                                     "links": {"hh": "https://hh.ru/vacancy/5"}}]


def test_relayout_adds_new_sheet(paths, config):
    put_rows(paths, config, "new", [{"id": 1, "status": "Новая", "key": "hh:1", "company": "Ромашка"}])
    wb = load_workbook(paths.workbook)
    del wb[config["sheets"]["reserve"]]  # a workbook made before the reserve sheet existed
    wb.save(paths.workbook)
    with pytest.raises(ValueError, match="relayout"):
        vt.open_workbook(paths, config)
    report = vt.do_relayout(paths, config)
    assert report["created_sheets"] == [config["sheets"]["reserve"]]
    wb = vt.open_workbook(paths, config)
    assert wb.sheetnames == [*config["sheets"].values(), vt.META_SHEET]
    assert [r["id"] for r in vt.read_rows(wb[config["sheets"]["new"]])] == [1]


def test_reserve_return_keeps_user_status_and_checks_role(paths, config):
    put_rows(paths, config, "reserve", [{"id": 1, "status": "Откликнулся", "score": 8, "key": "hh:1",
                                         "priority": "1-DE-офис"},
                                        {"id": 2, "status": "В резерв", "score": 8, "key": "hh:2",
                                         "priority": "1-DE-офис"},
                                        {"id": 3, "status": "В резерв", "score": 4, "key": "hh:3",
                                         "priority": "1-DE-офис"}])
    with pytest.raises(ValueError, match="role"):
        vt.do_reserve_return(paths, config, role="dev", today=TODAY)
    report = vt.do_reserve_return(paths, config, ids=[1, 2, 3], min_score=5, today=TODAY)
    # Row 1: user's "Откликнулся" wins (moved by sync, not returned); row 3 fails the score filter.
    assert report["returned"] == [2]
    assert report["skipped_changed_status"] == [{"id": 1, "status": "Откликнулся"}]
    assert [r["id"] for r in sheet_rows(paths, config, "applied")] == [1]
    assert [r["id"] for r in sheet_rows(paths, config, "reserve")] == [3]
    assert {m["id"] for m in report["sync"]["moved"]} == {1, 2}


# ---------------------------------------------------------------- bulk statuses / apply page

def test_parse_status_summary(config):
    text = "Откликнулся: 8, 12\n\nВ резерв: №3\nкакой-то текст без двоеточия\n"
    assert vt.parse_status_summary(text, config) == {"Откликнулся": [8, 12], "В резерв": [3]}
    with pytest.raises(ValueError, match="Unknown status"):
        vt.parse_status_summary("Откликнулсь: 1", config)
    with pytest.raises(ValueError, match="row number"):
        vt.parse_status_summary("Откликнулся: 1, x", config)
    with pytest.raises(ValueError, match="two statuses"):
        vt.parse_status_summary("Откликнулся: 1\nПропустил: 1", config)
    with pytest.raises(ValueError, match="No"):
        vt.parse_status_summary("", config)


def test_bulk_status_moves_rows(paths, config):
    put_rows(paths, config, "new", [{"id": i, "status": "Новая", "score": 7, "key": f"hh:{i}"} for i in (1, 2, 3)])
    put_rows(paths, config, "applied", [{"id": 4, "status": "Откликнулся", "score": 7, "key": "hh:4"}])
    report = vt.do_bulk_status(paths, config, {"Откликнулся": [1, 9], "Пропустил": [2, 4]}, today=TODAY)
    assert report["updated"] == [1, 2]
    assert report["not_found"] == [9]
    # Row 4 got another status in Excel meanwhile: it is kept and reported.
    assert report["skipped_changed_status"] == [{"id": 4, "status": "Откликнулся", "wanted": "Пропустил"}]
    assert [r["id"] for r in sheet_rows(paths, config, "new")] == [3]
    assert sorted(r["id"] for r in sheet_rows(paths, config, "applied")) == [1, 4]
    assert [r["id"] for r in sheet_rows(paths, config, "archive")] == [2]


def test_statuses_cli(paths, config, capsys):
    put_rows(paths, config, "new", [{"id": 5, "status": "Новая", "score": 7, "key": "hh:5"}])
    summary = paths.home / "summary.txt"
    summary.write_text("Откликнулся: 5\n", encoding="utf-8")
    assert vt.main(["--home", str(paths.home), "statuses", str(summary)]) == 0
    assert json.loads(capsys.readouterr().out)["updated"] == [5]
    summary.write_text("Откликнулсь: 5\n", encoding="utf-8")
    assert vt.main(["--home", str(paths.home), "statuses", str(summary)]) == 1
