"""Mechanical wave helpers: candidates build/score, batch-draft, the text cache, yearly salaries,
`status` without arguments. No network: collectors are replaced with fakes. All data is made up."""
import importlib.util
import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from jobkit import drafts, onboarding, rules, storage, textcache
from jobkit import tool as vt

ROOT = Path(__file__).resolve().parents[1]
TODAY = date.today()
RATES = {"BYN": 1.0, "RUB": 0.035, "USD": 3.0, "EUR": 3.3}
PROFILE = {
    "schema_version": 1,
    "salary": {"currency": "BYN", "floor": 2000, "target": 3000},
    "blacklist_companies": ["Ромашка"],
    "priority": {"role": {"ROP": 1, "DIR": 2}},
}
FACTS = ("# Факты о человеке\n## Опыт\n- Руководитель отдела продаж, ООО Пример, 2019–2026: команда из 12 человек, "
         "план продаж, обучение новичков, CRM.\n## Навыки\n- Переговоры, CRM, отчётность.\n")
LETTER = ("Здравствуйте! Вакансия руководителя отдела продаж совпадает с тем, чем я занимаюсь последние годы: "
          "веду команду продавцов, отвечаю за план продаж и обучаю новичков.\n\n"
          "В нынешней компании я собрал команду из 12 человек, выстроил работу в CRM и еженедельные разборы "
          "сделок, поэтому задачи из описания мне знакомы не понаслышке, а по ежедневной практике.\n\n"
          "Буду рад обсудить, как устроены продажи у вас и чем я могу быть полезен команде. Удобно созвониться "
          "в любой будний день, отвечу быстро.")


def day(n):
    return (TODAY - timedelta(days=n)).isoformat()


def hh_card(vid, title, company, formats=("ON_SITE",), salary=None, area="Минск"):
    return {"id": str(vid), "key": f"hh:{vid}", "href": f"https://rabota.by/vacancy/{vid}", "title": title,
            "company": company, "published": day(2), "area": area, "salary": salary,
            "experience": "between3And6", "work_formats": list(formats)}


@pytest.fixture
def home(isolated_home):
    h = isolated_home
    (h / "profile.json").write_text(json.dumps(PROFILE, ensure_ascii=False), encoding="utf-8")
    (h / "facts.md").write_text(FACTS, encoding="utf-8")
    (h / "resumes").mkdir()
    (h / "resumes" / "rop.md").write_text("# Руководитель отдела продаж\n" + FACTS, encoding="utf-8")
    onboarding.record_sources(h, ["hh"], accept_risk=True)
    return h


@pytest.fixture
def ctx(home):
    config = vt.load_config(home)
    paths = storage.Paths(home, config)
    vt.create_workbook(paths.workbook, config)
    state = storage.default_state()
    state["rates"], state["rates_date"] = RATES, TODAY.isoformat()
    storage.write_json(paths.state, state)
    vt.do_prepare(paths, config, TODAY, fetch_rates=lambda: RATES)
    raw = paths.work / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    rop = [hh_card(1, "Руководитель отдела продаж", "ООО Лютик", ("HYBRID", "ON_SITE"),
                   {"min": 3000, "max": 4000, "currency": "BYN", "gross": False}),
           hh_card(2, "Руководитель отдела продаж (удалённо)", "ООО Василёк", ("REMOTE",),
                   {"min": 150000, "max": None, "currency": "RUB", "gross": True}, area="Москва"),
           hh_card(3, "Менеджер по продажам", "Ромашка")]
    dirs = [hh_card(1, "Руководитель отдела продаж", "ООО Лютик", ("HYBRID",)),  # same vacancy, other query
            hh_card(4, "Коммерческий директор", "ООО Тюльпан", ())]
    (raw / "hh-rop.json").write_text(json.dumps(rop, ensure_ascii=False), encoding="utf-8")
    (raw / "hh-dir.json").write_text(json.dumps(dirs, ensure_ascii=False), encoding="utf-8")
    return paths, config


# ---------------------------------------------------------------- candidates

