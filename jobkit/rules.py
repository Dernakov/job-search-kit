"""Pure rules: score, salary, priority, name normalization, cover letter checks.

No file or network access here, so everything is easy to test.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

# ---------------------------------------------------------------- names

_LEGAL_FORMS = {
    "ооо", "зао", "оао", "пао", "ао", "ип", "чуп", "уп", "оду", "тоо", "llc", "ltd", "inc",
    "gmbh", "corp", "co", "sp", "z", "o", "oo", "llp", "plc",
}

_TRANSLIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z",
    "и": "i", "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})


# Legal forms are compared after transliteration, so "ООО" and "OOO" both go.
_LEGAL_FORMS = {w.translate(_TRANSLIT) for w in _LEGAL_FORMS}


def normalize_name(text: str | None) -> str:
    """Lowercase, transliterate, drop quotes, punctuation and legal forms."""
    if not text:
        return ""
    s = text.lower().translate(_TRANSLIT)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    words = [w for w in s.split() if w not in _LEGAL_FORMS]
    return " ".join(words)


def is_blacklisted(company: str | None, blacklist: list[str]) -> bool:
    """Match by the company field only: the whole name or its leading words.

    "Ромашка", "ООО «Ромашка Софт»" and "Romashka Group" match "Ромашка";
    "Ромашкино" does not.
    """
    name = normalize_name(company)
    if not name:
        return False
    for entry in blacklist:
        bad = normalize_name(entry)
        if bad and (name == bad or name.startswith(bad + " ")):
            return True
    return False


# ---------------------------------------------------------------- priority

def priority_label(geo: int, role: str, fmt: str) -> str:
    return f"{geo}-{role}-{fmt}"


def priority_sort_key(candidate: dict, config: dict) -> tuple:
    """Lower sorts first: geography, then role, then format, then coarse score."""
    pr = config["priority"]
    geo = int(candidate.get("geo", 4))
    role = pr["role"].get(candidate.get("role", ""), 9)
    fmt = pr["format"].get(candidate.get("format_code", ""), 9)
    coarse = float(candidate.get("coarse_score") or 0)
    return (geo, role, fmt, -coarse)


# ---------------------------------------------------------------- money

def parse_cbr_rates(xml_data: bytes | str) -> dict[str, float]:
    """Parse cbr.ru XML_daily: rubles per one unit of each currency.

    Bytes are preferred: the parser then honours the windows-1251 declaration.
    """
    root = ET.fromstring(xml_data)
    rates = {"RUB": 1.0}
    for valute in root.findall("Valute"):
        code = valute.findtext("CharCode")
        nominal = float(valute.findtext("Nominal").replace(",", "."))
        value = float(valute.findtext("Value").replace(",", "."))
        if code and nominal > 0 and value > 0:
            rates[code] = value / nominal
    if len(rates) == 1:
        raise ValueError("CBR answer has no exchange rates")
    return rates


CURRENCY_SIGNS = {"RUB": "₽", "USD": "$", "EUR": "€", "KZT": "₸", "BYN": "BYN", "UAH": "₴", "GEL": "₾",
                  "AMD": "֏", "AZN": "₼"}  # others are shown by their code (KGS, UZS, ...)


def currency_sign(code: str) -> str:
    return CURRENCY_SIGNS.get(code.upper(), code.upper())


def convert(amount: float, currency: str, target: str, rates: dict[str, float]) -> float:
    """Convert between currencies. `rates` are rubles per one unit (as the CBR publishes them)."""
    currency, target = currency.upper(), target.upper()
    if currency == target:
        return float(amount)
    for code in (currency, target):
        if code not in rates:
            raise KeyError(f"No exchange rate for {code}")
    return amount * rates[currency] / rates[target]


def display_currency(config: dict) -> str:
    """The user's salary currency (profile `salary.currency`)."""
    return config["salary"]["currency"].upper()


PERIODS = {"month": 1, "year": 12}  # salary.period: how many months the stated amount covers


