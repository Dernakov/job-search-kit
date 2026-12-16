"""Vertical slice end to end, without network: onboarding of a fictional accountant,
a wave on saved Habr cards, and the result in Job Desk.

Plays the agent's part with fixed answers, so it checks the rails (`next`, checks, wave
commands, the app), not the quality of a real agent's judgement.
"""
import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

from jobkit import onboarding, storage
from jobkit import tool as vt
from jobkit.app.service import Service

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
TODAY = date(2026, 12, 16)
RATES = {"RUB": 1.0, "USD": 80.0, "EUR": 90.0}

FACTS = """# Факты о человеке
## Цель
- Бухгалтер на первичную документацию, удалёнка, от 80 000 RUB на руки.
## Опыт
- Бухгалтер, ООО Пример, 2021–2026: первичка в 1С, около 300 документов в месяц, сверки с 40 контрагентами.
## Навыки
- 1С:Бухгалтерия, Excel, банк-клиент.
"""
RUBRIC = """# Как оценивать вакансии
- ACC — бухгалтер (первичка, сверки). Синонимы: бухгалтер, помощник бухгалтера.
- FIN — финансовый специалист, ниже приоритетом.
- Удалёнка лучше всего; офис только в своём городе.
- Зарплата от 80 000 RUB на руки. Письма на «вы», коротко и по делу.
"""
PROFILE = {
    "schema_version": 1,
    "salary": {"currency": "RUB", "floor": 80000, "target": 100000},
    "blacklist_companies": ["Ромашка"],
    "priority": {"role": {"ACC": 1, "FIN": 2}},
    "letter": {"channels": {"hh": {"must_contain": ["@example_accountant"]}, "email": {"must_contain": ["@example_accountant"]}}},
}
LETTER = ("Здравствуйте! Увидел вакансию бухгалтера на первичную документацию и узнал в ней свою работу. "
          "Пять лет веду первичку в 1С: около 300 документов в месяц, сверки с 40 контрагентами, "
          "работа с банк-клиентом и закрывающими документами.\n\n"
          "Мне близки задачи по порядку в документах и сверкам: в нынешней компании я настроил шаблоны в 1С, "
          "и сверки стали проходить без ручных пересчётов. Удалённый формат для меня привычен.\n\n"
          "Буду рад обсудить детали и ответить на вопросы.\n\nАлекс, Telegram @example_accountant")


def step(home):
    return onboarding.next_step(home)


