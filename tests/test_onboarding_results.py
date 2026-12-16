"""Saved results of three onboardings of fictional people (no resume, first job, career change),
produced by agents in live runs. Every onboarding step must accept them: a change to the checks,
the schema or the templates that would break a real onboarding shows up here."""
import shutil
from pathlib import Path

import pytest

from jobkit import config as cfg
from jobkit import onboarding

RESULTS = Path(__file__).resolve().parent / "fixtures" / "onboarding_results"
PEOPLE = sorted(p.name for p in RESULTS.iterdir() if p.is_dir())


def test_there_are_three_scenarios():
    assert PEOPLE == ["career-change", "first-job-minsk", "warehouse-no-resume"]


@pytest.mark.parametrize("person", PEOPLE)
def test_every_step_accepts_the_saved_result(person, tmp_path):
    home = tmp_path / person
    shutil.copytree(RESULTS / person, home)
    state = onboarding.load_state(home)
    for step, _title in onboarding.STEPS:
        if step in ("env", "workbook"):
            continue  # environment of this machine / the workbook is created at the end
        assert onboarding.step_problems(step, home, state) == [], (person, step)
    assert cfg.profile_problems(cfg.read_json(home / "profile.json")) == []


@pytest.mark.parametrize("person", PEOPLE)
def test_an_invented_number_is_caught(person, tmp_path):
    home = tmp_path / person
    shutil.copytree(RESULTS / person, home)
    resume = sorted((home / "resumes").glob("*.md"))[0]
    resume.write_text(resume.read_text(encoding="utf-8") + "\nОпыт 987 лет.\n", encoding="utf-8")
    assert any("987" in p for p in onboarding.check_resume(home))


def test_number_check_does_not_trip_on_formatting():
    from jobkit import rules
    facts = "Телефон +7 900 000-00-01. Обработал 1 500 заказов. Портфолио: github.com/example2020"
    for text in ("+79000000001", "8-900-000-00-01", "1500 заказов", "github.com/example2020",
                 "почта example2020@example.com"):
        assert rules.invented_numbers(text, facts) == [], text
    assert rules.invented_numbers("опыт 12 лет", facts) == ["12"]


def test_template_rubric_does_not_pass_calibration(tmp_path):
    template = Path(__file__).resolve().parents[1] / "templates" / "rubric.template.md"
    (tmp_path / "rubric.md").write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    assert onboarding.check_calibration(tmp_path, {"calibrated": "2026-12-16"})


def test_unreadable_encoding_is_a_problem_not_a_crash(tmp_path):
    (tmp_path / "facts.md").write_bytes(("Факты " * 60).encode("cp1251"))
    assert any("UTF-8" in p for p in onboarding.check_resume(tmp_path))


def test_profiles_without_facts_do_not_crash(tmp_path):
    (tmp_path / "profile-texts").mkdir()
    (tmp_path / "profile-texts" / "hh.md").write_text("текст", encoding="utf-8")
    assert onboarding.texts_problems(tmp_path, [tmp_path / "profile-texts" / "hh.md"]) == ["нет me/facts.md"]


def test_changing_sources_asks_for_calibration_again(isolated_home):
    onboarding.record_sources(isolated_home, ["habr"])
    onboarding.record_calibration(isolated_home)
    onboarding.record_sources(isolated_home, ["habr", "trudvsem"])
    assert not onboarding.load_state(isolated_home)["calibrated"]


def test_lists_of_years_and_scores_are_not_phones_or_links():
    from jobkit import rules
    facts = "Работал в 2018, 2019 и 2020 годах. Оценка 4.5 из 5."
    assert rules.invented_numbers("2018 2019 2020", facts) == []
    assert rules.invented_numbers("оценка 987.5/5", facts) == ["987.5"]
    assert rules.invented_numbers("+375 29 000-00-00", "тел. +375290000000") == []
