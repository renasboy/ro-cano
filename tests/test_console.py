"""Private console boundaries, paper-only actions and shared session locks."""

import http.client
import json
import os
import threading
import unittest
from http.server import HTTPServer
from pathlib import Path
from unittest.mock import patch

import psycopg
from psycopg.rows import dict_row

from ro_cano.console import __main__ as console


class HTTP(unittest.TestCase):
    def setUp(self):
        server = HTTPServer(("127.0.0.1", 0), console.Console)
        server.token = b"example"
        self.addCleanup(server.server_close)
        self.port = server.server_port
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}
        )
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        db = patch.object(console.psycopg, "connect")
        self.connect = db.start()
        self.addCleanup(db.stop)
        self.auth = {"Authorization": "Bearer example", "Host": console.HOST}
        self.post = self.auth | {
            "Content-Type": "application/json",
            "Origin": console.ORIGIN,
        }

    def request(self, path, headers, body=None):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        self.addCleanup(client.close)
        client.request("GET" if body is None else "POST", path, body, headers)
        response = client.getresponse()
        return response.status, response.read(), response.headers

    def test_static_only_and_no_caching(self):
        for path in ("/", "/console.js", "/console.css"):
            status, body, headers = self.request(path, {"Host": console.HOST})
            self.assertEqual(status, 200)
            self.assertNotIn(b"Bearer example", body)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        for path in (
            "/.env",
            "/api/execution",
            "/api/status?token=example",
            "/../index.html",
        ):
            self.assertEqual(self.request(path, self.auth)[0], 404)
        self.connect.assert_not_called()

    def test_authentication_and_origin_before_db(self):
        for headers, status in (
            ({"Host": console.HOST}, 401),
            (self.auth | {"Authorization": "Bearer wrong"}, 401),
            (self.auth | {"Host": "example.org"}, 403),
            (self.auth | {"Origin": "http://example.org"}, 403),
            (self.auth | {"Sec-Fetch-Site": "cross-site"}, 403),
        ):
            self.assertEqual(self.request("/api/status", headers)[0], status)
        for override in (
            {"Origin": "null"},
            {"Host": "example.org"},
            {"Origin": "http://example.org"},
            {"Content-Type": "text/plain"},
            {"Transfer-Encoding": "chunked"},
        ):
            self.assertIn(
                self.request("/api/pause", self.post | override, "{}")[0], (400, 403)
            )
        self.assertEqual(self.request("/api/pause", self.auth, "{}")[0], 400)
        self.assertEqual(self.request("/api/pause", self.post)[0], 404)
        self.connect.assert_not_called()

    def test_invalid_and_oversized_requests(self):
        for body in (
            "{",
            "[]",
            '{"id":true,"t":null}',
            '{"id":1,"t":0}',
            '{"id":1,"t":null,"ack-risk":true}',
            '{"id":-1}',
            " " * 257,
        ):
            self.assertEqual(self.request("/api/resume", self.post, body)[0], 400)

    def test_status_conflict_and_unavailable_database(self):
        with patch.object(console, "snapshot", return_value=[{"id": 3}]):
            status, data, _ = self.request("/api/status", self.auth)
            self.assertEqual((status, json.loads(data)), (200, [{"id": 3}]))
        with patch.object(console, "control", return_value=False) as control:
            self.assertEqual(
                self.request("/api/resume", self.post, '{"id":3,"t":null}')[0], 409
            )
            self.assertFalse(control.call_args.args[-1])
        self.connect.side_effect = psycopg.OperationalError("private error")
        status, data, _ = self.request("/api/status", self.auth)
        self.assertEqual(status, 503)
        self.assertNotIn(b"private", data)


