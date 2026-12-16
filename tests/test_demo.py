"""Demo sandbox: made-up data only, and it never touches anything but its own folder."""
import pytest

from jobkit import demo
from jobkit import tool as vt


def test_make_and_clean(tmp_path):
    box = tmp_path / "sandbox-demo"
    result = demo.make(box, rows=40, seed=3)
    assert sum(result["rows"].values()) == 40
    assert demo.is_sandbox(box) and (box / "profile.json").is_file()
    config = vt.load_config(box)
    assert config["role_names"]["ACC"] == "Бухгалтер" and config["salary"]["currency"] == "RUB"
    demo.make(box, rows=10, seed=3)  # rebuilding an existing sandbox is fine
    assert demo.clean(box)["removed"] is True and not box.exists()


def test_refuses_folders_that_are_not_sandboxes(tmp_path):
    with pytest.raises(SystemExit, match="sandbox"):
        demo.make(tmp_path / "my-documents", rows=5)
    stranger = tmp_path / "sandbox-x"
    stranger.mkdir()
    (stranger / "DEMO").write_text("hello", encoding="utf-8")  # unsigned marker
    with pytest.raises(SystemExit, match="not a sandbox"):
        demo.clean(stranger)
    (stranger / "DEMO").write_text(demo.SIGNATURE + "\n", encoding="utf-8")
    (stranger / "photo.jpg").write_text("x", encoding="utf-8")  # something the demo never creates
    with pytest.raises(SystemExit, match="not a sandbox"):
        demo.clean(stranger)
    assert stranger.exists()


def test_demo_letter_passes_validation():
    config = vt.load_config(profile=demo.PROFILE)
    facts = "пять лет; около 300 документов; 40 контрагентов; 1С:Бухгалтерия; 1С:ЗУП"
    assert vt.rules.letter_problems(demo.LETTER, facts, config["letter"], channel="hh") == []


def test_locked_file_keeps_the_marker(tmp_path, monkeypatch):
    import pathlib
    box = tmp_path / "sandbox-lock"
    demo.make(box, rows=5)
    real_unlink = pathlib.Path.unlink

    def locked(self, *args, **kwargs):
        if self.name == "vacancies.xlsx":
            raise PermissionError("in use by Excel")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "unlink", locked)
    with pytest.raises(SystemExit, match="закройте Excel"):
        demo.clean(box)
    monkeypatch.setattr(pathlib.Path, "unlink", real_unlink)
    assert demo.is_sandbox(box)  # still recognised: clean works once the file is free
    assert demo.clean(box)["removed"] is True


def test_file_named_like_a_sandbox_is_not_a_sandbox(tmp_path):
    f = tmp_path / "sandbox-file"
    f.write_text("x", encoding="utf-8")
    assert demo.is_sandbox(f) is False
