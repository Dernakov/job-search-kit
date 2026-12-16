"""Source plugins: manifests, the user's own sources, and the Habr collector on saved pages (no network)."""
import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

from jobkit import config as cfg
from jobkit import sources

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load_habr():
    spec = importlib.util.spec_from_file_location("habr_collector", ROOT / "sources" / "habr" / "collector.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_builtin_manifests_are_valid():
    found = sources.manifests()
    assert "habr" in found
    assert all(not m["problems"] for m in found.values()), {k: m["problems"] for k, m in found.items()}


def test_users_own_source_overrides_and_is_listed(isolated_home):
    mine = isolated_home / "sources" / "myjobs"
    mine.mkdir(parents=True)
    (mine / "source.json").write_text(json.dumps(
        {"id": "myjobs", "name": "Мой сайт", "kind": "http", "risk": "safe", "needs": ["http"]}), encoding="utf-8")
    (mine / "collector.py").write_text("def main(argv):\n    return 7 if argv == ['x'] else 3\n", encoding="utf-8")
    broken = isolated_home / "sources" / "broken"
    broken.mkdir()
    (broken / "source.json").write_text('{"id": "other"}', encoding="utf-8")
    found = sources.manifests(isolated_home)
    assert "myjobs" in found and not found["myjobs"]["problems"]
    assert found["broken"]["problems"]
    assert sources.run_collector("myjobs", ["x"], isolated_home) == 7
    with pytest.raises(ValueError, match="broken"):
        sources.run_collector("broken", [], isolated_home)
    with pytest.raises(KeyError):
        sources.run_collector("../habr", [], isolated_home)


def test_habr_search_filters_old_and_archived():
    habr = load_habr()
    page = (FIXTURES / "habr_search_page1.json").read_text(encoding="utf-8")
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return page

    report = {}
    cards = habr.search("бухгалтер", date(2026, 11, 16), fetch=fake_fetch, pause=0, report=report)
    assert [c["key"] for c in cards] == ["habr:1000000001", "habr:1000000002"]
    assert cards[0]["salary"] == {"from": 80000, "to": 100000, "currency": "rur"}
    assert cards[0]["href"] == "https://career.habr.com/vacancies/1000000001"
    assert len(calls) == 1 and "sort=date" in calls[0]
    assert report["errors"] == []


def test_habr_search_reports_captcha_instead_of_json():
    habr = load_habr()
    report = {}
    assert habr.search("x", date(2026, 1, 1), fetch=lambda url: "<html>captcha</html>", pause=0, report=report) == []
    assert report["errors"]


def test_habr_vacancy_text_from_jobposting():
    habr = load_habr()
    page = (FIXTURES / "habr_vacancy.html").read_text(encoding="utf-8")
    info = habr.vacancy("1000000001", fetch=lambda url: page)
    assert info["company"] == "ООО Лютик" and info["published"] == "2026-12-10"
    assert info["text"].splitlines() == ["Ищем бухгалтера в команду.", "- Первичка в 1С", "- Сверки с контрагентами",
                                         "Опыт от 2 лет. Удалёнка & гибкий график."]
    assert "error" in habr.vacancy("1", fetch=lambda url: "<html></html>")
    with pytest.raises(ValueError):
        habr.vacancy("1;rm", fetch=lambda url: page)


def test_habr_jsonld_variants_and_literal_lt():
    habr = load_habr()
    posting = {"@type": "JobPosting", "title": "T", "datePosted": "2026-12-01",
               "description": "<p>Зарплата &lt; 100к, опыт от 1 года</p>",
               "hiringOrganization": {"name": "Лютик"}}
    graph = json.dumps({"@context": "https://schema.org", "@graph": [{"@type": "Organization"}, posting]})
    page = f'<script data-x="1" type="application/ld+json" nonce="n">{graph}</script>'
    info = habr.parse_vacancy(page)
    assert info["company"] == "Лютик" and info["text"] == "Зарплата < 100к, опыт от 1 года"
    listed = f"<script type='application/ld+json'>{json.dumps([posting])}</script>"
    assert habr.parse_vacancy(listed)["title"] == "T"


def test_habr_search_out_is_relative_to_home(isolated_home, monkeypatch):
    habr = load_habr()
    def fake_search(*args, report=None, **kwargs):
        report.update(errors=[], no_date=0)  # what the real search fills in
        return [{"key": "habr:1"}]

    monkeypatch.setattr(habr, "search", fake_search)
    assert habr.main(["search", "--query", "x", "--since", "2026-12-01", "--out", "work/raw/x.json"]) == 0
    assert json.loads((isolated_home / "work" / "raw" / "x.json").read_text(encoding="utf-8")) == [{"key": "habr:1"}]


def test_non_object_manifest_and_override_warning(isolated_home, capsys):
    bad = isolated_home / "sources" / "listy"
    bad.mkdir(parents=True)
    (bad / "source.json").write_text("[1]", encoding="utf-8")
    assert sources.manifests(isolated_home)["listy"]["problems"] == ["source.json должен быть объектом"]
    mine = isolated_home / "sources" / "habr"
    mine.mkdir()
    (mine / "source.json").write_text(json.dumps(
        {"id": "habr", "name": "x", "kind": "http", "risk": "safe", "needs": []}), encoding="utf-8")
    (mine / "collector.py").write_text("def main(argv):\n    return 0\n", encoding="utf-8")
    assert sources.manifests(isolated_home)["habr"]["overrides_builtin"] is True
    assert sources.run_collector("habr", [], isolated_home) == 0
    assert "replaces the built-in" in capsys.readouterr().err


@pytest.mark.parametrize("title, query, ok", [
    ("Бухгалтера на первичную документацию", "бухгалтер", True),
    ("Аналитик по данным продаж", "аналитик данных", True),
    ("HR manager", "аналитик", False),
    ("Data Analyst", "аналитик данных", False),  # English synonyms need their own query
    (None, "бухгалтер", False),
])
def test_title_matches(title, query, ok):
    from jobkit.webpage import title_matches
    assert title_matches(title, query) is ok


def test_habr_title_only_filter(isolated_home, monkeypatch):
    habr = load_habr()

    def fake_search(*args, report=None, max_pages=None, **kwargs):
        report.update(errors=[], no_date=0)
        return [{"key": "habr:1", "title": "Бухгалтер"}, {"key": "habr:2", "title": "HR manager"}]

    monkeypatch.setattr(habr, "search", fake_search)
    assert habr.main(["search", "--query", "бухгалтер", "--since", "2026-12-01", "--title-only",
                      "--out", "work/raw/x.json"]) == 0
    saved = json.loads((isolated_home / "work" / "raw" / "x.json").read_text(encoding="utf-8"))
    assert [c["key"] for c in saved] == ["habr:1"]