def test_build_makes_candidates_from_raw_files(ctx):
    paths, config = ctx
    res = drafts.build_candidates(paths, config, ["work/raw/hh-rop.json", "work/raw/hh-dir.json"], geo=1)
    assert res["problems"] == [] and res["added"] == 3
    assert res["blacklisted"] == 1 and res["known_or_repeated"] == 1  # Ромашка; hh:1 found by two queries
    cands = {c["key"]: c for c in storage.read_json(paths.candidates, [])}
    assert set(cands) == {"hh:1", "hh:2", "hh:4"}
    assert cands["hh:1"]["role"] == "ROP" and cands["hh:4"]["role"] == "DIR"  # from the file names
    assert cands["hh:1"]["format_code"] == "гибрид"  # the best of HYBRID / ON_SITE for this person
    assert cands["hh:2"]["format_code"] == "удалёнка" and cands["hh:2"]["source"] == "hh"
    assert cands["hh:1"]["salary"] == {"min": 3000, "max": 4000, "currency": "BYN", "gross": False}
    assert cands["hh:1"]["salary_text"] == "3 000–4 000 BYN на руки"
    assert any("RUB" in c for c in cands["hh:2"]["check"])  # P9: a Russian employer in a Minsk search
    assert any("формат" in c for c in cands["hh:4"]["check"])  # no format on the card: guessed
    assert all(c["coarse_score"] is None for c in cands.values())
    # building again adds nothing: the keys are already among the candidates
    assert drafts.build_candidates(paths, config, ["work/raw/hh-rop.json"], geo=1)["added"] == 0


def test_build_needs_a_role_and_a_known_geo(ctx):
    paths, config = ctx
    (paths.work / "raw" / "hh-misc.json").write_text("[]", encoding="utf-8")
    res = drafts.build_candidates(paths, config, ["work/raw/hh-misc.json"], geo=1)
    assert any("--role" in p for p in res["problems"])
    with pytest.raises(ValueError):
        drafts.build_candidates(paths, config, ["work/raw/hh-rop.json"], geo=9)
    with pytest.raises(ValueError):  # outside the personal folder
        drafts.build_candidates(paths, config, ["../../outside.json"], geo=1, role="ROP")


def test_dedup_waits_for_scores_then_score_file_fills_them(ctx):
    paths, config = ctx
    drafts.build_candidates(paths, config, ["work/raw/hh-rop.json", "work/raw/hh-dir.json"], geo=1)
    with pytest.raises(ValueError, match="coarse_score"):
        vt.do_dedup(paths, config, TODAY)
    assert paths.candidates.exists()  # nothing lost
    res = drafts.score_candidates(paths, config, "# оценки\nhh:1 8\nhh:2 6 geo=3\nhh:4 -\nhh:9 5\nhh:1 x\n")
    assert res["scored"] == 2 and res["removed"] == 1
    assert any("hh:9" in p for p in res["problems"]) and any("строка 6" in p for p in res["problems"])
    cands = {c["key"]: c for c in storage.read_json(paths.candidates, [])}
    assert set(cands) == {"hh:1", "hh:2"} and cands["hh:2"]["geo"] == 3 and "check" not in cands["hh:2"]
    assert drafts.score_candidates(paths, config, "hh:1 8 geo=7")["problems"]  # unknown geo level
    dd = vt.do_dedup(paths, config, TODAY)
    assert dd["added"] == 2 and not dd["errors"]

    sel = vt.do_select(paths, config, today=TODAY)["selected"]
    first = sel[0]
    assert first["key"] == "hh:1" and first["coarse_score"] == 8  # P4: no gluing with candidates
    assert first["salary"]["currency"] == "BYN" and first["format_code"] == "гибрид"
    assert first["published"] and first["location"] == "Минск"


# ---------------------------------------------------------------- batch-draft

def _selected(ctx):
    paths, config = ctx
    drafts.build_candidates(paths, config, ["work/raw/hh-rop.json", "work/raw/hh-dir.json"], geo=1)
    drafts.score_candidates(paths, config, "hh:1 8\nhh:2 7\nhh:4 6\n")
    vt.do_dedup(paths, config, TODAY)
    return vt.do_select(paths, config, today=TODAY)["selected"]


