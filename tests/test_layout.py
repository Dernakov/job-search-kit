"""Tests for the workbook layout created by `python run.py init`."""

from datetime import date

import pytest
from openpyxl import Workbook, load_workbook

from jobkit import tool as vt
from test_mechanics import TEST_PROFILE


@pytest.fixture
def config():
    return vt.load_config(profile=TEST_PROFILE)


@pytest.fixture
def workbook_path(tmp_path, config):
    path = tmp_path / "vacancies.xlsx"
    vt.create_workbook(path, config)
    return path


def test_all_sheets_in_order(workbook_path, config):
    wb = load_workbook(workbook_path)
    # Vacancy sheets in order, then the hidden service sheet with the layout version.
    assert wb.sheetnames == [*config["sheets"].values(), vt.META_SHEET]
    assert wb[vt.META_SHEET].sheet_state == "hidden"
    assert vt.workbook_schema_version(wb) == vt.WORKBOOK_SCHEMA_VERSION


def test_newer_workbook_layout_is_refused(tmp_path, config):
    from jobkit import storage
    paths = storage.Paths(tmp_path, config)
    vt.create_workbook(paths.workbook, config)
    wb = load_workbook(paths.workbook)
    wb[vt.META_SHEET]["B1"] = vt.WORKBOOK_SCHEMA_VERSION + 1
    wb.save(paths.workbook)
    with pytest.raises(ValueError, match="newer version"):
        vt.open_workbook(paths, config)


def test_headers_and_hidden_key(workbook_path):
    ws = load_workbook(workbook_path)["Новые"]
    headers = [c.value for c in ws[1]]
    assert headers == [c.title for c in vt.COLUMNS]
    assert headers[0] == "№"
    assert ws.column_dimensions[vt.col_letter("key")].hidden


def test_outcome_column_only_on_rejected_and_archive(workbook_path):
    wb = load_workbook(workbook_path)
    letter = vt.col_letter("outcome")
    assert wb["Новые"].column_dimensions[letter].hidden
    assert not wb["Отказы"].column_dimensions[letter].hidden
    assert not wb["Архив"].column_dimensions[letter].hidden


def test_status_dropdown(workbook_path, config):
    ws = load_workbook(workbook_path)["Новые"]
    dvs = ws.data_validations.dataValidation
    assert len(dvs) == 1
    dv = dvs[0]
    assert dv.type == "list"
    for status in config["statuses"]:
        assert status in dv.formula1
    letter = vt.col_letter("status")
    assert f"{letter}2:{letter}{vt.MAX_ROWS}" in str(dv.sqref)


def test_red_rule_uses_threshold(workbook_path, config):
    ws = load_workbook(workbook_path)["Новые"]
    rules = [r for rng in ws.conditional_formatting for r in rng.rules]
    assert len(rules) == 1
    formula = rules[0].formula[0]
    assert f"<{config['score']['red_below']}" in formula
    assert f"${vt.col_letter('score')}2" in formula


def test_layout_is_idempotent(tmp_path, config):
    ws = Workbook().active
    vt.apply_layout(ws, "new", config)
    vt.apply_layout(ws, "new", config)
    assert len(ws.data_validations.dataValidation) == 1
    assert len([r for rng in ws.conditional_formatting for r in rng.rules]) == 1


def test_never_overwrites(workbook_path, config):
    with pytest.raises(FileExistsError):
        vt.create_workbook(workbook_path, config)


def test_write_row_with_links_survives_save(workbook_path):
    wb = load_workbook(workbook_path)
    ws = wb["Новые"]
    vt.write_row(ws, 2, {"id": 1, "company": "Ромашка", "score": 4.2,
                         "link_hh": "https://hh.ru/vacancy/1", "link_habr": None})
    wb.save(workbook_path)

    ws = load_workbook(workbook_path)["Новые"]
    cell = ws.cell(row=2, column=vt.COLUMN_INDEX["link_hh"])
    assert cell.value == "hh"
    assert cell.hyperlink.target == "https://hh.ru/vacancy/1"
    assert ws.cell(row=2, column=vt.COLUMN_INDEX["link_habr"]).value is None
    assert ws.cell(row=2, column=vt.COLUMN_INDEX["score"]).value == 4.2


def test_write_row_rejects_unknown_key_and_bad_link(workbook_path):
    ws = load_workbook(workbook_path)["Новые"]
    with pytest.raises(KeyError):
        vt.write_row(ws, 2, {"compnay": "typo"})
    with pytest.raises(ValueError):
        vt.write_row(ws, vt.MAX_ROWS + 1, {"id": 1})


def test_cli_init_refuses_existing(workbook_path, capsys):
    assert vt.main(["--home", str(workbook_path.parent), "init", "--path", str(workbook_path)]) == 1
    assert "already exists" in capsys.readouterr().err


@pytest.mark.parametrize("text", ["=1+1", '=HYPERLINK("http://evil","x")', "+cmd", "-1", "@SUM(1)"])
def test_formula_like_text_stays_text(workbook_path, text):
    wb = load_workbook(workbook_path)
    vt.write_row(wb["Новые"], 2, {"company": text})
    wb.save(workbook_path)
    cell = load_workbook(workbook_path)["Новые"].cell(row=2, column=vt.COLUMN_INDEX["company"])
    assert cell.data_type == "s"
    assert cell.value == text