def net_salary(salary: dict | None, rates: dict, config: dict) -> dict | None:
    """Convert a vacancy salary to net per month in the user's currency.

    salary = {"min": 150000, "max": 200000, "currency": "RUB", "gross": true}
    Returns {"min", "max", "top", "top_is_min", "as_stated", "currency"} or None if no salary.
    """
    if not salary:
        return None
    if not isinstance(salary, dict):
        raise ValueError("salary must be an object")
    lo_raw, hi_raw = salary.get("min"), salary.get("max")
    if lo_raw is None and hi_raw is None:
        return None
    for x in (lo_raw, hi_raw):
        if x is not None and (isinstance(x, bool) or not isinstance(x, (int, float)) or x < 0):
            raise ValueError("min/max must be non-negative numbers")
    if lo_raw is not None and hi_raw is not None and lo_raw > hi_raw:
        raise ValueError("min is greater than max")
    if not isinstance(salary.get("currency"), str):
        raise ValueError("currency must be a code like RUB")
    if not isinstance(salary.get("gross", False), bool):
        raise ValueError("gross must be true or false")
    period = salary.get("period", "month")
    if period not in PERIODS:
        raise ValueError('period must be "month" or "year"')
    currency = salary["currency"].upper()
    target = display_currency(config)
    factors = config["net_salary_factor"]
    factor = factors.get(currency, factors["default"]) if salary.get("gross") else 1.0

    per_month = PERIODS[period]  # "годовой доход 120 000" -> 10 000 a month

    def conv(x):
        return None if x is None else round(convert(float(x) * factor / per_month, currency, target, rates))

    lo, hi = conv(salary.get("min")), conv(salary.get("max"))
    top_is_min = hi is None
    # Gross figures in currencies with factor 1.0 (e.g. USD, EUR) are taken as stated: they are not net.
    as_stated = bool(salary.get("gross")) and factor == 1.0
    return {"min": lo, "max": hi, "top": lo if top_is_min else hi, "top_is_min": top_is_min,
            "as_stated": as_stated, "currency": target}


def salary_text(salary: dict | None, net: dict | None) -> str:
    """Human text for the "Зарплата" column, in the user's currency, with the original if it differs."""
    if not net:
        return "не указана"
    sign = currency_sign(net["currency"])

    def fmt(x):
        return f"{x:,}".replace(",", " ")

    if net["min"] is not None and net["max"] is not None:
        shown = f"{fmt(net['min'])}–{fmt(net['max'])} {sign}"
    elif net["max"] is not None:
        shown = f"до {fmt(net['max'])} {sign}"
    else:
        shown = f"от {fmt(net['min'])} {sign}"
    src_currency = salary["currency"].upper()
    parts = [str(salary.get(k)) for k in ("min", "max") if salary.get(k) is not None]
    yearly = salary.get("period") == "year"
    per = " в год" if yearly else ""
    if yearly:  # the shown amount is per month: say so next to the yearly original
        shown += " в месяц"
    if net.get("as_stated"):
        # Taken as stated, no tax conversion: say so instead of claiming "net".
        if src_currency == net["currency"] and not yearly:
            return f"{shown} до вычета налогов (как указано)"
        return f"{shown} до вычета налогов ({'–'.join(parts)} {src_currency}{per}, как указано)"
    original = ""
    if src_currency != net["currency"] or salary.get("gross") or yearly:
        kind = "до налогов" if salary.get("gross") else "на руки"
        original = f" ({'–'.join(parts)} {src_currency}{per} {kind})"
    return f"{shown} на руки{original}"


# ---------------------------------------------------------------- score

# Flags the script sets itself from the salary and the profile's salary floor and target.
AUTO_FLAGS = {"salary_below_floor", "salary_below_target"}


def salary_flags(net: dict | None, config: dict) -> list[str]:
    """Penalty flags from the top of the net range vs the user's floor and target (same currency)."""
    if not net or net["top"] is None:
        return []
    floor = config["salary"].get("floor") or 0
    target = config["salary"].get("target") or 0
    if floor and net["top"] < floor:
        return ["salary_below_floor"]
    if target and net["top"] < target:
        return ["salary_below_target"]
    return []


