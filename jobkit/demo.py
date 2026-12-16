"""Demo sandbox with made-up vacancies: try Job Desk, take screenshots, test speed.

    python run.py demo [--home sandbox-demo] [--rows 300] [--seed 1]
    python run.py demo --clean [--home sandbox-demo]
    python run.py app --home sandbox-demo

The sandbox is a separate home folder with its own profile.json, vacancies.xlsx and a signed
DEMO marker. The person's real me/ is never touched; --clean deletes only a folder with the marker.
Everything inside is fictional: a made-up accountant, companies and vacancies.
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from . import config as cfg
from . import storage
from . import tool as vt

MARKER = "DEMO"
SIGNATURE = "job-search-kit sandbox v1: made-up data only, safe to delete"
EXPECTED = {MARKER, "profile.json", "vacancies.xlsx", "vacancies.xlsx.lock", "vacancies.tmp.xlsx", "state.json",
            "texts", "work", "backups", "pending.jsonl", "pending.jsonl.lock"}
DEFAULT_DIR = cfg.ROOT / "sandbox-demo"

PROFILE = {
    "schema_version": 1,
    "salary": {"currency": "RUB", "floor": 80000, "target": 110000},
    "role_names": {"ACC": "Бухгалтер", "FIN": "Финансовый аналитик", "ADM": "Офис-менеджер"},
    "priority": {"role": {"ACC": 1, "FIN": 2, "ADM": 3},
                 "geo": {"1": "Казань", "2": "Россия, удалёнка", "3": "Другая страна, берут из России",
                         "4": "Другая страна, не указано", "5": "Нужен другой регион"}},
    "letter": {"channels": {"hh": {"must_contain": ["@example_demo"]}, "email": {"must_contain": ["@example_demo"]}}},
}
# Made-up company names (flowers), so the demo never points at a real employer.
COMPANIES = ["Лютик Ритейл", "Ромашка Логистик", "Василёк Сервис", "Тюльпан Девелопмент", "Одуванчик Производство",
             "Подсолнух Трейд", "Незабудка Сервис", "Клевер Агро", "Колокольчик Медиа", "Ландыш Строй",
             "Мимоза Фарм", "Фиалка Телеком"]
TITLES = {"ACC": ["Бухгалтер", "Бухгалтер на первичную документацию", "Бухгалтер по расчётам с поставщиками",
                  "Главный бухгалтер", "Бухгалтер-кассир"],
          "FIN": ["Финансовый аналитик", "Экономист", "Специалист по финансовому планированию"],
          "ADM": ["Офис-менеджер", "Администратор офиса"]}
CITIES = ["Казань", "Москва", "Санкт-Петербург", "удалённо", "Екатеринбург"]
FORMATS = ["удалёнка", "гибрид", "офис"]
SOURCES = [("hh", "link_hh"), ("hh", "link_hh"), ("trudvsem", "link_other"), ("telegram", "link_hirify")]
# Share of rows per sheet: most rows end up in the archive or stay new.
SHEET_SHARE = [("new", .40), ("archive", .35), ("applied", .10), ("talk", .02), ("reserve", .08), ("interview", .03),
               ("rejected", .02)]
SHEET_STATUS = {"new": ["Новая"], "archive": ["Пропустил", "Пропустил", "Закрыта", "Не актуально"],
                "applied": ["Откликнулся"], "talk": ["Общение"], "reserve": ["В резерв"],
                "interview": ["Интервью", "Оффер"], "rejected": ["Отказ"]}
PROS = ["первичка в 1С — основной опыт; удалёнка; белая зарплата",
        "сверки с контрагентами — ровно то, что делала; гибкий график",
        "отрасль знакома; офис рядом с домом"]
CONS = ["нужен 1С:ЗУП — не работала; опыт от 3 лет", "верх вилки не указан; офис 5/2",
        "много командировок; отрасль незнакома"]
LETTER = ("Здравствуйте! Вам нужен бухгалтер на первичную документацию — последние пять лет я занимаюсь именно "
          "этим: веду первичку в 1С:Бухгалтерии, около 300 документов в месяц, и сверки с 40 контрагентами. "
          "Слежу, чтобы закрывающие документы приходили вовремя, и сама напоминаю контрагентам о расхождениях.\n\n"
          "С 1С:ЗУП работала только в части выгрузок, зарплату не вела — готова быстро разобраться, программу знаю "
          "по соседним задачам. Живу в Казани, "
          "удалённый формат подходит, офис — тоже. Буду рада созвониться и ответить на вопросы.\n\n"
          "Алия, Telegram @example_demo")
TEXT = ("О компании\nСеть магазинов, работаем с 2010 года.\n\nОбязанности\n- Первичная документация в 1С\n"
        "- Сверки с поставщиками\n- Подготовка документов для главного бухгалтера\n\nТребования\n"
        "- Опыт бухгалтером от 2 лет\n- 1С:Бухгалтерия 8.3\n- Внимательность к деталям\n\nУсловия\n"
        "- Удалённо или офис в центре\n- Белая зарплата, ДМС после испытательного срока")


def is_sandbox(folder: Path) -> bool:
    """A sandbox has the signed marker and nothing but what make() creates."""
    if not folder.is_dir():
        return False
    marker = folder / MARKER
    try:
        signed = marker.is_file() and marker.read_text(encoding="utf-8").splitlines()[0] == SIGNATURE
    except (OSError, UnicodeDecodeError, IndexError):
        return False
    return signed and {p.name for p in folder.iterdir()} <= EXPECTED


def check_folder(folder: Path) -> Path:
    """Only folders named sandbox* are ever created or deleted, never the kit itself or me/."""
    folder = folder.resolve()
    root = cfg.ROOT.resolve()
    if folder == root or root.is_relative_to(folder) or folder == cfg.home_dir().resolve():
        raise SystemExit("Refusing: the sandbox must not be the kit folder, its parent or the personal folder.")
    if not folder.name.lower().startswith("sandbox"):
        raise SystemExit("Refusing: the sandbox folder name must start with 'sandbox'.")
    return folder


def _remove(folder: Path) -> None:
    """Delete the sandbox contents first and the signed marker last: if a file is locked (Excel or
    Job Desk has it open), the folder stays a recognisable sandbox and can be removed later."""
    try:
        for item in folder.iterdir():
            if item.name == MARKER:
                continue
            if item.is_dir() and not item.is_symlink():
                shutil.rmtree(item)
            else:
                item.unlink()
        (folder / MARKER).unlink()
        folder.rmdir()
    except OSError as exc:
        raise SystemExit(f"Не удалось удалить {folder} ({exc}): закройте Excel и Job Desk "
                         "с демо-данными и повторите.") from exc


def make(folder: Path, rows: int = 300, seed: int = 1) -> dict:
    folder = check_folder(folder)
    if folder.exists():
        if not is_sandbox(folder):
            raise SystemExit(f"{folder} exists and is not a sandbox (signed {MARKER} file): not touching it.")
        _remove(folder)
    folder.mkdir(parents=True)
    (folder / MARKER).write_text(SIGNATURE + "\nПробные данные. Удаляются командой `python run.py demo --clean`.\n",
                                 encoding="utf-8")
    (folder / "profile.json").write_text(json.dumps(PROFILE, ensure_ascii=False, indent=1), encoding="utf-8")
    config = vt.load_config(folder)
    paths = storage.Paths(folder, config)
    vt.create_workbook(paths.workbook, config)
    rnd = random.Random(seed)
    today = date.today()
    sheets: dict[str, list] = {code: [] for code in config["sheets"]}
    events = []
    for i in range(1, rows + 1):
        role = rnd.choice(["ACC", "ACC", "ACC", "FIN", "FIN", "ADM"])
        fmt = rnd.choice(FORMATS)
        geo = rnd.choice([1, 1, 2, 2, 3, 4, 5])
        code = rnd.choices([c for c, _ in SHEET_SHARE], [w for _, w in SHEET_SHARE])[0]
        status = rnd.choice(SHEET_STATUS[code])
        score = round(rnd.uniform(3.5, 9.4), 1)
        top = rnd.choice([None, None] + list(range(60000, 160000, 5000)))
        source, link_field = rnd.choice(SOURCES)
        added = datetime.combine(today - timedelta(days=rnd.randint(0, 40)), datetime.min.time()) + \
            timedelta(hours=rnd.randint(8, 20), minutes=rnd.randint(0, 59))
        key = f"{source}:{900000 + i}"
        row = {
            "id": i, "published": (added - timedelta(days=rnd.randint(0, 5))).date(), "status": status,
            "wave": rnd.randint(1, 12), "priority": f"{geo}-{role}-{fmt}", "company": rnd.choice(COMPANIES),
            "title": rnd.choice(TITLES[role]), "score": score, "verdict": vt.rules.verdict(score, config),
            "notes": rnd.choice(["", "", "Спросить, белая ли зарплата"]),
            "salary": f"до {top:,} ₽ на руки".replace(",", " ") if top else "не указана",
            "format_location": f"{fmt.capitalize()} · {rnd.choice(CITIES)}",
            "pros": rnd.choice(PROS), "cons": rnd.choice(CONS),
            "source": source, link_field: f"https://example.com/{source}/{i}",
            "resume": "resumes/accountant-ru.md", "recruiter": "Telegram @example_hr",
            "how_to_apply": "отклик на площадке + сопроводительное", "cover_letter": LETTER,
            "salary_top": top, "key": key,
            "outcome": f"{status}, {added:%d.%m.%Y}" if code in vt.OUTCOME_SHEETS else None,
        }
        sheets[code].append(row)
        events.append(vt.make_event(row, "", "Новая", "wave", "демо", when=added))
        if status != "Новая":
            when = added + timedelta(hours=rnd.randint(1, 72))
            first = "Откликнулся" if code in ("interview", "rejected") else status
            events.append(vt.make_event(row, "Новая", first, "app", when=when))
            if first != status:
                events.append(vt.make_event(row, first, status, "app", when=when + timedelta(days=rnd.randint(2, 9))))
        if i % 3 == 0:
            vt.save_vacancy_text(paths, key, TEXT)
    wb = vt.open_workbook(paths, config)
    for code, title in config["sheets"].items():
        sheets[code].sort(key=vt.score_sort_key)
        vt.rewrite_sheet(wb[title], code, sheets[code], config)
    events.sort(key=lambda e: e["time"])
    vt.add_history(wb, events)
    vt.save_workbook(wb, paths)
    state = storage.default_state()
    state["next_id"] = rows + 1
    storage.write_json(paths.state, state)
    return {"sandbox": str(folder), "rows": {config["sheets"][c]: len(r) for c, r in sheets.items()},
            "history_events": len(events), "next": f"python run.py app --home {folder}"}


def clean(folder: Path) -> dict:
    folder = check_folder(folder)
    if not folder.exists():
        return {"removed": False, "reason": "no such folder"}
    if not is_sandbox(folder):
        raise SystemExit(f"{folder} is not a sandbox (signed {MARKER} file and only sandbox files): not deleting it.")
    _remove(folder)
    return {"removed": True, "sandbox": str(folder)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python run.py demo", description=__doc__.splitlines()[0])
    ap.add_argument("--home", default=str(DEFAULT_DIR), help="sandbox folder (name must start with 'sandbox')")
    ap.add_argument("--rows", type=int, default=300)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--clean", action="store_true")
    a = ap.parse_args(argv)
    result = clean(Path(a.home)) if a.clean else make(Path(a.home), a.rows, a.seed)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
