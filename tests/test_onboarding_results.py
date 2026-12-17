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


TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


@pytest.mark.parametrize("name", ["facts.template.md", "rubric.template.md"])
def test_templates_do_not_trip_the_unconfirmed_check(name):
    # the templates explain the mark in backticks; copying a template must not block a step forever
    assert onboarding.unconfirmed_lines((TEMPLATES / name).read_text(encoding="utf-8")) == []


def test_unconfirmed_mark_counts_only_outside_code_and_comments():
    text = ("Неясное — с пометкой `[уточнить]`.\n"   # instruction, quoted as code
            "<!-- пример: - Английский [уточнить] -->\n"
            "```\n- Пример [уточнить]\n```\n"
            "- Английский: B2\n"
            "- Зарплата [уточнить]\n")
    assert onboarding.unconfirmed_lines(text) == [7]


def test_fences_close_only_with_the_same_marker_and_unclosed_hide_nothing():
    # ~~~ does not close a ``` block, so line 4 is still code and line 6 is a real open question
    assert onboarding.unconfirmed_lines("```\nx\n~~~\n[уточнить]\n```\n- [уточнить]\n") == [6]
    # a closing fence must be at least as long as the opening one
    assert onboarding.unconfirmed_lines("````\n```\n[уточнить]\n````\n") == []
    # a forgotten ``` must not hide the rest of the file
    assert onboarding.unconfirmed_lines("```\n- Зарплата [уточнить]\n") == [2]


@pytest.mark.parametrize("person", PEOPLE)
def test_facts_with_template_instruction_line_pass_the_resume_step(person, tmp_path):
    home = tmp_path / person
    shutil.copytree(RESULTS / person, home)
    facts = home / "facts.md"
    instruction = (TEMPLATES / "facts.template.md").read_text(encoding="utf-8").splitlines()[2]
    assert "`[уточнить]`" in instruction  # the line from the template that used to block the step
    facts.write_text(instruction + "\n\n" + facts.read_text(encoding="utf-8"), encoding="utf-8")
    assert onboarding.check_resume(home) == []
    facts.write_text(facts.read_text(encoding="utf-8") + "\n- Водительские права [уточнить]\n", encoding="utf-8")
    assert any("[уточнить]" in p and "facts.md" in p for p in onboarding.check_resume(home))


@pytest.mark.parametrize("person", PEOPLE)
def test_open_questions_in_rubric_block_the_goals_step(person, tmp_path):
    home = tmp_path / person
    shutil.copytree(RESULTS / person, home)
    rubric = home / "rubric.md"
    rubric.write_text(rubric.read_text(encoding="utf-8") + "\n- Нежелательные отрасли [уточнить]\n",
                      encoding="utf-8")
    assert any("[уточнить]" in p and "rubric.md" in p for p in onboarding.check_goals(home))