def compute_score(components: dict, flags: list[str], config: dict) -> float:
    """итог = Σ вес·составляющая − штрафы, ограничено 1..10, до 0,1."""
    sc = config["score"]
    total = sum(sc["weights"][k] * float(components[k]) for k in sc["weights"])
    penalties = config["penalties"]
    unknown = [f for f in flags if f not in penalties]
    if unknown:
        raise KeyError(f"Unknown penalty flags: {unknown}")
    total -= sum(penalties[f] for f in set(flags))
    total = min(max(total, sc["min"]), sc["max"])
    # Decimal with half-up: 7.35 becomes 7.4, as a person would round it.
    return float(Decimal(str(round(total, 6))).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def verdict(score: float, config: dict) -> str:
    for v in config["score"]["verdicts"]:
        if score >= v["from"]:
            return v["text"]
    return config["score"]["verdicts"][-1]["text"]


# ---------------------------------------------------------------- letters

_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")


# Links and e-mails: digits inside them (ids, hashes, nicknames) are not claims about the person.
_URL_RE = re.compile(
    r"(?:https?://|www\.)\S+"            # full links
    # Links without a scheme: github.com/ivan2020, t.me/x. The domain must end in letters,
    # so "987.5/5" stays a number.
    r"|\b[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}/\S*"
    r"|\S+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}",   # e-mail addresses
    re.IGNORECASE)
# A phone: starts with "+" (any country) or with 8 followed by 10 digits (Russian style);
# compared by its last 10 digits. A plain list like "2018 2019 2020" is not a phone.
_PHONE_RE = re.compile(r"\+\d{1,3}(?:[\s\-()]*\d){7,12}|(?<![\d.,])\b8(?:[\s\-()]*\d){10}\b")
# A space (also non-breaking or thin) between groups of three digits: "1 500" == "1500".
_THOUSANDS_RE = re.compile(r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?!\d))")


def normalize_numbers(text: str) -> str:
    """Make the same number look the same everywhere before comparing."""
    text = _URL_RE.sub(" ", text or "")
    text = _PHONE_RE.sub(lambda m: " " + re.sub(r"\D", "", m.group(0))[-10:] + " ", text)
    return _THOUSANDS_RE.sub("", text)


def invented_numbers(text: str, facts_text: str, extra_text: str = "") -> list[str]:
    """Numbers in `text` that are neither in the facts nor in `extra_text` (links do not count)."""
    known = numbers_in(normalize_numbers(facts_text)) | numbers_in(normalize_numbers(extra_text))
    return sorted(numbers_in(normalize_numbers(text)) - known)


def numbers_in(text: str) -> set[str]:
    return {m.replace(",", ".") for m in _NUMBER_RE.findall(text or "")}


def paragraphs(text: str) -> list[str]:
    """Blocks of text separated by an empty line (the signature counts as one)."""
    return [p for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]


def letter_problems(letter: str, facts_text: str, letter_cfg: dict, vacancy_text: str = "",
                    channel: str = "hh") -> list[str]:
    """Problems that block writing a row: invented numbers, banned phrases, length,
    paragraphs, signature. Limits depend on the channel (hh, email, telegram).

    Numbers may come from the candidate's facts (facts.md and approved resumes)
    or from the vacancy itself ("опыт от 3 лет" -> "3").
    """
    if not letter:
        return ["нет сопроводительного письма"]
    if channel not in letter_cfg["channels"]:
        return [f"неизвестный канал письма {channel!r}"]
    rules_for = letter_cfg["channels"][channel]
    problems = []
    # Digits inside links (vacancy IDs, resume hashes) are not claims: skip them.
    invented = invented_numbers(letter, facts_text, vacancy_text)
    if invented:
        problems.append(f"числа не из фактов и не из вакансии: {', '.join(invented)}")
    low = letter.lower()
    for phrase in letter_cfg["stop_phrases"]:
        if phrase in low:
            problems.append(f"стоп-фраза: «{phrase}»")
    lo, hi = rules_for["min_chars"], rules_for["max_chars"]
    if not lo <= len(letter) <= hi:
        problems.append(f"длина письма {len(letter)}, для канала {channel} нужно {lo}–{hi}")
    if len(paragraphs(letter)) < rules_for["min_paragraphs"]:
        problems.append(f"нужно минимум {rules_for['min_paragraphs']} абзаца через пустую строку")
    for must in rules_for["must_contain"]:
        if must not in letter:
            problems.append(f"нет «{must}» в подписи")
    return problems


# ---------------------------------------------------------------- dates

def parse_date(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])