@unittest.skipUnless(os.getenv("TEST_DSN"), "requires disposable PostgreSQL")
class PaperTransactions(unittest.TestCase):
    def setUp(self):
        self.db = psycopg.connect(
            os.environ["TEST_DSN"], autocommit=True, row_factory=dict_row
        )
        self.addCleanup(self.db.close)
        self.db.execute("create temp table probe(x int)")
        self.db.execute("set search_path to pg_temp")
        for path in ("schema.sql", "migrations/004.sql", "migrations/009.sql"):
            self.db.execute(Path("deploy", path).read_text())
        sql = Path("deploy/console-role.sql").read_text()
        sql = sql[sql.index("CREATE OR REPLACE VIEW") : sql.index("REVOKE ALL")]
        for _ in range(2):
            self.db.execute(sql.replace("public.", "pg_temp."))
        for strategy in ("one", "two"):
            self.db.execute(
                """insert into sessions(market,strategy,revision,wallet,paper_settings)
                values('demo BTC/EUR',%s,'r','{"cash":1000}','{}')""",
                (strategy,),
            )
        self.db.execute(
            "insert into decisions(session_id,t,side,pct) values(1,60,'buy',20),(2,60,'buy',20)"
        )
        self.db.execute("""insert into paper_orders(session_id,decision_t,side,percentage,state)
                        values(1,60,'buy',20,'pending'),(2,60,'buy',20,'pending')""")

    def change(self, sid, pause, t=60):
        return self.db.execute(
            "select pg_temp.paper_console_control(%s,%s,%s) as changed", (sid, t, pause)
        ).fetchone()["changed"]

    def test_pending_order_cancelled_only_for_target(self):
        self.assertTrue(self.change(1, True))
        self.assertFalse(self.change(1, True))
        self.assertTrue(self.change(1, False))
        self.assertFalse(self.change(1, False))
        rows = self.db.execute("""select id,paused,wallet,state,processed,filled
            from sessions join paper_orders on id=session_id join decisions using(session_id) order by id""").fetchall()
        self.assertEqual([r["state"] for r in rows], ["cancelled", "pending"])
        self.assertTrue(rows[0]["processed"])
        self.assertFalse(rows[0]["filled"])
        self.assertFalse(rows[1]["processed"])
        self.assertTrue(
            all(not r["paused"] and r["wallet"] == {"cash": 1000} for r in rows)
        )

    def test_stale_session_or_new_decision_is_rejected(self):
        self.assertFalse(self.change(1, True, 0))
        self.db.execute("update sessions set active=false where id=1")
        self.db.execute("""insert into sessions(market,strategy,revision,wallet,paper_settings)
                        values('demo BTC/EUR','one','new','{}','{}')""")
        self.assertFalse(self.change(1, True))
        self.assertTrue(self.change(3, True, None))
        self.assertFalse(self.change(3, False, 60))
        self.assertTrue(self.change(3, False, None))

    def test_risk_pause_and_legacy_session_never_change(self):
        self.db.execute("""update sessions set paused=true,pause_reason='drawdown_limit',risk='{"peak":800}'
                         where id=1""")
        self.assertFalse(self.change(1, False))
        self.assertFalse(self.change(1, True))
        self.assertEqual(
            self.db.execute("select risk from sessions where id=1").fetchone()["risk"],
            {"peak": 800},
        )
        self.db.execute("update sessions set paper_settings=null where id=2")
        self.assertFalse(self.change(2, True))
        self.assertEqual(
            self.db.execute("select id from paper_console_status").fetchall(),
            [{"id": 1}],
        )

    def test_order_history_limited_per_session(self):
        self.db.execute("""insert into decisions(session_id,t,side,pct)
                        select 1,t,'buy',20 from generate_series(120,600,60) t""")
        self.db.execute("""insert into paper_orders(session_id,decision_t,side,percentage,state)
                        select 1,t,'buy',20,'expired' from generate_series(120,600,60) t""")
        orders = self.db.execute(
            "select id,decision_t from paper_console_orders order by id,decision_t"
        ).fetchall()
        self.assertEqual(
            [r["decision_t"] for r in orders], [360, 420, 480, 540, 600, 60]
        )
