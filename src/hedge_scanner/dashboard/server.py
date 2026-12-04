"""Local read-only web dashboard (stdlib only, no CDN, works offline).

    python -m hedge_scanner dashboard [--host 127.0.0.1] [--port 8765] [--open]
    python -m hedge_scanner dashboard --export report.html     # one self-contained static file

Only GET is served. Every request opens SQLite with `mode=ro`; nothing writes to the DB and nothing
places orders. Скринінг, не торговий сигнал. Рішення і виконання — вручну.
"""

from __future__ import annotations

import json
import sqlite3
import webbrowser
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import data as D

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
STATIC = {"/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
          "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
SEP = "\u0001"  # joins query values into the key of embedded data (export); same in app.js


def _q(qs: dict, name: str) -> str:
    return (qs.get(name) or [""])[0]


# name -> (query params, handler). The same table drives the HTTP API and the static export.
ROUTES: dict[str, tuple[tuple[str, ...], Callable]] = {
    "overview": ((), D.overview),
    "scanner": ((), D.scanner),
    "participants": (("tournament",), D.participants),
    "history": (("tournament", "participant"), D.history),
    "matches": (("tournament",), D.matches),
    "positions": ((), D.positions),
    "analysis": (("tournament",), lambda con, t: D.analysis(con, t or None)),
}


def static_text(name: str) -> str:
    return resources.files(__package__).joinpath("static", name).read_text(encoding="utf-8")


def api(con: sqlite3.Connection, name: str, qs: dict) -> object:
    params, fn = ROUTES[name]
    return fn(con, *(_q(qs, p) for p in params))


def _json(obj: object) -> bytes:
    return json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")


def make_handler(db_path: str | Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "hedge-scanner-dashboard"

        def log_message(self, fmt, *args):  # quiet: no per-request noise in the console
            pass

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", f"{ctype}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            if url.path in STATIC:
                fname, ctype = STATIC[url.path]
                self._send(200, static_text(fname).encode("utf-8"), ctype)
                return
            name = url.path.removeprefix("/api/")
            if not url.path.startswith("/api/") or name not in ROUTES:
                self._send(404, _json({"error": "not found"}), "application/json")
                return
            try:
                con = D.open_ro(db_path)
            except (FileNotFoundError, sqlite3.Error) as e:
                self._send(503, _json({"error": str(e)}), "application/json")
                return
            try:
                self._send(200, _json(api(con, name, parse_qs(url.query))), "application/json")
            except Exception as e:  # noqa: BLE001 - show the error in the UI instead of a dropped connection
                self._send(500, _json({"error": f"{type(e).__name__}: {e}"}), "application/json")
            finally:
                con.close()

        def _read_only(self):
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, _json({"error": "read-only dashboard"}),
                       "application/json")

        do_POST = do_PUT = do_DELETE = do_PATCH = _read_only  # noqa: N815

    return Handler


def make_server(db_path: str | Path, host: str = DEFAULT_HOST,
                port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    D.open_ro(db_path).close()  # fail fast on a missing DB
    return ThreadingHTTPServer((host, port), make_handler(db_path))


def serve(db_path: str | Path, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
          open_browser: bool = False) -> None:
    httpd = make_server(db_path, host, port)
    url = f"http://{host}:{httpd.server_address[1]}/"
    print(f"Дашборд: {url}  (лише читання, Ctrl+C — зупинити)")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


# ---------------------------------------------------------------- static export

def snapshot(con: sqlite3.Connection) -> dict:
    """Every API answer the UI can ask for, keyed like app.js: data[name][values joined by SEP]."""
    out: dict[str, dict] = {name: {} for name in ROUTES}
    for name in ("overview", "scanner", "positions"):
        out[name][""] = api(con, name, {})
    for t in D.tournaments(con):
        qs = {"tournament": [t]}
        out["participants"][t] = ps = api(con, "participants", qs)
        out["matches"][t] = api(con, "matches", qs)
        out["analysis"][t] = api(con, "analysis", qs)
        for p in ps:
            out["history"][t + SEP + p] = api(con, "history", {"tournament": [t], "participant": [p]})
    out["analysis"][""] = api(con, "analysis", {})
    return out


def _script_safe(text: str) -> str:
    return text.replace("</", "<\\/").replace("<!--", "<\\!--")


def export_html(db_path: str | Path, out_path: str | Path) -> Path:
    con = D.open_ro(db_path)
    try:
        payload = json.dumps(snapshot(con), ensure_ascii=False, default=str)
    finally:
        con.close()
    html = static_text("index.html")
    html = html.replace('<link rel="stylesheet" href="style.css">',
                        f"<style>\n{static_text('style.css')}\n</style>")
    html = html.replace('<script src="app.js"></script>',
                        f"<script>window.__DATA__ = {_script_safe(payload)};</script>\n"
                        f"<script>\n{_script_safe(static_text('app.js'))}\n</script>")
    out = Path(out_path)
    out.write_text(html, encoding="utf-8")
    return out