def test_batch_draft_fills_mechanical_fields_and_validates_after_the_agent(ctx):
    paths, config = ctx
    _selected(ctx)
    calls, pauses = [], []

    def fake_fetch(key, url):
        calls.append((key, url))
        if key == "hh:4":
            return {"key": key, "error": "HTTP 404", "closed": True}
        return {"key": key, "url": url, "title": "Руководитель отдела продаж", "company": "ООО Лютик",
                "published": day(1), "location": "Минск",
                "text": "Ищем руководителя отдела продаж. Команда 12 человек. Опишите, как вы мотивируете команду."}

    res = drafts.batch_draft(paths, config, collectors={"hh": fake_fetch}, sleep=pauses.append)
    # order of the selection: remote hh:2 first for this person, then hybrid hh:1, then DIR
    assert res["drafted"] == ["hh:2", "hh:1"] and res["closed"] == ["hh:4"] and res["errors"] == []
    assert len(pauses) == 2 and all(3 <= p <= 6 for p in pauses)  # gray source: gentle pauses
    assert ("hh:1", "https://rabota.by/vacancy/1") in calls
    batch = storage.read_json(paths.batch, [])
    item = next(i for i in batch if i["key"] == "hh:1")
    assert item["priority"] == "1-ROP-гибрид" and item["links"] == {"hh": "https://rabota.by/vacancy/1"}
    assert item["resume"] == "resumes/rop.md"  # the only resume
    assert item["salary"]["currency"] == "BYN" and item["format_location"] == "Гибрид, Минск"
    assert item["published"] == day(1) and "12 человек" in item["vacancy_text"]
    assert {"key": "hh:4", "skip": "закрыта"} in batch
    assert next(i for i in batch if i["key"] == "hh:2")["salary"]["currency"] == "RUB"

    # unfilled drafts do not pass validate
    problems = vt.do_validate(paths, config)["problems"]
    assert "нет поля cover_letter" in problems["hh:1"]
    assert "не заполнены составляющие: role, conditions, company" in problems["hh:1"]

    # the agent fills the judgement fields
    for i in batch:
        if i.get("skip"):
            continue
        i.update(components={"role": 8, "conditions": 7, "company": 7}, pros="команда — как в опыте",
                 cons="CRM не названа", cover_letter=LETTER, how_to_apply="отклик на rabota.by",
                 needs_input="как вы мотивируете команду" if i["key"] == "hh:1" else None)
    storage.write_json(paths.batch, batch)
    report = vt.do_validate(paths, config)
    assert report["problems"] == {}, report["problems"]
    row = next(r for r in report["rows"] if r["key"].startswith("hh:1"))
    assert row["notes"].startswith("Нужен ответ человека: как вы мотивируете команду")
    assert vt.do_write(paths, config, TODAY)["written"] == 2

    # texts were cached: a second draft (e.g. after a crash) does not ask the site again
    assert textcache.load("hh:1", paths.home)["text"].startswith("Ищем")


def test_batch_draft_keeps_existing_items_uses_cache_and_stops_on_errors(ctx):
    paths, config = ctx
    _selected(ctx)
    storage.write_json(paths.batch, [{"key": "hh:1", "pros": "уже начато агентом"}])
    textcache.save("hh:2", {"key": "hh:2", "text": "из кэша"}, paths.home)
    calls = []

    def failing(key, url):
        calls.append(key)
        return {"key": key, "error": "Blocked: captcha"}

    res = drafts.batch_draft(paths, config, collectors={"hh": failing}, sleep=lambda s: None)
    assert res["drafted"] == ["hh:2"] and res["from_cache"] == 1
    assert calls == ["hh:4"]  # hh:1 is already in the batch, hh:2 came from the cache
    batch = storage.read_json(paths.batch, [])
    assert batch[0] == {"key": "hh:1", "pros": "уже начато агентом"}  # the agent's work is kept
    assert textcache.load("hh:4", paths.home) is None  # errors are not cached

    # after a captcha the source is not asked again in the same run
    storage.write_json(paths.batch, [])
    textcache.cache_path("hh:2", paths.home).unlink()
    calls.clear()
    res = drafts.batch_draft(paths, config, collectors={"hh": failing}, sleep=lambda s: None)
    assert calls == ["hh:2"] and len(res["errors"]) == 3  # the first one failed, the others were not asked


def test_batch_draft_needs_an_open_wave_and_known_keys(ctx):
    paths, config = ctx
    _selected(ctx)
    with pytest.raises(KeyError):
        drafts.batch_draft(paths, config, keys=["hh:999"], collectors={"hh": lambda k, u: {}})
    vt.do_finish(paths)
    with pytest.raises(RuntimeError):
        drafts.batch_draft(paths, config)


