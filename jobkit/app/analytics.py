"""Numbers for the analytics tab, computed from the rows and the «История» sheet."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from statistics import median, quantiles

from .. import rules

DOWNGRADE_TO = {"Откликнулся", "Общение"}  # moving back here means the earlier status was wrong
APPLIED_LIKE = {"Откликнулся", "Общение", "Интервью", "Оффер", "Отказ"}  # a reply means there was an application
PERIODS = {"today": 0, "7": 7, "30": 30, "all": None}


def _day(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and len(value) >= 10:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def applications(history: list[dict]) -> dict:
    """Vacancy id -> day of its (still valid) application.

    One application per vacancy: an undo ("отмена") of "Откликнулся" cancels it,
    a later new application counts with its own day.
    """
    out: dict = {}
    for h in sorted(history, key=lambda h: (h["time"] if isinstance(h["time"], datetime) else datetime.min)):
        if h["to"] == "Откликнулся":
            out.setdefault(h["id"], _day(h["time"]))
        elif h["from"] == "Откликнулся" and (h.get("note") or "") == "отмена":
            out.pop(h["id"], None)
    return out


def _parts(priority) -> tuple[str, str, str]:
    """'1-DE-удалёнка' -> ('1', 'DE', 'удалёнка'); broken labels go to '?'."""
    bits = str(priority or "").split("-", 2)
    return (bits + ["?", "?", "?"])[:3] if len(bits) == 3 else ("?", "?", "?")


def _spread(values: list[float]) -> dict | None:
    if not values:
        return None
    if len(values) == 1:
        return {"n": 1, "median": values[0], "q1": values[0], "q3": values[0]}
    q1, _, q3 = quantiles(values, n=4, method="inclusive")
    return {"n": len(values), "median": round(median(values)), "q1": round(q1), "q3": round(q3)}


def compute(rows: list[dict], history: list[dict], config: dict, period: str = "30",
            today: date | None = None) -> dict:
    today = today or date.today()
    days = PERIODS.get(period, 30)
    # "7 days" = today and the 6 days before it.
    start = None if days is None else today - timedelta(days=max(days - 1, 0))
    in_period = (lambda d: d is not None and (start is None or d >= start) and d <= today)
    # "All time" covers every row, even one whose date is unknown.
    in_cohort = (lambda d: start is None or in_period(d))

    by_id: dict = {}
    for h in sorted(history, key=lambda h: (h["time"] if isinstance(h["time"], datetime) else datetime.min)):
        by_id.setdefault(h["id"], []).append(h)  # each row's events in time order

    # When each vacancy was added: the "added" event. Rows older than the «История» sheet have none:
    # the first action with the row is the closest known date (it was found by then), else the publication date.
    added_day = {}
    for r in rows:
        events = by_id.get(r.get("id"), [])
        ev = next((h for h in events if h["source"] == "wave" and h["to"] == "Новая"), None)
        if ev:
            added_day[r["id"]] = _day(ev["time"])
        else:
            first = min((d for d in (_day(h["time"]) for h in events) if d), default=None)
            added_day[r["id"]] = first or _day(r.get("published"))
    cohort = [r for r in rows if in_cohort(added_day.get(r.get("id")))]
    estimated = sum(1 for r in cohort if not any(h["source"] == "wave" and h["to"] == "Новая"
                                                  for h in by_id.get(r.get("id"), [])))

    status = lambda r: (r.get("status") or "Новая").strip() or "Новая"  # noqa: E731

    def corrected(i, events) -> bool:
        """A status later taken back to an earlier stage was a mistake (e.g. Интервью -> Общение).
        Order is the position in the already sorted per-row history, not the timestamp (seconds may tie)."""
        h = events[i]
        return any(e["from"] == h["to"] and e["to"] in DOWNGRADE_TO for e in events[i + 1:])

    def reached(r, statuses) -> bool:
        if status(r) in statuses:
            return True
        events = by_id.get(r.get("id"), [])
        return any(h["to"] in statuses and not corrected(i, events) for i, h in enumerate(events))

    valid_apps = applications(history)  # undone applications do not count
    applied = [r for r in cohort if r["id"] in valid_apps or status(r) in APPLIED_LIKE]
    applied_ids = {r["id"] for r in applied}
    # Applied and then returned to "Новые" still counts as processed: the funnel never grows.
    processed = [r for r in cohort if status(r) != "Новая" or r["id"] in applied_ids]
    interview = [r for r in cohort if reached(r, {"Интервью", "Оффер"})]
    offer = [r for r in cohort if reached(r, {"Оффер"})]

    # Activity: one application per vacancy, undone ones excluded.
    apply_days = list(valid_apps.values())
    n_days = 14 if days in (0, 7) else 30
    per_day = []
    for i in range(n_days - 1, -1, -1):
        d = today - timedelta(days=i)
        per_day.append({"day": d.isoformat(), "n": sum(1 for x in apply_days if x == d)})
    streak = 0
    d = today if today in apply_days else today - timedelta(days=1)  # no clicks yet today: streak not broken
    while d in apply_days:
        streak += 1
        d -= timedelta(days=1)

    # Applications sent in the period (by application day). "All" takes every application, also rows
    # marked as applied outside the app and clicks whose day is unknown.
    if start is None:
        sent = [r for r in rows if r.get("id") in valid_apps or status(r) in APPLIED_LIKE]
    else:
        sent = [r for r in rows if in_period(valid_apps.get(r.get("id")))]

    def reply_counts(rs) -> dict:
        n = len(rs)
        rejected = sum(1 for r in rs if status(r) == "Отказ")
        waiting = sum(1 for r in rs if status(r) == "Откликнулся")
        out = {"applied": n, "waiting": waiting, "rejected": rejected,
               "talk": sum(1 for r in rs if status(r) == "Общение"),
               "interview": sum(1 for r in rs if reached(r, {"Интервью", "Оффер"})),
               "offer": sum(1 for r in rs if reached(r, {"Оффер"})),
               "closed": sum(1 for r in rs if status(r) not in APPLIED_LIKE)}  # closed or withdrawn after applying
        out["reject_pct"] = round(rejected / n * 100) if n else 0
        out["reply_pct"] = round((n - waiting - out["closed"]) / n * 100) if n else 0
        return out
    replies = reply_counts(sent)
    by_role: dict[str, list] = {}
    for r in sent:
        by_role.setdefault(_parts(r.get("priority"))[1], []).append(r)
    replies["roles"] = sorted(({"name": k, **reply_counts(v)} for k, v in by_role.items()), key=lambda x: -x["applied"])

    # Outcomes of processed vacancies and skip reasons.
    outcome_names = ["Откликнулся", "Пропустил", "В резерв", "Закрыта", "Не актуально"]
    outcomes = {k: 0 for k in outcome_names}
    for r in processed:
        key = "Откликнулся" if reached(r, APPLIED_LIKE) else status(r)
        if key in outcomes:
            outcomes[key] += 1
    last_reason: dict = {}  # one reason per vacancy: the latest one
    for h in sorted(history, key=lambda h: (h["time"] if isinstance(h["time"], datetime) else datetime.min)):
        note = (h.get("note") or "").strip()
        if note and note != "отмена" and in_period(_day(h["time"])) and \
                (h["source"] == "reason" or (h["to"] == "Пропустил" and h["source"] == "app")):
            last_reason[h["id"]] = note
    reasons: dict[str, int] = {}
    for note in last_reason.values():
        reasons[note] = reasons.get(note, 0) + 1

    def breakdown(key_fn) -> list[dict]:
        groups: dict[str, dict] = {}
        for r in cohort:
            g = groups.setdefault(key_fn(r), {"found": 0, "applied": 0, "interview": 0})
            g["found"] += 1
            g["applied"] += reached(r, APPLIED_LIKE)
            g["interview"] += reached(r, {"Интервью", "Оффер"})
        return sorted(({"name": k, **v} for k, v in groups.items()), key=lambda x: -x["found"])

    geo_names = config["priority"]["geo"]
    roles = breakdown(lambda r: _parts(r.get("priority"))[1])
    formats = breakdown(lambda r: _parts(r.get("priority"))[2])
    geos = breakdown(lambda r: geo_names.get(_parts(r.get("priority"))[0], "не определено"))

    # Salary: top of the net range in the user's currency, by role and by format.
    with_salary = [r for r in cohort if isinstance(r.get("salary_top"), (int, float))]
    salary = []
    for label, fn in (("role", lambda r: _parts(r.get("priority"))[1]), ("format", lambda r: _parts(r.get("priority"))[2])):
        groups: dict[str, list] = {}
        for r in with_salary:
            groups.setdefault(fn(r), []).append(float(r["salary_top"]))
        for name, vals in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            salary.append({"group": label, "name": name, **_spread(sorted(vals))})

    # Quality of matching: does the score predict the user's choice?
    def avg(rs):
        vals = [r["score"] for r in rs if isinstance(r.get("score"), (int, float))]
        return round(sum(vals) / len(vals), 1) if vals else None
    skipped = [r for r in processed if status(r) == "Пропустил"]
    high = [r for r in processed if isinstance(r.get("score"), (int, float)) and r["score"] >= 8]
    quality = {
        "avg_applied": avg(applied), "avg_skipped": avg(skipped),
        "high_skipped": sum(1 for r in high if status(r) == "Пропустил"), "high_total": len(high),
        "low_applied": sum(1 for r in applied if isinstance(r.get("score"), (int, float)) and r["score"] < 5),
    }
    hints = []
    if quality["avg_applied"] is not None and quality["avg_skipped"] is not None:
        if quality["avg_applied"] - quality["avg_skipped"] >= 1:
            hints.append("Оценка хорошо предсказывает выбор: отклики в среднем оценены выше пропусков.")
        else:
            hints.append("Оценки откликов и пропусков почти не различаются: веса оценки стоит пересмотреть.")
    if processed:
        share_bad = (outcomes["Пропустил"] + outcomes["Закрыта"] + outcomes["Не актуально"]) / len(processed)
        if share_bad >= .5:
            hints.append(f"{round(share_bad * 100)}% разобранного ушло в архив: отбор вакансий стоит сузить.")
    if reasons:
        top = max(reasons.items(), key=lambda kv: kv[1])
        hints.append(f"Частая причина пропуска: «{top[0]}» ({top[1]}).")

    return {
        "period": period, "estimated_added": estimated,
        "kpi": {
            "applied_total": len(sent),  # same base as the replies block and the rejection share
            "applied_today": sum(1 for x in apply_days if x == today),
            "applied_7": sum(1 for x in apply_days if x and today - timedelta(days=6) <= x <= today),
            "found": len(cohort),
            "processed_pct": round(len(processed) / len(cohort) * 100) if cohort else 0,
            "interviews": len(interview), "streak": streak,
            "rejected": replies["rejected"], "reject_pct": replies["reject_pct"],
        },
        "replies": replies,
        "per_day": per_day,
        "funnel": [{"name": n, "n": len(x)} for n, x in (("Найдено", cohort), ("Разобрано", processed),
                                                         ("Отклики", applied), ("Интервью", interview),
                                                         ("Оффер", offer))],
        "outcomes": outcomes, "reasons": reasons, "roles": roles, "formats": formats, "geos": geos,
        "salary": salary, "salary_sign": rules.currency_sign(rules.display_currency(config)),
        "salary_missing_pct": round((1 - len(with_salary) / len(cohort)) * 100) if cohort else 0,
        "quality": quality, "hints": hints,
    }
