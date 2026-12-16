"""Analytics on data with known answers, and the empty state."""
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from jobkit import tool as vt
from jobkit.app import analytics

TODAY = date(2026, 12, 20)


def ev(row_id, old, new, days_ago, source="app", note=""):
    return {"time": datetime.combine(TODAY - timedelta(days=days_ago), datetime.min.time()).replace(hour=10),
            "event_id": f"{row_id}-{new}-{days_ago}", "id": row_id, "key": f"hh:{row_id}",
            "from": old, "to": new, "source": source, "note": note}


def test_known_numbers():
    config = vt.load_config()
    rows, history = [], []
    # 10 vacancies added 3 days ago: 4 applied (1 -> interview -> offer, 1 -> reject), 3 skipped, 1 reserve, 2 new.
    plan = {1: "Оффер", 2: "Отказ", 3: "Откликнулся", 4: "Откликнулся", 5: "Пропустил", 6: "Пропустил",
            7: "Пропустил", 8: "В резерв", 9: "Новая", 10: "Новая"}
    for i, final in plan.items():
        rows.append({"id": i, "status": final, "score": 9 if i <= 4 else 5, "priority": f"1-{'DE' if i % 2 else 'DA'}-удалёнка",
                     "salary_top": 2000 + i * 100 if i <= 5 else None})
        history.append(ev(i, "", "Новая", 3, "wave"))
    for i in (1, 2, 3, 4):
        history.append(ev(i, "Новая", "Откликнулся", 0 if i <= 2 else 1))
    history += [ev(1, "Откликнулся", "Интервью", 0), ev(1, "Интервью", "Оффер", 0), ev(2, "Откликнулся", "Отказ", 0)]
    history += [ev(5, "Новая", "Пропустил", 1, note="зарплата"), ev(6, "Новая", "Пропустил", 1),
                ev(7, "Новая", "Пропустил", 1), ev(8, "Новая", "В резерв", 1)]
    a = analytics.compute(rows, history, config, "7", TODAY)
    assert a["kpi"] == {"applied_total": 4, "applied_today": 2, "applied_7": 4, "found": 10, "processed_pct": 80,
                        "interviews": 1, "streak": 2, "rejected": 1, "reject_pct": 25}
    assert [f["n"] for f in a["funnel"]] == [10, 8, 4, 1, 1]
    assert a["outcomes"] == {"Откликнулся": 4, "Пропустил": 3, "В резерв": 1, "Закрыта": 0, "Не актуально": 0}
    assert a["reasons"] == {"зарплата": 1}
    assert {r["name"]: r["found"] for r in a["roles"]} == {"DE": 5, "DA": 5}
    de = next(s for s in a["salary"] if s["group"] == "role" and s["name"] == "DE")
    assert de["n"] == 3 and de["median"] == 2300  # 2100, 2300, 2500
    assert a["salary_missing_pct"] == 50
    assert a["quality"] == {"avg_applied": 9.0, "avg_skipped": 5.0, "high_skipped": 0, "high_total": 4, "low_applied": 0}
    assert a["estimated_added"] == 0
    rp = a["replies"]
    expected = {"applied": 4, "waiting": 2, "rejected": 1, "interview": 1, "offer": 1, "closed": 0,
                "reject_pct": 25, "reply_pct": 50}
    assert {k: rp[k] for k in expected} == expected
    assert {r["name"]: (r["applied"], r["rejected"]) for r in rp["roles"]} == {"DE": (2, 0), "DA": (2, 1)}


def test_empty_state_is_zeros():
    a = analytics.compute([], [], vt.load_config(), "all", TODAY)
    assert a["kpi"]["found"] == 0 and a["kpi"]["processed_pct"] == 0 and a["salary"] == []
    assert all(d["n"] == 0 for d in a["per_day"]) and a["hints"] == []


def test_undone_and_repeated_applications_count_once():
    h = [ev(1, "Новая", "Откликнулся", 0), ev(1, "Откликнулся", "Новая", 0, note="отмена"),
         ev(2, "Новая", "Откликнулся", 1), ev(2, "Откликнулся", "Новая", 1, source="excel"),
         ev(2, "Новая", "Откликнулся", 0),
         ev(3, "Новая", "Пропустил", 0, note="зарплата"), {**ev(3, "Пропустил", "Пропустил", 0, source="reason", note="формат"),
                                                           "time": datetime.combine(TODAY, datetime.min.time()).replace(hour=11)}]
    assert analytics.applications(h) == {2: TODAY - timedelta(days=1)}
    rows = [{"id": 1, "status": "Новая"}, {"id": 2, "status": "Откликнулся"}, {"id": 3, "status": "Пропустил"}]
    a = analytics.compute(rows, h, vt.load_config(), "7", TODAY)
    assert a["kpi"]["applied_today"] == 0 and a["kpi"]["applied_total"] == 1
    assert a["kpi"]["streak"] == 1  # nothing yet today, yesterday counts
    assert a["reasons"] == {"формат": 1}  # one reason per vacancy, the latest


