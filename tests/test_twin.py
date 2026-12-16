"""The "twin" test: a fictional profile with the kind of settings a demanding user may need —
four roles with priorities, five geography levels, salary expectations in USD while vacancies come
in RUB and BYN, custom penalties, a blacklist, a signature — goes through onboarding, a wave and
Job Desk with no code changes. Everything here is made up."""
import json

from jobkit import onboarding, rules, storage
from jobkit import tool as vt
from jobkit.app.service import Service

TODAY = __import__("datetime").date(2026, 12, 16)
RATES = {"RUB": 1.0, "USD": 80.0, "BYN": 25.0}
PROFILE = {
    "schema_version": 1,
    "salary": {"currency": "USD", "floor": 1200, "target": 1500},
    "priority": {"role": {"ENG": 1, "ANL": 2, "SYS": 3, "BIZ": 3},
                 "geo": {"1": "Город А", "2": "Страна Б, удалёнка", "3": "Другая страна, берут из Б",
                         "4": "Другая страна, не указано", "5": "Нужен другой регион"},
                 "format": {"удалёнка": 1, "гибрид": 2, "офис": 3}},
    "role_names": {"ENG": "Инженер данных", "ANL": "Аналитик данных", "SYS": "Системный аналитик",
                   "BIZ": "Бизнес-аналитик"},
    "penalties": {"english_vacancy": 0.5, "level_mismatch": 0.5, "region_locked": 1.0},
    "blacklist_companies": ["Вектор", "Vektor", "Вектор Софт"],
    "limits": {"queue_ttl_days": 14, "queue_ttl_days_home": 30},
    "letter": {"channels": {"hh": {"must_contain": ["@example_twin"]}, "email": {"must_contain": ["@example_twin"]}}},
}
FACTS = ("# Факты\n## Опыт\n- Инженер данных, ООО Пример, 2024–2026: витрины около 10 млн строк, загрузка "
         "сократилась с 20 до 7 минут, сверка двух хранилищ за 5 минут вместо часа.\n"
         "- Аналитик, ООО Лютик, 2023–2024: около 40 автоматизированных отчётов.\n## Навыки\n- SQL, Python, Airflow.\n"
         "## Контакты\n- Telegram @example_twin\n")
RUBRIC = ("# Рубрика\nENG — инженер данных (главная). ANL — аналитик данных. SYS — системный аналитик. "
          "BIZ — бизнес-аналитик. Удалёнка лучше всего. Зарплата от 1200 USD на руки.\n"
          "## Пробная оценка\n| Вакансия | Оценка | Итог | Мнение | Поправили |\n|---|---|---|---|---|\n"
          "| Инженер данных, Ромашка | 8/8/7 | 7.9 | да | — |\n| Аналитик, Лютик | 6/7/6 | 6.3 | да | — |\n"
          "| Системный аналитик, Тюльпан | 5/6/6 | 5.4 | рано | — |\n")
LETTER = ("Здравствуйте! Вы ищете инженера данных на развитие витрин — последние два года я занимаюсь именно этим: "
          "строю витрины около 10 млн строк и отвечаю за их загрузку через Airflow.\n\n"
          "Ускорил загрузку крупной витрины с 20 до 7 минут, а сверку двух хранилищ — до 5 минут вместо часа. "
          "До этого как аналитик автоматизировал около 40 отчётов, поэтому понимаю, кто и как пользуется данными. "
          "Удалённый формат подходит, готов обсудить задачи команды и рассказать подробнее о проектах.\n\n"
          "Telegram @example_twin")


def test_twin_profile_runs_the_whole_pipeline(isolated_home):
    home = isolated_home
    (home / "profile.json").write_text(json.dumps(PROFILE, ensure_ascii=False), encoding="utf-8")
    (home / "facts.md").write_text(FACTS, encoding="utf-8")
    (home / "resumes").mkdir()
    (home / "resumes" / "engineer-ru.md").write_text("# Инженер данных\n" + FACTS, encoding="utf-8")
    (home / "rubric.md").write_text(RUBRIC, encoding="utf-8")
    onboarding.record_consent(home)
    onboarding.record_sources(home, ["hh", "habr"], accept_risk=True)
    onboarding.record_profiles(home, ["hh=skipped", "habr=skipped"])
    onboarding.record_calibration(home)
    config = vt.load_config(home)
    paths = storage.Paths(home, config)
    vt.create_workbook(paths.workbook, config)
    assert onboarding.next_step(home)["phase"] == "wave"

    state = storage.default_state()
    state["rates"], state["rates_date"] = RATES, TODAY.isoformat()
    storage.write_json(paths.state, state)
    vt.do_prepare(paths, config, TODAY, fetch_rates=lambda: RATES)

    def cand(key, company, role, geo, fmt="удалёнка"):
        return {"key": key, "source": key.split(":")[0], "url": f"https://example.com/{key}", "title": "Вакансия",
                "company": company, "published": "2026-12-14", "geo": geo, "role": role, "format_code": fmt,
                "coarse_score": 7}

    storage.write_json(paths.candidates, [
        cand("hh:1", "Ромашка", "ENG", 2), cand("hh:2", "Лютик", "ANL", 1, "гибрид"),
        cand("habr:3", "Тюльпан", "SYS", 4), cand("hh:4", "ООО «Вектор Софт»", "ENG", 1),  # blacklisted
    ])
    vt.do_dedup(paths, config, TODAY)
    picked = [c["key"] for c in vt.do_select(paths, config, today=TODAY)["selected"]]
    assert picked == ["hh:2", "hh:1", "habr:3"]  # geography first, then role; the blacklisted one is gone

    def item(key, salary, flags=()):
        return {"key": key, "company": "Компания", "title": "Вакансия", "published": "2026-12-14",
                "components": {"role": 8, "conditions": 8, "company": 7}, "flags": list(flags), "salary": salary,
                "format_location": "Удалёнка", "pros": "стек совпадает", "cons": "—", "source": key.split(":")[0],
                "links": {key.split(":")[0]: f"https://example.com/{key}"}, "resume": "resumes/engineer-ru.md",
                "channel": "hh", "cover_letter": LETTER, "vacancy_text": ""}

    storage.write_json(paths.batch, [
        item("hh:1", {"min": 150000, "max": 200000, "currency": "RUB", "gross": False}),  # 2500 USD: fine
        item("hh:2", {"min": 2000, "max": 2500, "currency": "BYN", "gross": False}),      # 781 USD: below floor
        item("habr:3", {"min": 1300, "max": None, "currency": "USD", "gross": False}, ["english_vacancy"]),
    ])
    report = vt.do_validate(paths, config)
    assert report["problems"] == {}, report["problems"]
    rows = {r["key"]: r for r in report["rows"]}
    assert rows["hh:1"]["salary"] == "1 875–2 500 $ на руки (150000–200000 RUB на руки)"
    assert rows["hh:2"]["score"] < rows["hh:1"]["score"]  # salary_below_floor in USD from a BYN vacancy
    assert rows["habr:3"]["score"] < rows["hh:1"]["score"]  # below target + English
    assert vt.do_write(paths, config, TODAY)["written"] == 3
    vt.do_finish(paths, config)

    st = Service(paths, config).state()
    assert st["roles"] == ["ENG", "ANL", "BIZ", "SYS"]
    assert st["role_names"]["ENG"] == "Инженер данных"
    assert rules.verdict(rows["hh:1"]["score"], config)