def test_gray_source_without_consent_is_not_read(ctx, home):
    paths, config = ctx
    _selected(ctx)
    onboarding.record_sources(home, ["habr"])  # hh dropped: no consent any more
    res = drafts.batch_draft(paths, config, sleep=lambda s: None)
    assert res["drafted"] == [] and all("серый" in e["error"] for e in res["errors"])


# ---------------------------------------------------------------- text cache

def test_text_cache_age_errors_and_odd_keys(home):
    now = datetime(2026, 12, 17, 12, 0)
    assert textcache.save("hh:1", {"key": "hh:1", "text": "t"}, home, now=now)
    assert textcache.load("hh:1", home, now=now + timedelta(days=6))["text"] == "t"
    assert textcache.load("hh:1", home, now=now + timedelta(days=8)) is None
    assert not textcache.save("hh:2", {"key": "hh:2", "error": "HTTP 500"}, home)
    assert textcache.cache_path("../..", home) is None or textcache.cache_path("../..", home).parent == \
        textcache.cache_dir(home)
    assert textcache.cache_path("", home) is None
    (textcache.cache_dir(home) / "hh_3.json").write_text("{broken", encoding="utf-8")
    assert textcache.load("hh:3", home) is None


def _load_hh():
    spec = importlib.util.spec_from_file_location("hh_collector", ROOT / "sources" / "hh" / "collector.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_hh_vacancy_command_uses_the_cache(home, monkeypatch, capsys):
    hh = _load_hh()
    calls = []

    def fake_vacancy(vid, host="hh.ru", **kw):
        calls.append((vid, host))
        return {"key": f"hh:{vid}", "url": f"https://{host}/vacancy/{vid}", "text": "текст"}

    monkeypatch.setattr(hh, "vacancy", fake_vacancy)
    assert hh.main(["vacancy", "101", "--host", "rabota.by"]) == 0
    assert hh.main(["vacancy", "101", "--host", "rabota.by"]) == 0
    assert calls == [("101", "rabota.by")]
    assert hh.main(["vacancy", "101", "--fresh"]) == 0 and len(calls) == 2
    assert hh.main(["vacancy", "abc"]) == 1
    assert hh.fetch_text("hh:7", "https://hh.kz/vacancy/7")["url"] == "https://hh.kz/vacancy/7"


def test_hh_strict_keeps_only_titles_with_every_word(home, monkeypatch):
    hh = _load_hh()
    cards = [hh_card(1, "Руководитель отдела продаж", "А"), hh_card(2, "Коммерческий директор по продажам", "Б")]
    def fake_search(*args, report, **kw):
        report["errors"] = []
        return list(cards)

    monkeypatch.setattr(hh, "search", fake_search)
    assert hh.main(["search", "--query", "директор по продажам", "--strict", "--out", "work/raw/x.json"]) == 0
    saved = json.loads((home / "work" / "raw" / "x.json").read_text(encoding="utf-8"))
    assert [c["key"] for c in saved] == ["hh:2"]


# ---------------------------------------------------------------- yearly salary, status summary

def test_yearly_salary_is_turned_into_a_month(home):
    config = vt.load_config(home)
    sal = {"min": 96000, "max": 120000, "currency": "BYN", "gross": False, "period": "year"}
    net = rules.net_salary(sal, RATES, config)
    assert (net["min"], net["max"]) == (8000, 10000)
    assert rules.salary_text(sal, net) == "8 000–10 000 BYN в месяц на руки (96000–120000 BYN в год на руки)"
    with pytest.raises(ValueError):
        rules.net_salary({**sal, "period": "week"}, RATES, config)


def test_status_without_arguments_is_a_summary(ctx, capsys):
    paths, config = ctx
    assert vt.main(["--home", str(paths.home), "status"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["sheets"]["Новые"] == 0 and out["wave"]["finished"] is False
    assert vt.main(["--home", str(paths.home), "status", "5"]) == 1  # a number without a status


# ---------------------------------------------------------------- review follow-ups

def test_strict_understands_the_hh_query_language():
    hh = _load_hh()
    assert hh.strict_match("Директор по продажам", '"директор по продажам" NOT менеджер')
    assert hh.strict_match("Руководитель отдела продаж", "директор OR руководитель")
    assert hh.strict_match("Коммерческий директор", "!директор")
    assert not hh.strict_match("Менеджер по продажам", "директор OR руководитель")


def test_guarded_marks_closed_and_other_errors():
    import io
    import urllib.error

    def raise_http(code):
        def f():
            raise urllib.error.HTTPError("https://x", code, "x", {}, io.BytesIO(b""))
        return f

    assert textcache.guarded("hh:1", raise_http(404)) == {"key": "hh:1", "error": "HTTP 404", "closed": True}
    assert "closed" not in textcache.guarded("hh:1", raise_http(503))
    assert textcache.guarded("hh:1", lambda: (_ for _ in ()).throw(ValueError("captcha")))["error"].startswith(
        "ValueError")


def test_cache_does_not_mix_keys_with_the_same_file_name(home):
    textcache.save("hh:1", {"key": "hh:1", "text": "первая"}, home)
    assert textcache.load("hh_1", home) is None
    assert textcache.load("hh:1", home)["text"] == "первая"


def test_a_crashing_collector_keeps_the_drafts_already_made(ctx):
    paths, config = ctx
    _selected(ctx)
    textcache.save("hh:2", {"key": "hh:2", "text": "из кэша"}, paths.home)

    def broken(key, url):
        raise AttributeError("user collector bug")

    res = drafts.batch_draft(paths, config, collectors={"hh": broken}, sleep=lambda s: None)
    assert res["drafted"] == ["hh:2"] and "AttributeError" in res["errors"][0]["error"]
    assert [i["key"] for i in storage.read_json(paths.batch, [])] == ["hh:2"]


def test_score_line_with_a_mistake_changes_nothing(ctx):
    paths, config = ctx
    drafts.build_candidates(paths, config, ["work/raw/hh-rop.json", "work/raw/hh-dir.json"], geo=1)
    res = drafts.score_candidates(paths, config, "hh:2 6 geo=3 role=NOPE\nhh:1 7\nhh:1 9\nhh:4 5\n")
    cands = {c["key"]: c for c in storage.read_json(paths.candidates, [])}
    assert cands["hh:2"]["geo"] == 1 and cands["hh:2"]["coarse_score"] is None  # nothing half-applied
    assert cands["hh:1"]["coarse_score"] == 7  # the duplicate line is reported, the first one wins
    assert any("уже был" in p for p in res["problems"]) and any("role" in p for p in res["problems"])
    assert cands["hh:4"]["check"]  # scored without a correction: the warning stays for the agent


def test_needs_input_must_be_text(ctx):
    paths, config = ctx
    row, problems = vt.build_row({"key": "hh:1", "company": "А", "title": "Б", "source": "hh", "resume": "r.md",
                                  "components": {"role": 8, "conditions": 7, "company": 7},
                                  "cover_letter": LETTER, "needs_input": ["вопрос"], "keys": ["hh:1"]},
                                 config, RATES, FACTS, 1)
    assert row is None and any("needs_input" in p for p in problems)


def test_getmatch_fetch_text_marks_inactive_offers_closed():
    spec = importlib.util.spec_from_file_location("gm", ROOT / "sources" / "getmatch" / "collector.py")
    gm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gm)
    offer = {"id": 5, "position": "Аналитик", "company": {"name": "А"}, "is_active": False}
    res = gm.fetch_text("getmatch:5", "", fetch=lambda url: json.dumps(offer))
    assert res["closed"] is True and res["key"] == "getmatch:5"


def test_count_and_input_paths_give_clear_errors(ctx):
    paths, config = ctx
    _selected(ctx)
    with pytest.raises(ValueError, match="--count"):
        drafts.batch_draft(paths, config, count=-1)
    res = drafts.build_candidates(paths, config, ["work/raw/nosuch-rop.json"], geo=1)
    assert any("файла нет" in p for p in res["problems"])
    res = drafts.build_candidates(paths, config, ["work/raw"], geo=1, role="ROP")  # a folder, not a file
    assert any("файла нет" in p for p in res["problems"])
    with pytest.raises(ValueError, match="личной папке"):
        drafts.input_file("../../outside.txt")


def test_two_backups_with_the_same_clock_value_both_survive(ctx, monkeypatch):
    paths, config = ctx

    class Frozen(datetime):  # the Windows clock can return the same microseconds twice
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 17, 11, 26, 4, 137226)

    monkeypatch.setattr(storage, "datetime", Frozen)
    first = storage.backup(paths, "batch", 5)
    second = storage.backup(paths, "batch", 5)
    assert first != second and first.exists() and second.exists()
    assert sorted(p.name for p in (paths.backups / "batch").iterdir()) == [first.name, second.name]
