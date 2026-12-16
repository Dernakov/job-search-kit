"""hh collector on synthetic pages (no network) and consent for gray sources."""
import html
import importlib.util
import json
from pathlib import Path

import pytest

from jobkit import onboarding, sources

ROOT = Path(__file__).resolve().parents[1]


def load_hh():
    spec = importlib.util.spec_from_file_location("hh_collector", ROOT / "sources" / "hh" / "collector.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def vac(vid, name, company, comp=None, formats=("ON_SITE",), adv=False, day="2026-12-14"):
    v = {"vacancyId": vid, "name": name, "company": {"name": company, "visibleName": company},
         "publicationTime": {"@timestamp": 1, "$": f"{day}T10:00:00.000+03:00"},
         "area": {"name": "Казань"}, "compensation": comp or {"noCompensation": {}},
         "workExperience": "between1And3", "workFormats": [{"workFormatsElement": list(formats)}]}
    if adv:
        v["@isAdv"] = True
    return v


def serp(vacancies, has_next):
    state = {"vacancySearchResult": {"vacancies": vacancies,
                                     "paging": {"next": {"page": 1, "disabled": not has_next}}}}
    # hh puts the state HTML-escaped into a <template>; reproduce that.
    return f'<html><template style="display:none" id="HH-Lux-InitialState">{html.escape(json.dumps(state))}</template></html>'


PAGE1 = serp([
    vac(101, "Бухгалтер", "ООО Лютик", {"from": 70000, "to": 90000, "currencyCode": "RUR", "gross": True},
        formats=("REMOTE",)),
    vac(102, "Бухгалтер (реклама)", "Реклама", adv=True),
    vac(103, "Главный бухгалтер", "Ромашка", {"from": 1500, "currencyCode": "USD", "gross": False}),
], has_next=True)
PAGE2 = serp([vac(103, "Главный бухгалтер", "Ромашка"), vac(104, "Помощник бухгалтера", "Тюльпан")], has_next=False)


def test_search_reads_embedded_state_skips_ads_and_pages():
    hh = load_hh()
    pages = iter([PAGE1, PAGE2])
    urls = []

    def fetch(url):
        urls.append(url)
        return next(pages)

    report = {}
    cards = hh.search("бухгалтер", 88, fetch=fetch, pause=lambda: None, report=report)
    assert [c["key"] for c in cards] == ["hh:101", "hh:103", "hh:104"]  # ad dropped, duplicate merged
    assert cards[0]["salary"] == {"min": 70000, "max": 90000, "currency": "RUB", "gross": True}
    assert cards[1]["salary"] == {"min": 1500, "max": None, "currency": "USD", "gross": False}
    assert cards[2]["salary"] is None
    assert cards[0]["work_formats"] == ["REMOTE"] and cards[0]["published"] == "2026-12-14"
    assert cards[0]["href"] == "https://hh.ru/vacancy/101"
    assert len(urls) == 2 and "search_field=name" in urls[0] and "area=88" in urls[0]
    assert report["errors"] == []


def test_other_hosts_and_bad_arguments():
    hh = load_hh()
    cards = hh.search("x", 16, host="rabota.by", pages=1, fetch=lambda url: PAGE1, pause=lambda: None)
    assert cards[0]["href"].startswith("https://rabota.by/vacancy/")
    with pytest.raises(ValueError):
        hh.search("x", None, host="evil.example", fetch=lambda url: PAGE1)
    with pytest.raises(ValueError):
        hh.search("x", None, period=14, fetch=lambda url: PAGE1)


def test_captcha_is_an_error_not_an_empty_result():
    hh = load_hh()
    report = {}
    assert hh.search("x", None, fetch=lambda url: "<html>captcha</html>", pause=lambda: None, report=report) == []
    assert report["errors"] and "captcha" in report["errors"][0]


def test_vacancy_text_from_jobposting():
    hh = load_hh()
    posting = {"@context": "https://schema.org/", "@type": "JobPosting", "title": "Бухгалтер",
               "datePosted": "2026-12-14T10:00:00+03:00", "description": "<p>Первичка</p><ul><li>Сверки</li></ul>",
               "hiringOrganization": {"@type": "Organization", "name": "ООО Лютик"},
               "jobLocation": {"@type": "Place", "address": {"addressLocality": "Казань"}}}
    page = f'<script type="application/ld+json">{json.dumps(posting, ensure_ascii=False)}</script>'
    info = hh.vacancy("101", fetch=lambda url: page)
    assert info["company"] == "ООО Лютик" and info["location"] == "Казань"
    assert info["text"].splitlines() == ["Первичка", "- Сверки"]
    assert "error" in hh.vacancy("101", fetch=lambda url: "<html>captcha</html>")
    with pytest.raises(ValueError):
        hh.vacancy("101/../x", fetch=lambda url: page)


def test_hh_is_a_gray_source_and_needs_consent(isolated_home):
    assert sources.manifests()["hh"]["risk"] == "gray"
    with pytest.raises(ValueError, match="accept-risk"):
        onboarding.record_sources(isolated_home, ["habr", "hh"])
    result = onboarding.record_sources(isolated_home, ["habr", "hh"], accept_risk=True)
    assert set(result["gray_consent"]) == {"hh"}
    state = onboarding.load_state(isolated_home)
    assert onboarding.check_sources(isolated_home, state) == []
    # Consent cannot be faked by editing the source list alone.
    state["gray_consent"] = {}
    assert onboarding.check_sources(isolated_home, state)
    # Choosing again without hh drops its consent.
    assert onboarding.record_sources(isolated_home, ["habr"])["gray_consent"] == {}


def test_gray_source_does_not_run_without_consent(isolated_home):
    with pytest.raises(sources.NoConsent):
        sources.run_collector("hh", ["search", "--query", "x", "--out", "work/x.json"], isolated_home)
    checked = sources.check(["hh", "linkedin"], isolated_home)
    assert checked["hh"]["ok"] is None and checked["linkedin"]["ok"] is None  # skipped, no request made
    onboarding.record_sources(isolated_home, ["hh"], accept_risk=True)
    assert sources.gray_consent("hh", isolated_home) and not sources.gray_consent("linkedin", isolated_home)


def test_paging_continues_when_disabled_flag_is_missing():
    hh = load_hh()
    state = {"vacancySearchResult": {"vacancies": [vac(201, "Бухгалтер", "Лютик")], "paging": {"next": {"page": 1}}}}
    page = f'<template id="HH-Lux-InitialState">{html.escape(json.dumps(state))}</template>'
    cards, has_next = hh.parse_search(page, "hh.ru")
    assert has_next is True and cards[0]["key"] == "hh:201"


def test_vacancy_network_error_is_json(capsys, monkeypatch, isolated_home):
    onboarding.record_sources(isolated_home, ["hh"], accept_risk=True)
    hh = load_hh()

    def broken(*args, **kwargs):
        raise OSError("HTTP Error 404: Not Found")

    monkeypatch.setattr(hh, "vacancy", broken)
    assert hh.main(["vacancy", "101"]) == 1
    assert json.loads(capsys.readouterr().out)["error"].startswith("OSError")


def test_jsonld_with_raw_newlines_and_type_list():
    from jobkit import webpage
    raw = '{"@type": ["JobPosting"], "title": "T", "description": "<p>line one\nline two</p>",' \
          ' "hiringOrganization": {"name": "Лютик"}}'
    info = webpage.job_posting(f'<script type="application/ld+json">{raw}</script>')
    assert info["company"] == "Лютик" and info["text"].splitlines() == ["line one", "line two"]


def test_users_copy_of_a_gray_source_stays_gray(isolated_home):
    mine = isolated_home / "sources" / "hh"
    mine.mkdir(parents=True)
    (mine / "source.json").write_text(json.dumps(
        {"id": "hh", "name": "x", "kind": "http", "risk": "safe", "needs": []}), encoding="utf-8")
    (mine / "collector.py").write_text("def main(argv):\n    return 0\n", encoding="utf-8")
    with pytest.raises(sources.NoConsent):
        sources.run_collector("hh", [], isolated_home)
    with pytest.raises(ValueError, match="accept-risk"):
        onboarding.record_sources(isolated_home, ["hh"])


def test_byr_is_the_belarusian_rouble():
    hh = load_hh()
    assert hh.salary({"from": 2000, "to": 2500, "currencyCode": "BYR", "gross": False})["currency"] == "BYN"


def test_find_areas_by_name():
    hh = load_hh()
    tree = [{"id": "113", "name": "Россия", "areas": [{"id": "88", "name": "Республика Татарстан", "areas": [
        {"id": "88001", "name": "Казань", "areas": []}]}]},
        {"id": "16", "name": "Беларусь", "areas": [{"id": "1002", "name": "Минск", "areas": []}]}]
    found = hh.find_areas("казань", fetch=lambda url: json.dumps(tree))
    assert found == [{"id": 88001, "name": "Казань", "path": "Россия / Республика Татарстан / Казань"}]
    assert hh.find_areas("минск", fetch=lambda url: json.dumps(tree))[0]["id"] == 1002


def test_gray_collector_started_directly_still_needs_consent(isolated_home, capsys):
    hh = load_hh()
    assert hh.main(["vacancy", "101"]) == 1
    assert "NoConsent" in capsys.readouterr().err


def test_out_must_stay_inside_the_personal_folder(isolated_home, tmp_path):
    from jobkit import config as cfg
    assert cfg.output_path("work/x.json") == (isolated_home / "work" / "x.json").resolve()
    assert cfg.output_path(isolated_home / "a.json") == (isolated_home / "a.json").resolve()
    for bad in (tmp_path / "elsewhere.json", "../outside.json"):
        with pytest.raises(ValueError, match="personal folder"):
            cfg.output_path(bad)