def test_control_chars_and_long_text(workbook_path):
    wb = load_workbook(workbook_path)
    vt.write_row(wb["Новые"], 2, {"pros": "a\x07b\x00c", "cover_letter": "x" * 40000})
    wb.save(workbook_path)
    ws = load_workbook(workbook_path)["Новые"]
    assert ws.cell(row=2, column=vt.COLUMN_INDEX["pros"]).value == "abc"
    letter = ws.cell(row=2, column=vt.COLUMN_INDEX["cover_letter"]).value
    assert len(letter) == vt.MAX_TEXT and letter.endswith("…")


@pytest.mark.parametrize("url", ["javascript:alert(1)", "https://a.b/ x", 'https://a.b/"=1', "https://",
                                 "file:///" + "C:" + "/x", "https://a.b/" + "x" * 3000])
def test_bad_links_become_plain_text(url):
    ws = Workbook().active
    cell = ws.cell(row=2, column=vt.COLUMN_INDEX["link_hh"])
    assert vt.set_link(cell, url) is False
    assert cell.hyperlink is None
    assert cell.data_type == "s"


def test_uppercase_scheme_ok_and_clearing_resets_font():
    ws = Workbook().active
    cell = ws.cell(row=2, column=vt.COLUMN_INDEX["link_hh"])
    assert vt.set_link(cell, "HTTPS://hh.ru/vacancy/1") is True
    assert cell.font.underline == "single"
    assert vt.set_link(cell, None) is True
    assert cell.value is None and cell.hyperlink is None and not cell.font.underline


def test_date_gets_format(workbook_path):
    wb = load_workbook(workbook_path)
    vt.write_row(wb["Новые"], 2, {"published": date(2026, 12, 11)})
    assert wb["Новые"].cell(row=2, column=vt.COLUMN_INDEX["published"]).number_format == vt.DATE_FORMAT


def test_relayout_after_load_keeps_single_rules(workbook_path, config):
    wb = load_workbook(workbook_path)
    for code, title in config["sheets"].items():
        vt.apply_layout(wb[title], code, config)
    wb.save(workbook_path)
    ws = load_workbook(workbook_path)["Новые"]
    assert len(ws.data_validations.dataValidation) == 1
    assert len([r for rng in ws.conditional_formatting for r in rng.rules]) == 1
    assert ws.column_dimensions[vt.col_letter("key")].hidden


def test_cli_init_creates_file(tmp_path):
    path = tmp_path / "sub" / "v.xlsx"
    assert vt.main(["--home", str(path.parent), "init", "--path", str(path)]) == 0
    assert path.exists()
    assert not path.with_suffix(".tmp.xlsx").exists()


def test_config_validation_catches_typos(config):
    bad = {**config, "statuses": {**config["statuses"], "Новый статус": "nosuchsheet"}}
    with pytest.raises(ValueError):
        vt.validate_config(bad)
    bad = {**config, "statuses": {**config["statuses"], "a,b": "new"}}
    with pytest.raises(ValueError):
        vt.validate_config(bad)


def test_relayout_moves_old_column_order(tmp_path):
    """A workbook saved with an older column order is refused until relayout,
    and relayout keeps every value in its own column."""
    from jobkit.storage import Paths
    config = vt.load_config(profile=TEST_PROFILE)
    paths = Paths(tmp_path, config)
    vt.create_workbook(paths.workbook, config)
    wb = load_workbook(paths.workbook)
    ws = wb["Новые"]
    # Simulate the old layout: status moved to the end of the header row.
    old = [c for c in vt.COLUMNS if c.key != "status"] + [vt.COLUMNS[vt.COLUMN_INDEX["status"] - 1]]
    for i, c in enumerate(old, start=1):
        ws.cell(row=1, column=i, value=c.title)
    row = {"id": 7, "company": "ACME", "status": "Откликнулся", "score": 8.1}
    for i, c in enumerate(old, start=1):
        if c.key in row:
            ws.cell(row=2, column=i, value=row[c.key])
        if c.key == "link_hh":
            ws.cell(row=2, column=i, value="hh").hyperlink = "https://hh.ru/vacancy/1"
    ws.cell(row=1, column=len(old) + 1, value="Мои пометки")
    wb.save(paths.workbook)

    with pytest.raises(ValueError, match="relayout"):
        vt.open_workbook(paths, config)
    report = vt.do_relayout(paths, config)
    assert report["dropped_columns"] == {"Новые": ["Мои пометки"]}
    wb = vt.open_workbook(paths, config)  # every sheet passes the layout check
    ws = wb["Новые"]
    assert ws.cell(row=1, column=3).value == "Статус"
    assert ws.freeze_panes == "D2"
    got = vt.read_rows(ws)[0]
    assert (got["id"], got["company"], got["status"], got["score"]) == (7, "ACME", "Откликнулся", 8.1)
    assert got["link_hh"] == "https://hh.ru/vacancy/1"
    assert got["notes"] is None


@pytest.mark.parametrize("bad", ["2", 0, True])
def test_damaged_meta_version_is_refused(tmp_path, config, bad):
    from jobkit import storage
    paths = storage.Paths(tmp_path, config)
    vt.create_workbook(paths.workbook, config)
    wb = load_workbook(paths.workbook)
    wb[vt.META_SHEET]["B1"] = bad
    wb.save(paths.workbook)
    with pytest.raises(ValueError, match="повреждён"):
        vt.open_workbook(paths, config)
