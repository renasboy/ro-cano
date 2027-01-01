"""Offline checks for public endpoints, feed selection and the Grafana overlay."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urljoin, urlsplit

import psycopg

from ro_cano import app, market

T = 1800000000
SYMBOL = "BTC/EUR"
DASHBOARD = Path("grafana/json/overview.json")


class Feed(unittest.TestCase):
    def test_local_source_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "ro-cano.toml").write_text('source="demo"\ncapital=1500')
            self.assertEqual(app.load_config(directory)["source"], "demo")
            local = directory / "feed.toml"
            local.write_text('source="bitvavo"')
            self.assertEqual(
                app.load_config(directory), dict(source="bitvavo", capital=1500)
            )
            for invalid in ('source="live"', 'source="demo"\ncapital=10', 'apiKey="x"'):
                local.write_text(invalid)
                with self.assertRaises(ValueError):
                    app.load_config(directory)

    def test_public_transport_without_credentials(self):
        # Exercise the actual pinned CCXT adapters but intercept the HTTP request.
        paths = {
            "kraken": "/0/public/OHLC",
            "bitvavo": "/v2/BTC-EUR/candles",
            "coinbase": "/api/v3/brokerage/market/products/BTC-EUR/candles",
        }
        for source, path in paths.items():
            with self.subTest(source=source):
                market.client.cache_clear()
                self.addCleanup(market.client.cache_clear)
                client = market.client(source)
                client.set_markets(
                    [
                        dict(
                            id="XXBTZEUR" if source == "kraken" else "BTC-EUR",
                            symbol=SYMBOL,
                            spot=True,
                            base="BTC",
                            quote="EUR",
                            type="spot",
                        )
                    ]
                )
                self.assertFalse(client.apiKey or client.secret)
                response = {
                    "kraken": {
                        "result": {
                            "XXBTZEUR": [[T, "100", "101", "99", "100", "100", "1", 1]]
                        }
                    },
                    "bitvavo": [[T * 1000, "100", "101", "99", "100", "1"]],
                    "coinbase": {
                        "candles": [
                            dict(
                                start=str(T),
                                open="100",
                                high="101",
                                low="99",
                                close="100",
                                volume="1",
                            )
                        ]
                    },
                }[source]
                with patch.object(client, "fetch", return_value=response) as http:
                    bars = market.fetch_closed(source, SYMBOL, T + 60, last=T)
                    self.assertEqual([b.t for b in bars], [T + 60])
                    url, method, headers, body = http.call_args.args
                    self.assertEqual((method, urlsplit(url).path), ("GET", path))
                    self.assertFalse(headers or body)

    def test_listener_bootstrap_retries_and_no_demo_fallback(self):
        db = Mock()
        db.execute.return_value.fetchone.return_value = (None,)
        with (
            patch.object(app, "source", "kraken"),
            patch.object(app, "market", "kraken BTC/EUR"),
            patch.object(app, "demo") as demo,
            patch.object(app, "insert_candles") as insert,
            patch.object(market, "client") as client,
        ):
            fetch = client.return_value.fetch_ohlcv
            fetch.return_value = [
                [(T - 60) * 1000, 100, 101, 99, 100, 1],
                [T * 1000, 100, 101, 99, 101, 1],
            ]
            app.ingest(db, T)
            fetch.assert_called_once_with(SYMBOL, "1m", limit=720)
            self.assertEqual([b.t for b in insert.call_args.args[1]], [T])
            db.execute.return_value.fetchone.return_value = (T,)
            self.assertEqual(app.ingest(db, T), 0)
            self.assertEqual(fetch.call_count, 1)
            app.ingest(db, T + 60)
            fetch.assert_called_with(SYMBOL, "1m", limit=4, since=(T - 120) * 1000)
            self.assertEqual([b.t for b in insert.call_args.args[1]], [T, T + 60])
            fetch.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                app.ingest(db, T + 120)
            self.assertEqual(insert.call_count, 2)
            demo.assert_not_called()

    def test_freshness(self):
        db = Mock()
        with patch.object(app, "source", "demo"):
            for last, fresh in [
                (None, False),
                (T, True),
                (T - 181, False),
                (T + 60, False),
            ]:
                db.execute.return_value.fetchone.return_value = (
                    1 if last else 0,
                    last,
                    last,
                    100 if last else None,
                )
                info = app.feed_status(db, T)
                self.assertEqual(info["kind"], "synthetic")
                self.assertEqual(info["fresh"], fresh)

    @unittest.skipUnless(
        shutil.which("flock") and Path("bin/ro-cano").exists(), "host shell"
    )
    def test_paper_commands_reuse_runner_and_only_import_reads_stdin(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bin").mkdir()
            shutil.copy("bin/ro-cano", root / "bin/ro-cano")
            docker = root / "docker"
            docker.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\ncat\n')
            docker.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"])
            for cmd in (
                "feed",
                "status",
                "orders my_first_algo",
                "pause one",
                "resume one",
                "cleanup",
                "backtest one",
                "backtest-compare one,two",
                "history-status",
                "performance --minutes 120",
                "cycles --minutes 120 --session 10",
                "history-gaps --minutes 1170",
                "history-repair kraken:BTC/EUR --minutes 1170",
                "history-download kraken:BTC/EUR",
                "history-import kraken:BTC/EUR",
            ):
                with self.subTest(cmd=cmd):
                    result = subprocess.run(
                        ["bin/ro-cano", *cmd.split()],
                        cwd=root,
                        env=env,
                        input="csv data",
                        text=True,
                        capture_output=True,
                        check=True,
                        timeout=5,
                    )
                    expected = f"compose exec -T runner python -m ro_cano.app {cmd}\n"
                    if cmd.startswith(("history-gaps", "history-repair")):
                        expected = f"compose exec -T runner python -m ro_cano.ops.history {cmd}\n"
                    if cmd.startswith(("performance", "cycles")):
                        expected = f"compose exec -T runner python -m ro_cano.ops.performance {cmd}\n"
                    if cmd.startswith("history-import"):
                        expected += "csv data"
                    self.assertEqual(result.stdout, expected)

    @unittest.skipUnless(
        shutil.which("flock") and Path("bin/ro-cano").exists(), "host shell"
    )
    def test_switch_only_recreates_paper_services(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc").mkdir()
            (root / "bin").mkdir()
            shutil.copy("bin/ro-cano", root / "bin/ro-cano")
            docker = root / "docker"
            docker.write_text(
                '#!/bin/sh\necho "$*" >> calls\n'
                'if [ "$*" = "compose config --images" ]; then echo ro-cano:1.3.0; fi\n'
                'if [ "$1" = "run" ] && [ -f fail ]; then exit 1; fi\n'
            )
            docker.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"])

            def switch(name):
                return subprocess.run(
                    ["bin/ro-cano", "feed", name],
                    cwd=root,
                    env=env,
                    capture_output=True,
                )

            self.assertNotEqual(switch("live").returncode, 0)
            self.assertFalse((root / "calls").exists())
            (root / "fail").touch()
            self.assertNotEqual(switch("demo").returncode, 0)
            self.assertFalse((root / "etc/feed.toml").exists())
            (root / "fail").unlink()
            self.assertEqual(switch("coinbase").returncode, 0)
            self.assertEqual(
                (root / "etc/feed.toml").read_text(), 'source = "coinbase"\n'
            )
            self.assertEqual(
                (root / "calls").read_text().splitlines()[-1],
                "compose up -d --force-recreate --no-deps --no-build listener runner executor",
            )


def dashboard():
    return json.loads(DASHBOARD.read_text())


class Dashboard(unittest.TestCase):
    @unittest.skipUnless(DASHBOARD.exists(), "requires provisioned dashboard")
    def test_marker_styles(self):
        panel = dashboard()["panels"][0]
        self.assertEqual(panel["id"], 2)
        self.assertEqual(
            panel["fieldConfig"]["defaults"]["custom"]["showPoints"], "never"
        )
        close, buy, sell = panel["targets"]
        self.assertEqual(close["refId"], "A")
        for target, override, side, color in zip(
            (buy, sell),
            panel["fieldConfig"]["overrides"],
            ("buy", "sell"),
            ("#29A634", "#E02F44"),
            strict=True,
        ):
            self.assertEqual(target["refId"], "B" if side == "buy" else "C")
            self.assertEqual(
                override["matcher"], {"id": "byFrameRefID", "options": target["refId"]}
            )
            self.assertIn(f"p.side='{side}'", target["rawSql"])
            self.assertIn("p.state='filled'", target["rawSql"])
            self.assertIn(f"Paper {side}", target["rawSql"])
            self.assertIn("$__unixEpochFilter(p.execution_t)", target["rawSql"])
            props = {p["id"]: p["value"] for p in override["properties"]}
            self.assertEqual(props["color"]["fixedColor"], color)
            self.assertEqual(props["custom.lineWidth"], 0)
            self.assertEqual(props["custom.showPoints"], "always")
            self.assertGreaterEqual(props["custom.pointSize"], 10)

    @unittest.skipUnless(DASHBOARD.exists(), "requires provisioned dashboard")
    def test_decisions_include_strategy_and_requested_size(self):
        panel = next(p for p in dashboard()["panels"] if p["id"] == 6)
        sql = panel["targets"][0]["rawSql"]
        self.assertIn("s.strategy, d.session_id, d.side", sql)
        self.assertIn("nullif(d.pct, 0) as requested_pct", sql)
        self.assertIn("join sessions s on s.id=d.session_id", sql)

    @unittest.skipUnless(DASHBOARD.exists(), "requires provisioned dashboard")
    def test_dashboard_links_keep_grafana_prefix(self):
        # The default home page can be /grafana/, not /grafana/d/UID/slug.
        # Both routes, with or without a trailing slash, must resolve identically.
        dashboards = {
            doc["uid"]: doc
            for doc in (
                json.loads(p.read_text()) for p in DASHBOARD.parent.glob("*.json")
            )
        }
        overview = dashboards["ro-cano"]
        links = [(overview["links"][0], "ro-cano-performance")]
        for uid in ("ro-cano-decision", "ro-cano-performance"):
            links.append((dashboards[uid]["links"][0], "ro-cano"))
        for panel in overview["panels"]:
            if panel["id"] in (1, 6):
                time = next(
                    f
                    for f in panel["fieldConfig"]["overrides"]
                    if f["matcher"]["options"] == "time"
                )
                links.append((time["properties"][0]["value"][0], "ro-cano-decision"))
        self.assertEqual(len(links), 5)
        for link, uid in links:
            url = link["url"]
            self.assertTrue(url.startswith(f"/grafana/d/{uid}/"))
            self.assertIn(uid, dashboards)
            for origin in ("http://localhost:3300", "https://example.test"):
                for page in (
                    "/grafana/",
                    "/grafana/d/ro-cano/ro-cano-paper-trading",
                    "/grafana/d/ro-cano/ro-cano-paper-trading/",
                ):
                    with self.subTest(page=page, target=uid):
                        resolved = urlsplit(urljoin(origin + page, url))
                        self.assertEqual(resolved.netloc, urlsplit(origin).netloc)
                        self.assertEqual(
                            resolved.path.split("/")[:4], ["", "grafana", "d", uid]
                        )
                        query = parse_qs(resolved.query)
                        self.assertIn("var-session", query)
                        self.assertIn("var-market", query)
                        self.assertIn("${__url_time_range}", resolved.query)
                        if uid == "ro-cano-decision":
                            self.assertEqual(
                                query["var-at"], ["${__data.fields.decision_epoch}"]
                            )

    @unittest.skipUnless(DASHBOARD.exists(), "requires provisioned dashboard")
    def test_strategy_overview_and_decision_links(self):
        panels = dashboard()["panels"]
        by_id = {p["id"]: p for p in panels}
        detail = json.loads(DASHBOARD.with_name("decision.json").read_text())
        self.assertEqual(detail["uid"], "ro-cano-decision")
        for idx, panel in enumerate(panels):
            a = panel["gridPos"]
            for other in panels[idx + 1 :]:
                b = other["gridPos"]
                self.assertTrue(
                    a["x"] + a["w"] <= b["x"]
                    or b["x"] + b["w"] <= a["x"]
                    or a["y"] + a["h"] <= b["y"]
                    or b["y"] + b["h"] <= a["y"]
                )
        for panel in (by_id[1], by_id[6]):
            field = next(
                x
                for x in panel["fieldConfig"]["overrides"]
                if x["matcher"]["options"] == "time"
            )
            url = field["properties"][0]["value"][0]["url"]
            self.assertIn(detail["uid"], url)
            self.assertIn("var-session=${__data.fields.session_id:raw}", url)
            self.assertIn("var-at=${__data.fields.decision_epoch}", url)
            self.assertIn("var-market=${market:percentencode}", url)
            self.assertIn("d.t::text as decision_epoch", panel["targets"][0]["rawSql"])
            epoch = next(
                x
                for x in panel["fieldConfig"]["overrides"]
                if x["matcher"]["options"] == "decision_epoch"
            )
            self.assertEqual(
                epoch["properties"], [{"id": "custom.hidden", "value": True}]
            )
        overview = by_id[1]["targets"][0]["rawSql"]
        self.assertIn("s.history_available < s.history_required", overview)
        self.assertIn("s.active and s.market", overview)
        self.assertNotIn("${session:", overview)
        self.assertIn("$__unixEpochFilter(d.t)", by_id[6]["targets"][0]["rawSql"])
        for panel in detail["panels"]:
            sql = panel["targets"][0]["rawSql"]
            self.assertIn("d.session_id = substring(${session:sqlstring}", sql)
            self.assertIn("d.t = coalesce(", sql)
            self.assertIn("substring(${at:sqlstring} from '^[0-9]{1,10}$')", sql)
            self.assertIn("substring(${at:sqlstring} from '^([0-9]{10})000$')", sql)
            self.assertIn("s.market = ${market:sqlstring}", sql)
            self.assertNotIn("s.active", sql)

    @unittest.skipUnless(
        os.getenv("TEST_DSN") and DASHBOARD.exists(),
        "requires PostgreSQL and dashboard",
    )
    def test_exchange_isolation_and_filled_orders(self):
        with psycopg.connect(os.environ["TEST_DSN"], autocommit=True) as db:
            db.execute("create temp table probe(x int)")
            db.execute("set search_path to pg_temp")
            for path in (
                "schema.sql",
                "migrations/004.sql",
                "migrations/009.sql",
                "migrations/010.sql",
                "migrations/011.sql",
            ):
                db.execute(Path("deploy", path).read_text())
            with (
                patch.object(app, "market", "kraken BTC/EUR"),
                patch.object(app, "source", "kraken"),
                patch.object(app, "configured", {}),
            ):
                bars = [
                    market.candle(T - 60 * i, [100, 101, 99, 100, 1])
                    for i in range(app.n)
                ]
                app.insert_candles(db, bars)
                sid = app.session(db, "example", "a")

                def buy(bot):
                    bot.trading_cycle(True, spread_200_300=-0.01)
                    return bot.buy(
                        reason="B001 | cycle 1 | Example | age=0s, close=100, fill=0, sma3=100"
                    )

                app.run(db, sid, buy, T)
                app.insert_candles(db, [market.candle(T + 60, [101, 103, 99, 102, 1])])
                app.execute(db, T + 60)
                app.run(db, sid, lambda b: b.sell(), T + 60)
                app.insert_candles(db, [market.candle(T + 120, [102, 103, 99, 101, 1])])
                app.execute(db, T + 120)
                app.run(db, sid, lambda b: b.buy(), T + 120)
                peer = app.session(db, "peer", "a")

                def hold(bot):
                    bot.trading_cycle(False, spread_200_300=-0.015)
                    return bot.hold()

                app.run(db, peer, hold, T + 120)
                db.execute(
                    "insert into candles values('demo BTC/EUR',%s,1,1,1,1,1)", (T,)
                )
                self.assertEqual(app.feed_status(db, T + 120)["close"], 101)
                config = dashboard()
                markets, sessions = config["templating"]["list"]
                self.assertEqual(
                    db.execute(markets["query"]).fetchone()[0], "kraken BTC/EUR"
                )
                choices = db.execute(
                    sessions["query"].replace("${market:sqlstring}", "'kraken BTC/EUR'")
                ).fetchall()
                self.assertEqual(
                    [row[1] for row in choices], ["all", str(sid + 1), str(sid)]
                )
                prices, buys, sells = config["panels"][0]["targets"]

                def query(target, session="all", end=T + 120):
                    sql = (
                        target["rawSql"]
                        .replace("${market:sqlstring}", "'kraken BTC/EUR'")
                        .replace("${session:sqlstring}", "'" + str(session) + "'")
                    )
                    sql = sql.replace(
                        "$__unixEpochFilter(t)", f"t between {T} and {end}"
                    ).replace(
                        "$__unixEpochFilter(p.execution_t)",
                        f"p.execution_t between {T} and {end}",
                    )
                    sql = sql.replace(
                        "$__unixEpochFilter(d.t)", f"d.t between {T} and {end}"
                    )
                    return db.execute(sql).fetchall()

                self.assertEqual([r[1] for r in query(prices)], [100, 102, 101])
                # A lone first fill must be visible before the first sell.
                self.assertEqual(len(query(buys, sid, T + 60)), 1)
                self.assertEqual(query(sells, sid, T + 60), [])
                rows = query(buys, sid) + query(sells, sid)
                self.assertEqual(len(rows), 2)
                self.assertEqual(
                    [int(r[0].timestamp()) for r in rows], [T + 60, T + 120]
                )
                self.assertEqual([r[2].split()[1] for r in rows], ["buy", "sell"])
                decisions = next(p for p in config["panels"] if p["id"] == 6)
                recent = query(decisions["targets"][0], sid)
                self.assertEqual(
                    [row[1:5] for row in recent],
                    [
                        ("example", sid, "buy", 50),
                        ("example", sid, "sell", 100),
                        ("example", sid, "buy", 50),
                    ],
                )
                self.assertEqual(
                    query(decisions["targets"][0], sid + 1)[0][1:5],
                    ("peer", sid + 1, "hold", None),
                )
                self.assertEqual(
                    [row[5] for row in recent], ["pending", "filled", "filled"]
                )
                self.assertIsNone(recent[0][6])
                self.assertEqual(recent[-1][6], rows[0][0])
                self.assertEqual(
                    [r[1] for r in rows],
                    [
                        r[0]
                        for r in db.execute(
                            "select price from paper_orders where state='filled' order by execution_t"
                        )
                    ],
                )
                self.assertEqual(query(buys, sid + 1), [])
                self.assertEqual(query(sells, sid + 1), [])

                details = json.loads(DASHBOARD.with_name("decision.json").read_text())

                def inspect(session, minute, venue="kraken BTC/EUR"):
                    result = []
                    for panel in details["panels"]:
                        sql = (
                            panel["targets"][0]["rawSql"]
                            .replace("${market:sqlstring}", f"'{venue}'")
                            .replace("${session:sqlstring}", f"'{session}'")
                            .replace("${at:sqlstring}", f"'{minute}'")
                        )
                        result.append(db.execute(sql).fetchall())
                    return result

                signal, evidence, replay = inspect(sid, T * 1000)
                self.assertEqual(inspect(sid, T), [signal, evidence, replay])
                self.assertEqual(recent[-1][-1], str(T))
                self.assertEqual(recent[0][-1], str(T + 120))
                self.assertEqual(inspect(sid, recent[0][-1])[0][0][3], "BUY")
                self.assertEqual(inspect(sid, recent[1][-1])[0][0][3], "SELL")
                self.assertEqual(signal[0][9], "filled")
                self.assertEqual(replay[0][1], f"./bin/ro-cano replay {sid} {T}")
                from ro_cano.ops import decision

                data = decision.export(db, sid, T)
                self.assertEqual(data["inputs"]["wallet"]["cycle_number"], 0)
                self.assertEqual(data["inputs"]["wallet"]["units"], 0)
                self.assertEqual(data["inputs"]["minutes"], app.n)
                self.assertEqual(data["bars"][-1]["t"], T)
                self.assertEqual(data["recorded"]["indicators"]["sma3"], "100")
                with patch.object(decision, "load", return_value=lambda b: b.hold()):
                    result = decision.compare(data, "my_first_algo")
                decision.store(db, result)
                self.assertIn(("side", "buy", "hold"), inspect(sid, T * 1000)[2])
                self.assertEqual(
                    db.execute(
                        "select count(*) from paper_orders where session_id=%s", (sid,)
                    ).fetchone()[0],
                    2,
                )
                self.assertEqual(dict(evidence)["sma3"], "100")
                self.assertEqual(dict(evidence)["Entry gate"], "Open")
                signal, evidence, replay = inspect(peer, (T + 120) * 1000)
                self.assertEqual(signal[0][9], "No order · hold")
                self.assertEqual(dict(evidence)["Entry gate"], "Closed")
                self.assertEqual(dict(evidence)["Gate · spread_200_300"], "-0.015%")
                for missing in (
                    inspect(peer, T * 1000),
                    inspect(sid, "bad value"),
                    inspect(sid, T * 1000, "demo BTC/EUR"),
                    inspect(sid, T + 60 * 100),
                    inspect(sid, T * 1000 + 1),
                ):
                    self.assertEqual(missing[:2], [[], []])
                    self.assertEqual(missing[2][0][0], "Decision not found")
                db.execute("update sessions set active=false where id=%s", (sid,))
                self.assertEqual(inspect(sid, T * 1000)[0][0][9], "filled")
                waiting = app.session(db, "waiting", "a")
                app.run(db, waiting, lambda b: b.sma(450, minutes_ago=800), T + 120)
                rows = query(
                    next(p for p in config["panels"] if p["id"] == 1)["targets"][0]
                )
                self.assertEqual(len(rows), 2)
                self.assertEqual(
                    rows[1][2:4], ("Waiting for history", f"{app.n + 2} / 1250")
                )
                self.assertIsNone(rows[1][4])
