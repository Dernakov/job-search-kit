"""Stage 2: behaviour is driven only by the profile. Three fictional people with different
currencies, roles and signatures; changing a number in the profile changes the result."""
import pytest

from jobkit import rules
from jobkit import tool as vt

RATES = {"RUB": 1.0, "USD": 80.0, "EUR": 90.0, "KZT": 0.16, "BYN": 25.0}  # rubles per unit

ANALYST_RU = {
    "schema_version": 1,
    "salary": {"currency": "RUB", "floor": 150000, "target": 200000},
    "priority": {"role": {"DA": 1, "SA": 2}},
    "blacklist_companies": ["Ромашка"],
    "letter": {"channels": {"hh": {"must_contain": ["@example_analyst"]}}},
}
SALES_KZ = {
    "schema_version": 1,
    "salary": {"currency": "KZT", "floor": 400000, "target": 600000},
    "priority": {"role": {"SALES": 1, "KAM": 2}},
    "letter": {"channels": {"hh": {"must_contain": ["+7 700 000 00 00"]}}},
}
GRADUATE_BY = {
    "schema_version": 1,
    "salary": {"currency": "BYN", "floor": 1000},
    "priority": {"role": {"JUN": 1}},
    "penalties": {"level_mismatch": 0.0, "english_vacancy": 3.0},
}


def cfg(profile):
    return vt.load_config(profile=profile)


def net(profile, salary):
    return rules.net_salary(salary, RATES, cfg(profile))


@pytest.mark.parametrize("profile, salary, text, flags", [
    (ANALYST_RU, {"min": 120000, "max": 140000, "currency": "RUB", "gross": False},
     "120 000–140 000 ₽ на руки", ["salary_below_floor"]),
    (ANALYST_RU, {"min": 2000, "max": 2500, "currency": "USD", "gross": False},
     "160 000–200 000 ₽ на руки (2000–2500 USD на руки)", []),
    (ANALYST_RU, {"min": None, "max": 200000, "currency": "RUB", "gross": True},
     "до 174 000 ₽ на руки (200000 RUB до налогов)", ["salary_below_target"]),
    (SALES_KZ, {"min": 300000, "max": 500000, "currency": "KZT", "gross": True},
     "240 000–400 000 ₸ на руки (300000–500000 KZT до налогов)", ["salary_below_target"]),
    (SALES_KZ, {"min": 120000, "max": None, "currency": "RUB", "gross": False},
     "от 750 000 ₸ на руки (120000 RUB на руки)", []),
    (GRADUATE_BY, {"min": 700, "max": 900, "currency": "BYN", "gross": False},
     "700–900 BYN на руки", ["salary_below_floor"]),
    (GRADUATE_BY, {"min": 1500, "max": None, "currency": "BYN", "gross": False},
     "от 1 500 BYN на руки", []),  # no target set: only the floor matters
])
def test_salary_in_the_users_currency(profile, salary, text, flags):
    n = net(profile, salary)
    assert n["currency"] == profile["salary"]["currency"]
    assert rules.salary_text(salary, n) == text
    assert rules.salary_flags(n, cfg(profile)) == flags


def test_changing_the_floor_changes_the_result():
    salary = {"min": 160000, "max": 170000, "currency": "RUB", "gross": False}
    assert rules.salary_flags(net(ANALYST_RU, salary), cfg(ANALYST_RU)) == ["salary_below_target"]
    lower = {**ANALYST_RU, "salary": {"currency": "RUB", "floor": 100000, "target": 160000}}
    assert rules.salary_flags(net(lower, salary), cfg(lower)) == []
    higher = {**ANALYST_RU, "salary": {"currency": "RUB", "floor": 180000, "target": 200000}}
    assert rules.salary_flags(net(higher, salary), cfg(higher)) == ["salary_below_floor"]


def test_no_salary_settings_means_no_salary_penalty():
    plain = {"schema_version": 1, "priority": {"role": {"ACC": 1}}}
    n = net(plain, {"min": 10, "max": 20, "currency": "RUB", "gross": False})
    assert rules.salary_flags(n, cfg(plain)) == []
    assert n["currency"] == "RUB"  # default currency of the kit


