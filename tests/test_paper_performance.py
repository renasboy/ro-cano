"""Reporting uses only filled paper orders and a common candle window."""

import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import psycopg
from psycopg.rows import dict_row

from ro_cano import app
from ro_cano.ops import performance

MARKET = "kraken BTC/EUR"
DASH = Path("grafana/json/performance.json")


class Reports(unittest.TestCase):
    def test_cli_uses_only_selected_market(self):
        db = Mock()
        db.execute.return_value.fetchone.return_value = {"last_t": 360}
        db.execute.return_value.fetchall.return_value = []
        with patch.object(app, "market", MARKET):
            output = performance.report(db, "performance", 4, None, None)
            self.assertEqual(
                (output["requested_from"], output["requested_to"]), (120, 360)
            )
            self.assertEqual(db.execute.call_args.args[1], (MARKET, 120, 360))
            self.assertIn("paper_performance", db.execute.call_args.args[0])
            self.assertNotIn("reports", db.execute.call_args.args[0])
            performance.report(db, "cycles", 4, 360, 3)
            self.assertEqual(db.execute.call_args.args[1], (MARKET, 120, 360, 3, 3))

    @unittest.skipUnless(DASH.exists(), "requires host checkout")
    def test_dashboard_navigation_and_filters(self):
        dashboard = json.loads(DASH.read_text())
        overview = json.loads(DASH.with_name("overview.json").read_text())
        self.assertIn(dashboard["uid"], overview["links"][0]["url"])
        self.assertIn("${__url_time_range}", overview["links"][0]["url"])
        summary, cycles = [p["targets"][0]["rawSql"] for p in dashboard["panels"]]
        for sql in (summary, cycles):
            self.assertIn("${market:sqlstring}", sql)
            self.assertIn("$__unixEpochFrom()", sql)
            self.assertIn("$__unixEpochTo()", sql)
            self.assertNotIn("reports", sql)
        self.assertNotIn("${session:", summary)
        self.assertIn("${session:sqlstring}", cycles)


@unittest.skipUnless(
    os.getenv("TEST_DSN") and DASH.exists(),
    "requires disposable PostgreSQL and dashboards",
)
class ReportsDB(unittest.TestCase):
    def setUp(self):
        db = psycopg.connect(
            os.environ["TEST_DSN"], autocommit=True, row_factory=dict_row
        )
        self.addCleanup(db.close)
        self.db = db
        db.execute("create temp table probe(x int)")
        db.execute("set search_path to pg_temp")
        for path in [
            "schema.sql",
            "migrations/004.sql",
            "migrations/009.sql",
            "migrations/010.sql",
            "migrations/011.sql",
            "migrations/012.sql",
            "migrations/012.sql",
        ]:
            db.execute(Path("deploy", path).read_text())
        db.execute("""insert into sessions(market,strategy,revision,wallet,paper_settings) values
            ('kraken BTC/EUR','one','x','{}','{"capital":1000}'),
            ('kraken BTC/EUR','two','x','{}','{"capital":1000}'),
            ('kraken BTC/EUR','three','x','{}','{"capital":1000}'),
            ('other BTC/EUR','one','x','{}','{"capital":1000}');
            insert into candles select 'kraken BTC/EUR',t,100,150,80,
              case t when 120 then 120 when 180 then 90 when 240 then 130 else 100 end,1
              from generate_series(60,420,60) t;
            insert into decisions(session_id,t,side,reason,pct,processed) values
              (1,60,'buy','one',50,true),(1,120,'sell','one',50,true),(1,180,'sell','one',100,true),
              (1,240,'buy','one',50,true),(1,300,'sell','one',100,true),
              (2,120,'buy','one',100,true),(2,180,'buy','one',50,true),(2,240,'sell','one',100,true),
              (3,60,'hold','one',0,true),(4,360,'hold','one',0,true);
            insert into paper_orders(session_id,decision_t,side,percentage,state,execution_t,price,amount,notional,fee,realized) values
              (1,60,'buy',50,'filled',120,100,5,500,5,0),
              (1,120,'sell',50,'filled',180,120,2.5,300,3,44.5),
              (1,180,'sell',100,'filled',240,130,2.5,325,3.25,69.25),
              (1,240,'buy',50,'filled',300,100,5,500,5,0),
              (1,300,'sell',100,'rejected',null,null,null,null,null,null),
              (2,120,'buy',100,'filled',180,100,5,500,5,0),
              (2,180,'buy',50,'filled',240,100,1,100,1,0),
              (2,240,'sell',100,'filled',300,100,6,600,6,-12);
            insert into reports(market,strategy,result) values('kraken BTC/EUR','one','{"equity":99999}')""")

    def test_common_window_and_cycles(self):
        with patch.object(app, "market", MARKET):
            rows = performance.report(self.db, "performance", 5, 360, None)["rows"]
            cycles = performance.report(self.db, "cycles", 5, 360, 1)["rows"]
            early = performance.report(self.db, "cycles", 2, 180, 1)["rows"]
        self.assertEqual([x["start_at"].timestamp() for x in rows], [120] * 3)
        one, three, two = rows
        self.assertEqual(
            (one["starting_equity"], one["ending_equity"]), (1095, 1108.75)
        )
        self.assertEqual(
            (one["realized"], one["unrealized_change"], one["ending_unrealized"]),
            (113.75, -100, -5),
        )
        self.assertEqual(
            (
                one["fees"],
                one["held_minutes"],
                one["exposure_pct"],
                one["completed_cycles"],
            ),
            (11.25, 3, 75, 1),
        )
        self.assertEqual(
            (two["realized"], two["ending_unrealized"], two["completed_cycles"]),
            (-12, 0, 1),
        )
        self.assertEqual((three["ending_equity"], three["held_minutes"]), (1000, 0))
        self.assertEqual([x["status"] for x in cycles], ["Open", "Closed"])
        self.assertEqual(
            (cycles[1]["sells"], cycles[1]["held_minutes"], cycles[1]["fees"]),
            (2, 2, 11.25),
        )
        self.assertEqual((early[0]["status"], early[0]["units_left"]), ("Open", 2.5))
        for panel, expected in zip(
            json.loads(DASH.read_text())["panels"], (rows, cycles), strict=True
        ):
            sql = (
                panel["targets"][0]["rawSql"]
                .replace("${market:sqlstring}", "'kraken BTC/EUR'")
                .replace("${session:sqlstring}", "'1'")
                .replace("$__unixEpochFrom()", "60")
                .replace("$__unixEpochTo()", "360")
            )
            self.assertEqual(self.db.execute(sql).fetchall(), expected)

    def test_gap_does_not_make_a_return(self):
        self.db.execute("delete from candles where t=240")
        rows = self.db.execute(
            "select * from paper_performance(%s,60,360)", (MARKET,)
        ).fetchall()
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertEqual(row["status"], "Missing candles")
            self.assertIsNone(row["return_pct"])
            self.assertIsNone(row["drawdown_pct"])
