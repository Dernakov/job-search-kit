"""The example letter in docs/playbook/letters.md must pass the same checks as a real one."""
from pathlib import Path

from jobkit import rules
from jobkit import tool as vt

ROOT = Path(__file__).resolve().parents[1]
FACTS = ("Бухгалтер, пять лет: первичка в 1С:Бухгалтерии, около 300 документов в месяц, "
         "сверки с 40 контрагентами. 1С:ЗУП — только выгрузки. Казань.")


def example_letter() -> str:
    text = (ROOT / "docs" / "playbook" / "letters.md").read_text(encoding="utf-8")
    quote = text[text.index("## Пример"):]
    lines = [line[2:] if line.startswith("> ") else "" for line in quote.splitlines() if line.startswith(">")]
    return "\n".join(lines).strip()


def test_example_letter_passes_validation():
    config = vt.load_config(profile={"schema_version": 1, "priority": {"role": {"ACC": 1}},
                                     "letter": {"channels": {"hh": {"must_contain": ["@example_handle"]}}}})
    letter = example_letter()
    assert len(letter) > 400
    assert rules.letter_problems(letter, FACTS, config["letter"], channel="hh") == []


def test_playbook_files_exist_and_are_linked():
    wave = (ROOT / "docs" / "playbook" / "wave.md").read_text(encoding="utf-8")
    for name in ("scoring.md", "letters.md", "statuses.md"):
        assert (ROOT / "docs" / "playbook" / name).is_file()
        assert name in wave


def test_habr_sends_one_word_to_the_site():
    import importlib.util
    spec = importlib.util.spec_from_file_location("habr_c", ROOT / "sources" / "habr" / "collector.py")
    habr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(habr)
    assert habr.site_query("аналитик данных") == "аналитик"
    assert habr.site_query("бухгалтер") == "бухгалтер"
    urls = []
    habr.search("младший аналитик данных", __import__("datetime").date(2026, 12, 1), pause=0,
                fetch=lambda url: urls.append(url) or '{"list": [], "meta": {"totalPages": 1}}')
    assert "q=%D0%B0%D0%BD%D0%B0%D0%BB%D0%B8%D1%82%D0%B8%D0%BA" in urls[0]  # "аналитик" only


def test_hh_remote_flag():
    import importlib.util
    spec = importlib.util.spec_from_file_location("hh_c", ROOT / "sources" / "hh" / "collector.py")
    hh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hh)
    urls = []

    def fetch(url):
        urls.append(url)
        return '<template id="HH-Lux-InitialState">{"vacancySearchResult": {"vacancies": []}}</template>'

    hh.search("x", 113, pages=1, remote=True, fetch=fetch, pause=lambda: None)
    assert "work_format=REMOTE" in urls[0]


def test_finish_lists_rows_in_talk(isolated_home):
    from jobkit import storage
    config = vt.load_config(profile={"schema_version": 1, "priority": {"role": {"ACC": 1}}})
    paths = storage.Paths(isolated_home, config)
    vt.create_workbook(paths.workbook, config)
    wb = vt.open_workbook(paths, config)
    vt.rewrite_sheet(wb[config["sheets"]["talk"]], "talk",
                     [{"id": 7, "status": "Общение", "company": "Лютик", "title": "Бухгалтер", "key": "hh:7"}], config)
    vt.save_workbook(wb, paths)
    storage.write_json(paths.wave, {"wave": 1, "started": "2026-12-16", "selected": [], "done": [], "finished": False})
    result = vt.do_finish(paths, config)
    assert result["in_talk"] == [{"id": 7, "company": "Лютик", "title": "Бухгалтер"}]


def test_finish_survives_a_locked_workbook(isolated_home):
    from jobkit import storage
    config = vt.load_config(profile={"schema_version": 1, "priority": {"role": {"ACC": 1}}})
    paths = storage.Paths(isolated_home, config)
    vt.create_workbook(paths.workbook, config)
    storage.write_json(paths.wave, {"wave": 1, "started": "2026-12-16", "selected": [], "done": [], "finished": False})
    paths.owner_lock_files[0].write_text("x", encoding="utf-8")  # Excel holds the workbook
    result = vt.do_finish(paths, config)
    assert result["in_talk"] is None and result["warnings"]
    assert storage.read_json(paths.wave, {})["finished"] is True  # the wave is closed anyway


def load_source(sid):
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"src_{sid}", ROOT / "sources" / sid / "collector.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_habr_multiword_query_filters_titles_by_itself(isolated_home, monkeypatch):
    import json
    habr = load_source("habr")

    def fake_search(*args, report=None, max_pages=None, **kwargs):
        report.update(errors=[], no_date=0)
        return [{"key": "habr:1", "title": "Аналитик данных"}, {"key": "habr:2", "title": "Аналитик 1С"}]

    monkeypatch.setattr(habr, "search", fake_search)
    assert habr.main(["search", "--query", "аналитик данных", "--since", "2026-12-01", "--out", "work/x.json"]) == 0
    saved = json.loads((isolated_home / "work" / "x.json").read_text(encoding="utf-8"))
    assert [c["key"] for c in saved] == ["habr:1"]


def test_checks_of_open_sources():
    gm = load_source("getmatch")
    assert gm.check(fetch=lambda url: '{"offers": [], "meta": {"total": 0}}')["ok"] is True
    assert gm.check(fetch=lambda url: "<html>captcha</html>")["ok"] is False
    tv = load_source("trudvsem")
    assert tv.check(fetch=lambda url: '{"results": {}, "meta": {"total": 0}}')["ok"] is True
    assert tv.check(fetch=lambda url: '{"status": "500"}')["ok"] is False
