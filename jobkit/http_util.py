"""Small HTTP helper for public job pages (no login, no cookies)."""
from __future__ import annotations

import socket
import time
import urllib.error
import urllib.request

RETRY_CODES = (429, 500, 502, 503, 504)
MAX_BYTES = 5_000_000  # a job page or a JSON page is far smaller; more is a broken or hostile answer

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"


def get(url: str, retries: int = 3, backoff: float = 8.0, timeout: int = 30) -> str:
    """GET as text. Retries on HTTP 429/5xx and network errors with a growing pause."""
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ru,en;q=0.8"})
        wait = backoff * (attempt + 1)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if url.startswith("https://") and not resp.geturl().startswith("https://"):
                    raise ValueError(f"redirect from https to plain http refused: {resp.geturl()}")
                data = resp.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise ValueError(f"answer larger than {MAX_BYTES} bytes refused")
                return data.decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRY_CODES or attempt == retries:
                raise
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            if retry_after and retry_after.isdigit():
                wait = max(wait, min(int(retry_after), 120))
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError):
            if attempt == retries:
                raise
        time.sleep(wait)
    raise RuntimeError("unreachable")
