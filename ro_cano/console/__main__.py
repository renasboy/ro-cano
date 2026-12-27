"""One foreground session for paper control. No algorithm imports or exchange clients."""

import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

PORT = 3400
HOST = f"127.0.0.1:{PORT}"
ORIGIN = f"http://{HOST}"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/console.css": ("console.css", "text/css"),
    "/console.js": ("console.js", "text/javascript"),
}


def snapshot(db):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        rows = db.execute(
            "SELECT * FROM public.paper_console_status ORDER BY market, strategy"
        ).fetchall()
        orders = db.execute(
            "SELECT * FROM public.paper_console_orders ORDER BY id, decision_t DESC"
        ).fetchall()
    sessions = {row["id"]: row for row in rows}
    for row in rows:
        row["orders"] = []
    for order in orders:
        sessions[order["id"]]["orders"].append(order)
    return rows


def control(db, request, pause):
    if not isinstance(request, dict) or request.keys() != {"id", "t"}:
        raise ValueError
    sid, t = request["id"], request["t"]
    if type(sid) is not int or not 0 < sid < 2**63:
        raise ValueError
    if t is not None and (type(t) is not int or not 0 < t < 2**63):
        raise ValueError
    return db.execute(
        "SELECT public.paper_console_control(%s, %s, %s) AS changed",
        (sid, t, pause),
    ).fetchone()["changed"]


class Console(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        # Never log request targets, authorization or submitted data.
        pass

    def reply(self, status, payload=None, mime="application/json"):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, default=str, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    def serve(self, write):
        if self.headers.get_all("Host") != [HOST] or self.headers.get_all(
            "Origin", [ORIGIN]
        ) != [ORIGIN]:
            return self.reply(403)
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return self.reply(403)
        if not write and self.path in ASSETS:
            name, mime = ASSETS[self.path]
            return self.reply(200, Path(__file__).with_name(name).read_bytes(), mime)
        if self.path not in (
            ("/api/pause", "/api/resume") if write else ("/api/status",)
        ):
            return self.reply(404)
        supplied = self.headers.get_all("Authorization", [])
        if len(supplied) != 1 or not secrets.compare_digest(
            supplied[0].encode(), b"Bearer " + self.server.token
        ):
            return self.reply(401)
        if write:
            lengths = self.headers.get_all("Content-Length", [])
            if (
                self.headers.get_all("Origin") != [ORIGIN]
                or self.headers.get_all("Content-Type") != ["application/json"]
                or self.headers.get("Transfer-Encoding") is not None
                or len(lengths) != 1
                or not lengths[0].isascii()
                or not lengths[0].isdigit()
                or len(lengths[0]) > 3
                or not 0 < int(lengths[0]) <= 256
            ):
                return self.reply(400)
            try:
                request = json.loads(self.rfile.read(int(lengths[0])))
            except (ValueError, RecursionError):
                return self.reply(400)
        try:
            with psycopg.connect(
                "",
                row_factory=dict_row,
                autocommit=True,
                connect_timeout=3,
                options="-c statement_timeout=4000 -c lock_timeout=2000",
            ) as db:
                if not write:
                    return self.reply(200, snapshot(db))
                changed = control(db, request, self.path == "/api/pause")
        except ValueError:
            return self.reply(400)
        except psycopg.Error:
            return self.reply(503)
        self.reply(200 if changed else 409, {"changed": changed})

    def do_GET(self):
        self.serve(False)

    def do_POST(self):
        self.serve(True)


def main():
    # The container listens on its bridge; bin/ro-cano publishes only to host
    # loopback. Bare Python execution defaults to loopback as well.
    import sys

    bind = "0.0.0.0" if sys.argv[1:] == ["--container"] else "127.0.0.1"
    with ThreadingHTTPServer((bind, PORT), Console) as server:
        server.token = secrets.token_urlsafe(32).encode()
        print(
            f"Paper console: {ORIGIN}/\nAccess code: {server.token.decode()}\nCtrl+C to stop.",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
