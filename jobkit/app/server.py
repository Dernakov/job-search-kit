"""Job Desk: local web app over vacancies.xlsx.

    python run.py app [--port 8765] [--home <folder>] [--no-browser]

Listens on 127.0.0.1 only. Clicks go to a journal on disk at once and are written
to the workbook by a background thread every few seconds (see journal.py).
--home points at another home folder (default: me/ or $JSK_HOME); a folder with a
DEMO marker file is shown as a demo.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import secrets
import socket
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

APP_DIR = Path(__file__).resolve().parent
from .. import config as cfg  # noqa: E402
from .. import storage  # noqa: E402
from .. import tool as vt  # noqa: E402
from .service import Service  # noqa: E402

STATIC = APP_DIR / "static"
FLUSH_EVERY_S = 4
MAX_BODY = 64 * 1024
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def _row_id(value) -> int:
    """A JSON integer only: true, 1.5 or "1" are refused."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("id must be an integer")
    return value


def _text(value) -> str:
    if not isinstance(value, str):
        raise ValueError("text fields must be strings")
    return value


class App:
    """Everything a request handler needs; one per server."""

    def __init__(self, paths: storage.Paths, config: dict, demo: bool):
        self.service = Service(paths, config)
        self.token = secrets.token_urlsafe(32)
        self.demo = demo
        self.port = 0
        self.stop = threading.Event()

    def allowed_hosts(self) -> set[str]:
        return {f"localhost:{self.port}", f"127.0.0.1:{self.port}"}

    def allowed_origins(self) -> set[str]:
        return {f"http://{h}" for h in self.allowed_hosts()}

    def writer_loop(self) -> None:
        self.service.flush()  # leftovers from the last run first
        while not self.stop.wait(FLUSH_EVERY_S):
            self.service.flush()
        self.service.flush()  # last clicks before exit


