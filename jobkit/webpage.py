"""Shared helpers for reading job pages: schema.org JobPosting (JSON-LD), embedded JSON state,
HTML fragments to plain text. Standard library only."""
from __future__ import annotations

import html
import json
import re
from html.parser import HTMLParser


class _Text(HTMLParser):
    """HTML fragment -> plain text with line breaks at block elements."""

    BLOCK = {"p", "br", "li", "div", "ul", "ol", "h1", "h2", "h3", "h4", "tr"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def _last_text(self) -> str:
        return next((p for p in reversed(self.parts) if p.strip()), "")

    def handle_starttag(self, tag, attrs):
        # A <p> right inside <li> must not split the bullet from its text.
        if tag in self.BLOCK and self._last_text() != "- ":
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_data(self, data):
        self.parts.append(data)

    def text(self) -> str:
        lines = [" ".join(line.split()) for line in "".join(self.parts).splitlines()]
        return "\n".join(line for line in lines if line).strip()


def html_to_text(fragment: str) -> str:
    p = _Text()
    # Some sites put escaped HTML (&lt;p&gt;) into JSON-LD; unescape only when there are no real tags,
    # so a literal "&lt;" in normal HTML text stays a character.
    p.feed(html.unescape(fragment) if "<" not in fragment else fragment)
    return p.text()


_LD_RE = re.compile(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)


def ld_objects(data):
    """JSON-LD may be one object, a list, or an object with "@graph"."""
    if isinstance(data, list):
        for item in data:
            yield from ld_objects(item)
    elif isinstance(data, dict):
        yield data
        yield from ld_objects(data.get("@graph") or [])


def job_posting(page: str) -> dict | None:
    """The JobPosting block of a vacancy page (standard schema.org markup), or None."""
    for m in _LD_RE.finditer(page):
        try:
            # strict=False: real pages often have raw line breaks inside "description".
            blocks = list(ld_objects(json.loads(m.group(1), strict=False)))
        except ValueError:
            continue
        for data in blocks:
            kind = data.get("@type")
            if "JobPosting" not in (kind if isinstance(kind, list) else [kind]):
                continue
            org = data.get("hiringOrganization") or {}
            place = data.get("jobLocation") or {}
            if isinstance(place, list):
                place = place[0] if place else {}
            address = place.get("address") if isinstance(place, dict) else None
            return {
                "title": data.get("title"),
                "company": org.get("name") if isinstance(org, dict) else None,
                "published": str(data.get("datePosted") or "")[:10],
                "valid_through": str(data.get("validThrough") or "")[:10],
                "employment": data.get("employmentType"),
                "location": address.get("addressLocality") if isinstance(address, dict) else None,
                "remote": data.get("jobLocationType") == "TELECOMMUTE" or None,
                "text": html_to_text(str(data.get("description") or "")),
            }
    return None


def title_matches(title: str | None, query: str) -> bool:
    """All words of `query` occur in `title`; long words by their first 5 letters, so
    «бухгалтер» matches «бухгалтера», «аналитик данных» matches «Аналитик по данным»."""
    all_words = re.findall(r"\w+", query.lower())
    words = [w for w in all_words if len(w) > 2] or all_words  # "1С" alone still filters
    if not words:
        return False
    low = (title or "").lower()
    return all((w[:5] if len(w) > 5 else w) in low for w in words)


def embedded_json(page: str, element_id: str) -> dict | None:
    """JSON stored in <template id="..."> or <script id="..."> (HTML-escaped or not), or None."""
    m = re.search(r'<(template|script)[^>]*\bid="' + re.escape(element_id) + r'"[^>]*>(.*?)</\1>', page, re.S)
    if not m:
        return None
    raw = m.group(2).strip()
    for candidate in (raw, html.unescape(raw)):
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        return data if isinstance(data, dict) else None
    return None
