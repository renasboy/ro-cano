-- Additive migration. Apply under a transaction through bin/migrate.
SELECT pg_advisory_xact_lock(47004);
CREATE TABLE IF NOT EXISTS schema_versions (
 version int PRIMARY KEY,
 applied_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS risk jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS pause_reason text;
CREATE TABLE IF NOT EXISTS paper_orders (
 session_id bigint NOT NULL,
 decision_t bigint NOT NULL,
 side text NOT NULL CHECK (side IN ('buy','sell')),
 percentage float8 NOT NULL CHECK (percentage > 0 AND percentage <= 100),
 state text NOT NULL CHECK (state IN ('pending','filled','rejected','expired','cancelled')),
 reason text NOT NULL DEFAULT '',
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 execution_t bigint,
 price float8,
 amount float8,
 notional float8,
 fee float8,
 realized float8,
 PRIMARY KEY (session_id,decision_t),
 FOREIGN KEY (session_id,decision_t) REFERENCES decisions(session_id,t),
 CHECK (state <> 'filled' OR (execution_t IS NOT NULL AND price > 0 AND amount > 0 AND notional > 0 AND fee >= 0 AND realized IS NOT NULL
                             AND price IS NOT NULL AND amount IS NOT NULL AND notional IS NOT NULL AND fee IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS paper_order_state ON paper_orders(state,decision_t);
-- Older unprocessed decisions are eligible to expire or be reconciled.
-- Do not invent historical fill price, amount or fees for pre-v0.4 orders.
INSERT INTO paper_orders(session_id,decision_t,side,percentage,state,reason)
SELECT d.session_id,d.t,d.side,d.pct,
       CASE WHEN s.active THEN 'pending' ELSE 'cancelled' END,
       'Migrated pending paper decision'
FROM decisions d JOIN sessions s ON s.id=d.session_id
WHERE NOT d.processed AND d.side IN ('buy','sell')
ON CONFLICT DO NOTHING;
CREATE OR REPLACE VIEW status AS
 SELECT s.id,s.market,s.strategy,s.revision,s.paused,s.wallet,d.t,d.side,d.reason,d.equity,
        s.pause_reason,s.risk
 FROM sessions s LEFT JOIN LATERAL
 (SELECT * FROM decisions WHERE session_id=s.id ORDER BY t DESC LIMIT 1) d ON true WHERE active;
INSERT INTO schema_versions(version) VALUES(4) ON CONFLICT DO NOTHING;