class ExclusiveServer(ThreadingHTTPServer):
    """No port sharing: a second app on the same port fails and picks the next port."""
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    app: App  # set on the subclass made by make_server
    server_version = "JobDesk"
    sys_version = ""
    timeout = 15  # a stuck connection does not hold a thread forever

    def log_message(self, fmt, *args):  # keep the console quiet; errors are answered as JSON
        pass

    # ------------------------------------------------------------ plumbing

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False, default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        # Blocks DNS rebinding: a foreign site resolving to 127.0.0.1 still sends its own Host.
        return self.headers.get("Host", "") in self.app.allowed_hosts()

    def _write_ok(self) -> bool:
        token = self.headers.get("X-Token", "").encode("utf-8", "replace")
        return (self.headers.get("Origin", "") in self.app.allowed_origins()
                and secrets.compare_digest(token, self.app.token.encode()))

    def _read_raw(self) -> bytes:
        """Read the body first, even for requests we refuse: an unread body makes Windows reset the connection."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        if length > MAX_BODY:
            self.close_connection = True
            return b""
        return self.rfile.read(length)

    def _body(self, raw: bytes) -> dict:
        if not raw:
            raise ValueError("empty or too large body")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("body must be a JSON object")
        return data

    # ------------------------------------------------------------ GET

    def do_GET(self):
        if not self._host_ok():
            return self._json(HTTPStatus.FORBIDDEN, {"error": "bad host"})
        url = urlsplit(self.path)
        q = {k: v[-1] for k, v in parse_qs(url.query).items()}
        svc = self.app.service
        try:
            if url.path == "/api/session":
                return self._json(200, {"token": self.app.token, "demo": self.app.demo,
                                        "workbook": str(svc.paths.workbook)})
            if url.path == "/api/state":
                return self._json(200, svc.state())
            if url.path == "/api/vacancies":
                min_score = float(q["min_score"]) if q.get("min_score") else None
                return self._json(200, svc.vacancies(q.get("sheet", "new"), q.get("q", ""), q.get("sort", "score"),
                                                     q.get("role", ""), min_score, q.get("source", ""),
                                                     int(q.get("limit", 200)), int(q.get("offset", 0))))
            if url.path.startswith("/api/vacancy/"):
                return self._json(200, svc.vacancy(int(url.path.rsplit("/", 1)[1])))
            if url.path == "/api/analytics":
                return self._json(200, svc.analytics(q.get("period", "30")))
            if url.path == "/api/ping":
                return self._json(200, {"ok": True})
            return self._static(url.path)
        except KeyError as exc:
            return self._json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except ValueError as exc:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except (storage.WorkbookLocked, OSError) as exc:
            return self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc)})
        except Exception as exc:  # anything else: answer instead of dropping the connection
            print(f"GET {self.path}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})

    def _static(self, path: str):
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        target = (STATIC / rel).resolve()
        if not target.is_relative_to(STATIC.resolve()) or not target.is_file():
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "text/javascript"):
            ctype += "; charset=utf-8"
        return self._send(200, target.read_bytes(), ctype)

    # ------------------------------------------------------------ POST

    def do_POST(self):
        raw = self._read_raw()
        if not self._host_ok():
            return self._json(HTTPStatus.FORBIDDEN, {"error": "bad host"})
        if not self._write_ok():
            return self._json(HTTPStatus.FORBIDDEN, {"error": "bad origin or token"})
        svc = self.app.service
        try:
            body = self._body(raw)
            path = urlsplit(self.path).path
            if path == "/api/status":
                return self._json(200, svc.set_status(_row_id(body["id"]), _text(body.get("from") or ""),
                                                      _text(body["to"])))
            if path == "/api/undo":
                return self._json(200, svc.undo(_text(body["event_id"])))
            if path == "/api/reason":
                return self._json(200, svc.reason(_text(body["event_id"]), _text(body["reason"])))
            if path == "/api/note":
                return self._json(200, svc.note(_row_id(body["id"]), _text(body.get("text") or "")))
            if path == "/api/dismiss-conflicts":
                return self._json(200, svc.dismiss_conflicts())
            if path == "/api/flush":
                return self._json(200, svc.flush())
            if path == "/api/shutdown":
                self._json(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return None
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        except KeyError as exc:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": f"missing or unknown: {exc}"})
        except (ValueError, TypeError) as exc:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except (storage.WorkbookBusy, OSError) as exc:
            return self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc)})
        except Exception as exc:
            print(f"POST {self.path}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})


def make_server(paths: storage.Paths, config: dict, port: int = 8765, demo: bool = False,
                tries: int = 10) -> tuple[ThreadingHTTPServer, App]:
    app = App(paths, config, demo)
    handler = type("BoundHandler", (Handler,), {"app": app})
    last_error = None
    for p in ([0] if port == 0 else range(port, port + tries)):
        try:
            server = ExclusiveServer(("127.0.0.1", p), handler)
            break
        except OSError as exc:  # port taken: try the next one
            last_error = exc
    else:
        raise OSError(f"No free port from {port}: {last_error}")
    server.daemon_threads = True
    app.port = server.server_address[1]
    return server, app


def run(server: ThreadingHTTPServer, app: App) -> None:
    writer = threading.Thread(target=app.writer_loop, name="writer", daemon=True)
    writer.start()
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        app.stop.set()
        writer.join(timeout=60)
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python run.py app", description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--home", help="folder with vacancies.xlsx (default: me/ or $JSK_HOME)")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)
    root = Path(a.home).resolve() if a.home else cfg.home_dir()
    try:
        config = vt.load_config(root)
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1
    demo = (root / "DEMO").is_file()
    paths = storage.Paths(root, config)
    if not paths.workbook.exists():
        print(json.dumps({"error": f"{paths.workbook} not found"}, ensure_ascii=False))
        return 1
    server, app = make_server(paths, config, a.port, demo)
    url = f"http://127.0.0.1:{app.port}/"  # not "localhost": it may try IPv6 first and hang
    print(json.dumps({"url": url, "workbook": str(paths.workbook), "demo": demo}, ensure_ascii=False), flush=True)
    if not a.no_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        run(server, app)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
