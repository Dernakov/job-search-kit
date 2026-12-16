"""Telegram, LinkedIn, getmatch and trudvsem collectors on saved made-up pages (no network)."""
import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

from jobkit import sources

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load(source_id):
    spec = importlib.util.spec_from_file_location(f"{source_id}_collector", ROOT / "sources" / source_id / "collector.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def failing(url):
    raise OSError("HTTP Error 429: Too Many Requests")


def test_new_manifests_are_valid():
    found = sources.manifests()
    for sid, prefix in (("telegram", "tg"), ("linkedin", "li"), ("getmatch", "getmatch"), ("trudvsem", "trudvsem")):
        assert sid in found and not found[sid]["problems"], sid
        assert found[sid]["key_prefix"] == prefix
    assert found["linkedin"]["risk"] == "gray"
    assert found["telegram"]["link_column"] == "link_hirify"
    assert found["getmatch"]["link_column"] == found["trudvsem"]["link_column"] == "link_other"
    # Every source's link column exists in the workbook and is a link column the batch can fill.
    from jobkit import tool as vt
    for sid, m in found.items():
        if m.get("link_column"):
            assert m["link_column"] in vt.LINK_FIELDS.values(), sid
    readme = (ROOT / "sources" / "linkedin" / "README.md").read_text(encoding="utf-8")
    assert readme.lstrip().startswith("> **Серый источник.**")


def run_main_with_fake(mod, func_name, result, argv, isolated_home, monkeypatch, errors=()):
    def fake(*args, report=None, **kwargs):
        report.setdefault("errors", list(errors))
        return result

    monkeypatch.setattr(mod, func_name, fake)
    code = mod.main(argv)
    return code, json.loads((isolated_home / "work" / "raw" / "x.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- telegram

def test_telegram_parse_posts():
    tg = load("telegram")
    posts = tg.parse(fixture("tg_channel_page.html"), "example_jobs_channel")
    assert [p["id"] for p in posts] == [102, 104, 105]  # the post of another channel is skipped
    p105 = posts[2]
    assert p105["key"] == "tg:example_jobs_channel/105"
    assert p105["url"] == "https://t.me/example_jobs_channel/105"
    assert p105["published"] == "2026-12-11"  # 23:30 at UTC-2 is the next day in UTC
    assert p105["text"] == "Главный бухгалтер в ООО Лютик\nУдалёнка, 120\xa0000 & бонусы\nОткликнуться #бухгалтер"
    assert "Цитата" not in p105["text"]
    assert p105["links"] == ["https://example.com/jobs/1?a=1&b=2"]
    assert p105["closed"] is False and posts[1]["closed"] is True


def test_telegram_posts_filter_by_date_and_stop_paging():
    tg = load("telegram")
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return fixture("tg_channel_page.html")

    report = {}
    posts = tg.posts("example_jobs_channel", date(2026, 12, 1), pause=0, fetch=fake_fetch, report=report)
    assert [p["id"] for p in posts] == [105, 104]  # newest first, the old post 102 is dropped
    assert calls == ["https://t.me/s/example_jobs_channel"]  # the oldest post is older than --since: stop
    assert report == {"errors": [], "truncated": False}


def test_telegram_unreadable_channel_and_network_error_keep_partial():
    tg = load("telegram")
    report = {}
    assert tg.posts("example_jobs_channel", date(2026, 1, 1), fetch=lambda url: "<html>captcha</html>",
                    pause=0, report=report) == []
    assert "no web preview" in report["errors"][0]

    pages = iter([fixture("tg_channel_page.html")])

    def first_then_fail(url):
        try:
            return next(pages)
        except StopIteration:
            raise OSError("connection reset") from None

    report = {}
    posts = tg.posts("example_jobs_channel", date(2026, 1, 1), pause=0, fetch=first_then_fail, report=report)
    assert [p["id"] for p in posts] == [105, 104, 102]
    assert report["errors"] and "connection reset" in report["errors"][0]
    with pytest.raises(ValueError):
        tg.posts("../etc", date(2026, 1, 1), fetch=failing)


def test_telegram_main_out_relative_and_exit_code(isolated_home, monkeypatch):
    tg = load("telegram")
    argv = ["posts", "--channel", "@example_jobs_channel", "--since", "2026-12-01", "--out", "work/raw/x.json"]
    post = {"key": "tg:example_jobs_channel/1", "text": "x", "closed": False}
    code, saved = run_main_with_fake(tg, "posts", [post], argv, isolated_home, monkeypatch)
    assert code == 0 and saved == [post]
    code, saved = run_main_with_fake(tg, "posts", [post], argv, isolated_home, monkeypatch, errors=["page 2: x"])
    assert code == 1 and saved == [post]  # partial result kept, but the exit code tells about the error
    with pytest.raises(SystemExit):
        tg.main(["posts", "--channel", "bad name!", "--since", "2026-12-01", "--out", "x.json"])


# ---------------------------------------------------------------- linkedin

def test_linkedin_search_parses_and_filters_by_date():
    li = load("linkedin")
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return fixture("li_search.html") if len(calls) == 1 else ""

    report = {}
    cards = li.search("accountant", "Poland", date(2026, 11, 16), pause=0, fetch=fake_fetch, report=report,
                      today=date(2026, 12, 16))
    assert [c["key"] for c in cards] == ["li:1000000001", "li:1000000003"]  # old card dropped, undated kept
    first = cards[0]
    assert first["title"] == "Accountant & Controller" and first["company"] == "Romashka Sp. z o.o."
    assert first["location"] == "Warsaw, Poland" and first["published"] == "2026-12-10"
    assert first["href"] == "https://www.linkedin.com/jobs/view/1000000001/"
    assert "f_TPR=r2678400" in calls[0] and "start=3" in calls[1]  # 31 days; the next page starts after 3 cards
    assert report == {"errors": [], "no_date": 1}


def test_linkedin_search_429_keeps_collected():
    li = load("linkedin")
    pages = iter([fixture("li_search.html")])

    def first_then_429(url):
        try:
            return next(pages)
        except StopIteration:
            raise OSError("HTTP Error 429: Too Many Requests") from None

    report = {}
    cards = li.search("accountant", "Poland", date(2026, 1, 1), pause=0, fetch=first_then_429, report=report)
    assert len(cards) == 3
    assert "429" in report["errors"][0]


def test_linkedin_posting_text_and_errors():
    li = load("linkedin")
    info = li.posting("1000000001", fetch=lambda url: fixture("li_posting.html"))
    assert info["key"] == "li:1000000001"
    assert info["text"].splitlines() == ["We are looking for an accountant.", "Monthly closing", "VAT & reports",
                                         "in SAP", "Remote from Poland."]
    assert info["criteria"] == {"Seniority level": "Mid-Senior level", "Employment type": "Full-time"}
    assert info["closed"] is False and "error" not in info
    assert "error" in li.posting("1", fetch=lambda url: "<html>authwall</html>")
    with pytest.raises(ValueError):
        li.posting("1;rm", fetch=lambda url: "")


def test_linkedin_main_out_relative_and_exit_codes(isolated_home, monkeypatch, capsys):
    from jobkit import onboarding
    onboarding.record_sources(isolated_home, ["linkedin"], accept_risk=True)
    li = load("linkedin")
    argv = ["search", "--keywords", "x", "--location", "Poland", "--since", "2026-12-01", "--out", "work/raw/x.json"]
    code, saved = run_main_with_fake(li, "search", [{"key": "li:1"}], argv, isolated_home, monkeypatch,
                                     errors=["start=25: 429"])
    assert code == 1 and saved == [{"key": "li:1"}]
    monkeypatch.setattr(li, "PAUSE", 0)
    real = li.posting
    monkeypatch.setattr(li, "posting", lambda jid: real(jid, fetch=failing))
    capsys.readouterr()
    assert li.main(["posting", "1000000001", "abc"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert "429" in out[0]["error"] and "digits" in out[1]["error"]


# ---------------------------------------------------------------- getmatch

def test_getmatch_search_cards_filters_and_query():
    gm = load("getmatch")
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return fixture("getmatch_offers.json")

    report = {}
    cards = gm.search(date(2026, 11, 16), pause=0, fetch=fake_fetch, report=report)
    assert [c["key"] for c in cards] == ["getmatch:2000001", "getmatch:2000002", "getmatch:2000003"]
    assert calls == ["https://getmatch.ru/api/offers?offset=0&limit=100"]  # total 5 fits one page
    first = cards[0]
    assert first["href"] == "https://getmatch.ru/vacancies/2000001-analitik-dannyh"
    assert first["company"] == "Ромашка" and first["published"] == "2026-12-12"
    assert first["salary"] == {"from": 200000, "to": 260000, "currency": "RUB", "taxes": "net"}
    assert first["locations"] == ["Москва (hybrid)"] and first["location_ids"] == ["moscow__mo__russia"]
    assert first["skills"] == ["SQL", "Python"]
    assert first["summary"] == "Что делать: Строить отчёты.\nО компании: Ромашка делает сервисы."
    assert cards[1]["salary"] is None and cards[1]["imported_from"] == "hh_import"
    assert report == {"errors": [], "no_date": 0, "total": 5}

    picked = gm.search(date(2026, 11, 16), ["АНАЛИТИК", "analyst"], pause=0, fetch=lambda url: fixture(
        "getmatch_offers.json"))
    assert [c["id"] for c in picked] == ["2000001", "2000002"]


def test_getmatch_search_pages_and_error_keeps_partial():
    gm = load("getmatch")
    page = json.loads(fixture("getmatch_offers.json"))
    page["meta"]["total"] = 250
    pages = iter([json.dumps(page)])

    def first_then_captcha(url):
        return next(pages, "<html>captcha</html>")

    report = {}
    cards = gm.search(date(2026, 11, 16), pause=0, fetch=first_then_captcha, report=report)
    assert len(cards) == 3
    assert report["errors"] and report["errors"][0].startswith("offset 100:")


def test_getmatch_offer_text_and_errors():
    gm = load("getmatch")
    info = gm.offer("2000001", fetch=lambda url: fixture("getmatch_offer.json"))
    assert info["key"] == "getmatch:2000001" and info["seniority"] == "middle"
    assert info["years_of_experience"] == 2
    assert info["text"].splitlines() == ["Что делать: Строить отчёты.", "Ищем аналитика в команду.", "- SQL",
                                         "- Python & pandas"]
    assert "error" in gm.offer("2000001", fetch=lambda url: "{}")
    with pytest.raises(ValueError):
        gm.offer("1/../x", fetch=lambda url: "{}")


def test_getmatch_main_out_relative_and_exit_code(isolated_home, monkeypatch, capsys):
    gm = load("getmatch")
    argv = ["search", "--since", "2026-12-01", "--query", "аналитик", "--out", "work/raw/x.json"]
    code, saved = run_main_with_fake(gm, "search", [{"key": "getmatch:1"}], argv, isolated_home, monkeypatch)
    assert code == 0 and saved == [{"key": "getmatch:1"}]
    real = gm.offer
    monkeypatch.setattr(gm, "offer", lambda oid: real(oid, fetch=failing))
    capsys.readouterr()
    assert gm.main(["offer", "2000001"]) == 1
    assert "429" in json.loads(capsys.readouterr().out)["error"]


# ---------------------------------------------------------------- trudvsem

def test_trudvsem_search_cards_and_date_guard():
    tv = load("trudvsem")
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return fixture("trudvsem_search.json")

    report = {}
    cards = tv.search("бухгалтер", date(2026, 12, 1), region="7700000000000", pause=0, fetch=fake_fetch,
                      report=report)
    assert [c["title"] for c in cards] == ["Бухгалтер", "Помощник бухгалтера"]  # changed before --since: dropped
    assert len(calls) == 1 and calls[0].startswith(
        "https://opendata.trudvsem.ru/api/v1/vacancies/region/7700000000000?")
    assert "offset=0" in calls[0] and "limit=100" in calls[0] and "modifiedFrom=2026-12-01T00%3A00%3A00Z" in calls[0]
    first = cards[0]
    assert first["key"] == "trudvsem:00000000-0000-0000-0000-000000000001"
    assert first["ref"] == "1000000000001/00000000-0000-0000-0000-000000000001"
    assert first["published"] == "2025-03-01" and first["modified"] == "2026-12-12"
    assert first["salary"] == {"from": 90000, "to": None, "currency": "RUB"}  # "от 90000"
    assert first["location"] == "г. Москва, ул. Примерная, д. 1" and first["experience_years"] == 1
    assert "contact_person" not in first and "contacts" not in first  # contacts only in `vacancy`
    assert cards[1]["salary"] == {"from": 70000, "to": 95000, "currency": "RUB"} and cards[1]["location"] is None
    assert report == {"errors": [], "total": 3}
    with pytest.raises(ValueError):
        tv.search("x", date(2026, 1, 1), region="77/../x", fetch=failing)


def test_trudvsem_empty_answer_and_errors():
    tv = load("trudvsem")
    empty = '{"status": "200", "meta": {"total": 0, "limit": 100}, "results": {}}'
    report = {}
    assert tv.search("zzz", date(2026, 1, 1), fetch=lambda url: empty, pause=0, report=report) == []
    assert report == {"errors": [], "total": 0}
    report = {}
    assert tv.search("x", date(2026, 1, 1), fetch=lambda url: "<html>Error 502</html>", pause=0, report=report) == []
    assert report["errors"]


def test_trudvsem_vacancy_text_and_contacts():
    tv = load("trudvsem")
    urls = []

    def fake_fetch(url):
        urls.append(url)
        return fixture("trudvsem_search.json")

    info = tv.vacancy("https://trudvsem.ru/vacancy/card/1000000000001/00000000-0000-0000-0000-000000000001",
                      fetch=fake_fetch)
    assert urls == ["https://opendata.trudvsem.ru/api/v1/vacancies/vacancy/1000000000001/"
                    "00000000-0000-0000-0000-000000000001"]
    assert info["text"] == "Обязанности: Первичная документация"
    assert info["contacts"] == ["Телефон: +7 000 000-00-00"]
    assert "error" in tv.vacancy("1/00000000-0000-0000-0000-000000000009",
                                 fetch=lambda url: '{"meta": {"total": 0}, "results": {}}')
    with pytest.raises(ValueError):
        tv.vacancy("../../etc", fetch=failing)


def test_trudvsem_main_out_relative_and_exit_code(isolated_home, monkeypatch, capsys):
    tv = load("trudvsem")
    argv = ["search", "--query", "бухгалтер", "--since", "2026-12-01", "--out", "work/raw/x.json"]
    code, saved = run_main_with_fake(tv, "search", [{"key": "trudvsem:1"}], argv, isolated_home, monkeypatch,
                                     errors=["page 1: timeout"])
    assert code == 1 and saved == [{"key": "trudvsem:1"}]
    with pytest.raises(SystemExit):
        tv.main(["search", "--query", "x", "--since", "2026-12-01", "--region", "77", "--out", "x.json"])
    capsys.readouterr()
    real = tv.vacancy
    monkeypatch.setattr(tv, "vacancy", lambda ref: real(ref, fetch=failing))
    assert tv.main(["vacancy", "not-a-ref"]) == 1
    assert "error" in json.loads(capsys.readouterr().out)


def test_linkedin_login_wall_is_an_error_not_empty():
    li = load("linkedin")
    report = {}
    wall = "<html><body><div class='authwall'>Sign in</div></body></html>"
    assert li.search("x", "Poland", date(2026, 12, 1), pause=0, fetch=lambda url: wall, report=report,
                     today=date(2026, 12, 16)) == []
    assert report["errors"] and "first page" in report["errors"][0]
    report = {}
    assert li.search("x", "Poland", date(2026, 12, 1), pause=0, fetch=lambda url: "", report=report,
                     today=date(2026, 12, 16)) == []
    assert report["errors"] == []  # a truly empty answer is just "no jobs"


@pytest.mark.parametrize("sid, answer", [("getmatch", '{"meta": {"total": 0}}'), ("trudvsem", '{"status": "200"}')])
def test_json_of_another_shape_is_an_error(sid, answer):
    mod = load(sid)
    report = {}
    if sid == "getmatch":
        mod.search(date(2026, 12, 1), pause=0, fetch=lambda url: answer, report=report)
    else:
        mod.search("бухгалтер", date(2026, 12, 1), pause=0, fetch=lambda url: answer, report=report)
    assert report["errors"] and "unexpected answer" in report["errors"][0]