def test_onboarding_then_wave_then_job_desk(isolated_home):
    home = isolated_home
    # --- onboarding: each step is blocked until its files really exist
    assert step(home)["step"] == "consent"
    onboarding.record_consent(home)
    assert step(home)["step"] == "resume"

    (home / "facts.md").write_text(FACTS + "\n- Английский [уточнить]\n", encoding="utf-8")
    problems = step(home)["problems"]
    assert any("[уточнить]" in p for p in problems) and any("resumes" in p for p in problems)
    (home / "facts.md").write_text(FACTS, encoding="utf-8")
    (home / "resumes").mkdir()
    (home / "resumes" / "accountant-ru.md").write_text("# Бухгалтер\nВедёт 500 документов в месяц.\n" + FACTS,
                                                       encoding="utf-8")
    assert any("числа не из facts.md: 500" in p for p in step(home)["problems"])  # nothing invented
    (home / "resumes" / "accountant-ru.md").write_text("# Бухгалтер\n" + FACTS, encoding="utf-8")
    assert step(home)["step"] == "goals"

    (home / "profile.json").write_text(json.dumps({**PROFILE, "priority": {"role": {"acc": 1}}}), encoding="utf-8")
    assert any("profile.json" in p for p in step(home)["problems"])  # lowercase role code is refused
    (home / "profile.json").write_text(json.dumps(PROFILE), encoding="utf-8")
    assert step(home)["problems"] == ["нет me/rubric.md: что ищет человек и как оценивать вакансии"]
    (home / "rubric.md").write_text(RUBRIC, encoding="utf-8")
    assert step(home)["step"] == "sources"

    with pytest.raises(ValueError):
        onboarding.record_sources(home, ["nope"])
    onboarding.record_sources(home, ["habr"])
    assert step(home)["step"] == "profiles"
    with pytest.raises(ValueError):
        onboarding.record_profiles(home, ["hh=manual"])  # hh was not chosen
    onboarding.record_profiles(home, ["habr=manual"])
    assert any("profile-texts/habr.md" in p for p in step(home)["problems"])
    (home / "profile-texts").mkdir()
    (home / "profile-texts" / "habr.md").write_text("# Хабр\nО себе: 7 лет опыта.\n", encoding="utf-8")
    assert any("числа не из facts.md: 7" in p for p in step(home)["problems"])
    (home / "profile-texts" / "habr.md").write_text("# Хабр\nО себе: первичка в 1С, около 300 документов в месяц.\n",
                                                    encoding="utf-8")
    assert step(home)["step"] == "calibration"
    onboarding.record_calibration(home)
    assert any("Пробная оценка" in p for p in step(home)["problems"])  # results must be written down
    with open(home / "rubric.md", "a", encoding="utf-8") as f:
        f.write("\n## Пробная оценка\n| Вакансия | Оценка | Итог | Мнение | Поправили |\n|---|---|---|---|---|\n"
                "| Бухгалтер, Лютик | 8/8/6 | 7.7 | согласна | — |\n")
    assert any("Пробная оценка" in p for p in step(home)["problems"])  # one entry is not enough
    with open(home / "rubric.md", "a", encoding="utf-8") as f:
        f.write("| Главный бухгалтер, Ромашка | 5/6/6 | 5.4 | рано на главного | — |\n"
                "| Помощник бухгалтера, Тюльпан | 6/4/6 | 5.5 | мало денег | поднять floor |\n")
    assert step(home)["step"] == "workbook"

    config = vt.load_config(home)
    paths = storage.Paths(home, config)
    vt.create_workbook(paths.workbook, config)
    nxt = step(home)
    assert nxt["phase"] == "wave" and nxt["sources"] == ["habr"] and nxt["guide"] == "docs/playbook/wave.md"

    # --- wave on saved Habr cards (the agent turns cards into candidates)
    spec = importlib.util.spec_from_file_location("habr", ROOT / "sources" / "habr" / "collector.py")
    habr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(habr)
    page = (FIXTURES / "habr_search_page1.json").read_text(encoding="utf-8")
    cards = habr.search("бухгалтер", date(2026, 11, 16), fetch=lambda url: page, pause=0)

    state = storage.default_state()
    state["rates"], state["rates_date"] = RATES, TODAY.isoformat()
    storage.write_json(paths.state, state)
    vt.do_prepare(paths, config, TODAY, fetch_rates=lambda: RATES)
    candidates = [{"key": c["key"], "source": "habr", "url": c["href"], "title": c["title"], "company": c["company"],
                   "published": c["published"], "geo": 2, "role": "ACC",
                   "format_code": "удалёнка" if c["remote"] else "офис", "coarse_score": 7} for c in cards]
    storage.write_json(paths.candidates, candidates)
    dedup = vt.do_dedup(paths, config, TODAY)
    assert dedup["errors"] == {} or not dedup["errors"]
    selected = vt.do_select(paths, config, today=TODAY)
    keys = [c["key"] for c in selected["selected"]]
    assert keys == ["habr:1000000001"]  # Ромашка is blacklisted

    vacancy = habr.vacancy("1000000001", fetch=lambda url: (FIXTURES / "habr_vacancy.html").read_text(encoding="utf-8"))
    storage.write_json(paths.batch, [{
        "key": "habr:1000000001", "company": "ООО Лютик", "title": vacancy["title"], "published": vacancy["published"],
        "priority": "2-ACC-удалёнка", "components": {"role": 8, "conditions": 8, "company": 6}, "flags": [],
        "salary": {"min": 80000, "max": 100000, "currency": "RUB", "gross": False},
        "format_location": "Удалёнка", "pros": "первичка в 1С — ровно опыт", "cons": "отрасль не указана",
        "source": "habr", "links": {"habr": "https://career.habr.com/vacancies/1000000001"},
        "resume": "resumes/accountant-ru.md", "recruiter": "отклик на площадке",
        "how_to_apply": "отклик на Хабре", "channel": "hh", "cover_letter": LETTER,
        "vacancy_text": vacancy["text"]}])
    report = vt.do_validate(paths, config)
    assert report["problems"] == {}, report["problems"]
    assert vt.do_write(paths, config, TODAY)["written"] == 1
    vt.do_finish(paths)

    # --- Job Desk sees the row and offers the user's own role codes
    service = Service(paths, config)
    st = service.state()
    assert st["roles"] == ["ACC", "FIN"]
    listed = service.vacancies("new", role="ACC")
    assert listed["total"] == 1 and listed["items"][0]["company"] == "ООО Лютик"
    assert onboarding.next_step(home)["phase"] == "wave"


def test_reset_keeps_personal_files(isolated_home):
    onboarding.record_consent(isolated_home)
    (isolated_home / "facts.md").write_text(FACTS, encoding="utf-8")
    result = onboarding.reset(isolated_home)
    assert result["reset"] and Path(result["backup"]).exists()
    assert (isolated_home / "facts.md").exists()
    assert onboarding.next_step(isolated_home)["step"] == "consent"


def test_damaged_state_file_does_not_crash(isolated_home):
    for broken in ("[1, 2]", "{broken"):
        (isolated_home / "onboarding.json").write_text(broken, encoding="utf-8")
        assert onboarding.next_step(isolated_home)["step"] == "consent"
