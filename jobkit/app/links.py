"""Links of a vacancy row for the app: site columns plus links found in "how to apply" text."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from .. import tool as vt

LINK_KEYS = ("link_hh", "link_habr", "link_linkedin", "link_hirify", "link_other")
LINK_NAMES = {"link_hh": "hh", "link_habr": "Хабр", "link_linkedin": "LinkedIn", "link_hirify": "Hirify",
              "link_other": "Ссылка"}
URL_RE = re.compile(r"https?://[^\s,;()«»\"'<>]+")
TG_HANDLE_RE = re.compile(r"(?<![\w.@])@([A-Za-z][A-Za-z0-9_]{3,31})\b")
# Russian vacancies write "телеграм", "тг", "ТГ" as often as "Telegram".
TG_WORD_RE = re.compile(r"telegram|телеграм|\bt\.me\b|\bтг\b|\btg\b", re.I)


def extra_links(row: dict) -> list[dict]:
    """Links mentioned in "how to apply" / recruiter text: URLs and Telegram handles."""
    out, seen = [], set()
    text = " ".join(str(row.get(k) or "") for k in ("how_to_apply", "recruiter"))
    for url in URL_RE.findall(text):
        url = url.rstrip(".:!?")
        if vt.is_safe_url(url) and url not in seen:
            seen.add(url)
            # hostname only: "user@host" in a URL must not pass for the domain
            out.append({"name": urlsplit(url).hostname or url, "url": url})
    if TG_WORD_RE.search(text):
        for handle in TG_HANDLE_RE.findall(text):
            url = f"https://t.me/{handle}"
            if url not in seen:
                seen.add(url)
                out.append({"name": f"Telegram @{handle}", "url": url})
    return out