def test_rows_from_before_history_are_counted():
    """Old rows have no "added" event: the first action dates them; "all" takes even undated rows."""
    config = vt.load_config()
    rows = [{"id": 1, "status": "Отказ", "priority": "1-DA-офис", "published": None},
            {"id": 2, "status": "Откликнулся", "priority": "1-DE-офис", "published": None},
            {"id": 3, "status": "Новая", "priority": "1-DE-офис", "published": None},
            {"id": 4, "status": "Откликнулся", "priority": "1-BA-офис", "published": None}]  # applied outside the app
    history = [ev(1, "Новая", "Откликнулся", 0), ev(1, "Откликнулся", "Отказ", 0), ev(2, "Новая", "Откликнулся", 0)]
    a = analytics.compute(rows, history, config, "today", TODAY)
    assert a["kpi"]["found"] == 2 and a["kpi"]["applied_total"] == 2  # rows 3 and 4: date unknown
    assert a["replies"]["applied"] == 2 and a["replies"]["rejected"] == 1 and a["kpi"]["reject_pct"] == 50
    assert a["estimated_added"] == 2  # only rows of this period's cohort
    a = analytics.compute(rows, history, config, "30", TODAY)
    assert a["kpi"]["found"] == 2  # undated rows stay out of a dated period
    a = analytics.compute(rows, history, config, "all", TODAY)
    assert a["kpi"]["found"] == 4 and a["estimated_added"] == 4
    assert a["replies"]["applied"] == 3 and a["kpi"]["applied_total"] == 3 and a["replies"]["waiting"] == 2


def test_click_without_a_day_still_counts_for_all_time():
    rows = [{"id": 1, "status": "Откликнулся", "priority": "1-DA-офис"}]
    history = [{**ev(1, "Новая", "Откликнулся", 0), "time": "не дата"}]
    a = analytics.compute(rows, history, vt.load_config(), "all", TODAY)
    assert a["replies"]["applied"] == 1 and a["kpi"]["applied_total"] == 1
    assert analytics.compute(rows, history, vt.load_config(), "7", TODAY)["replies"]["applied"] == 0


def test_talk_status_is_a_reply_and_a_corrected_interview_does_not_count():
    """"Общение" is a reply without an interview; Интервью taken back to Общение was a mistake."""
    h = [ev(1, "Новая", "Откликнулся", 2), ev(1, "Откликнулся", "Интервью", 1), ev(1, "Интервью", "Общение", 0),
         ev(2, "Новая", "Откликнулся", 2), ev(2, "Откликнулся", "Интервью", 1), ev(2, "Интервью", "Отказ", 0),
         ev(3, "Новая", "Откликнулся", 2)]
    rows = [{"id": 1, "status": "Общение"}, {"id": 2, "status": "Отказ"}, {"id": 3, "status": "Откликнулся"}]
    a = analytics.compute(rows, h, vt.load_config(), "7", TODAY)
    rp = a["replies"]
    assert (rp["applied"], rp["waiting"], rp["talk"], rp["rejected"], rp["interview"]) == (3, 1, 1, 1, 1)
    assert rp["reply_pct"] == 67  # Общение and Отказ are replies
    assert a["kpi"]["interviews"] == 1  # only row 2: its interview ended in a rejection, not a correction


def test_undone_correction_keeps_the_interview():
    """Интервью -> Общение, then the click is undone in the same second: the interview stands."""
    h = [ev(1, "Новая", "Откликнулся", 2), ev(1, "Откликнулся", "Интервью", 1),
         ev(1, "Интервью", "Общение", 0), ev(1, "Общение", "Интервью", 0, note="отмена")]
    a = analytics.compute([{"id": 1, "status": "Интервью"}], h, vt.load_config(), "7", TODAY)
    assert a["kpi"]["interviews"] == 1 and a["replies"]["talk"] == 0