def test_penalties_come_from_the_profile():
    comps = {"role": 8, "conditions": 8, "company": 8}
    assert rules.compute_score(comps, ["level_mismatch"], cfg(GRADUATE_BY)) == 8.0  # graduate: no penalty
    assert rules.compute_score(comps, ["level_mismatch"], cfg(ANALYST_RU)) == 7.5   # default 0.5
    assert rules.compute_score(comps, ["english_vacancy"], cfg(GRADUATE_BY)) == 5.0


def test_roles_and_priorities_are_the_users():
    c = cfg(SALES_KZ)
    cand = {"key": "hh:1", "source": "hh", "url": "https://hh.ru/vacancy/1", "title": "Менеджер", "company": "Лютик",
            "geo": 2, "role": "SALES", "format_code": "офис", "coarse_score": 7}
    assert vt.candidate_problems(cand, c) == []
    assert any("role" in p for p in vt.candidate_problems({**cand, "role": "DA"}, c))
    first = rules.priority_sort_key({**cand, "role": "SALES"}, c)
    second = rules.priority_sort_key({**cand, "role": "KAM"}, c)
    assert first < second


def test_blacklist_and_signature_are_the_users():
    assert rules.is_blacklisted("ООО «Ромашка»", cfg(ANALYST_RU)["blacklist_companies"])
    assert not rules.is_blacklisted("ООО «Ромашка»", cfg(SALES_KZ)["blacklist_companies"])
    letter = ("Здравствуйте! Пишу по вакансии менеджера по продажам. Пять лет продаю оборудование B2B-клиентам "
              "и веду ключевых клиентов от первой встречи до продления договора.\n\n"
              "В прошлой компании отвечал за регион и выстроил работу с дилерами, это близко к задачам "
              "вашей вакансии. Привык работать с CRM и планом продаж.\n\n"
              "Буду рад созвониться и обсудить детали: расскажу, как строил воронку продаж, "
              "как работал с возражениями и какие отчёты по клиентам вёл каждую неделю.\n\n")
    facts = "Пять лет продаж B2B. Телефон +7 700 000 00 00."
    kz = cfg(SALES_KZ)["letter"]
    assert any("+7 700" in p for p in rules.letter_problems(letter + "Алия", facts, kz))
    assert rules.letter_problems(letter + "Алия, +7 700 000 00 00", facts, kz) == []


@pytest.mark.parametrize("bad, fragment", [
    ({"salary": {"floor": 100}}, "currency"),
    ({"salary": {"currency": "rub"}}, "формат"),
    ({"salary": {"currency": "RUB", "floor": -1}}, "меньше 0"),
    ({"penalties": {"junior_plus": 1}}, "неизвестное поле"),
])
def test_invalid_salary_settings(bad, fragment):
    from jobkit import config
    errors = config.validate_profile({"schema_version": 1, **bad})
    assert any(fragment in e for e in errors), errors


def test_floor_above_target_is_refused():
    with pytest.raises(ValueError, match="floor"):
        cfg({"schema_version": 1, "salary": {"currency": "RUB", "floor": 200, "target": 100}})


def test_relayout_reads_salary_top_back_in_the_users_currency():
    assert vt.salary_top_from_text("120 000–140 000 ₽ на руки", "RUB") == 140000
    assert vt.salary_top_from_text("от 750 000 ₸ на руки (120000 RUB на руки)", "KZT") == 750000
    assert vt.salary_top_from_text("700–900 BYN на руки", "BYN") == 900
    assert vt.salary_top_from_text("700–900 BYNX", "BYN") is None
    assert vt.salary_top_from_text("2 000 $ на руки", "RUB") is None  # another currency: not guessed


def test_validate_profile_command_sees_floor_above_target(tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"schema_version": 1, "salary": {"currency": "RUB", "floor": 200, "target": 100}}),
                 encoding="utf-8")
    res = subprocess.run([sys.executable, str(root / "run.py"), "validate-profile", "--file", str(f)],
                         capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 1 and "floor" in res.stdout


def test_onboarding_needs_salary_currency(isolated_home):
    import json
    from jobkit import onboarding
    (isolated_home / "profile.json").write_text(json.dumps({"schema_version": 1, "priority": {"role": {"ACC": 1}}}),
                                                encoding="utf-8")
    assert any("salary.currency" in p for p in onboarding.check_goals(isolated_home))
