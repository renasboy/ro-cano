-- A separate virtual wallet per rehearsal. Never linked to paper or private data.
SELECT pg_advisory_xact_lock(47004);
CREATE TABLE IF NOT EXISTS rehearsal_orders (
 client_id uuid PRIMARY KEY,
 scenario text NOT NULL CHECK (scenario IN ('timeout','partial-cancel','filled','rejected','missing')),
 symbol text NOT NULL,
 side text NOT NULL CHECK (side IN ('buy','sell')),
 price numeric NOT NULL CHECK (price > 0),
 amount numeric NOT NULL CHECK (amount > 0),
 rate numeric NOT NULL CHECK (rate >= 0 AND rate < 1),
 initial_base numeric NOT NULL CHECK (initial_base >= 0),
 initial_quote numeric NOT NULL CHECK (initial_quote >= 0),
 remote_id text UNIQUE,
 verified_state text NOT NULL DEFAULT 'pending'
   CHECK (verified_state IN ('pending','open','partial','filled','cancelled','rejected')),
 issue text CHECK (issue IN ('awaiting_receipt','unavailable','inconsistent')),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 CHECK (CASE WHEN side='buy' THEN initial_quote >= price*amount*(1+rate)
             ELSE initial_base >= amount END),
 CHECK ((remote_id IS NULL) = (verified_state='pending'))
);
-- Only the mock venue writes the receipt. The client can read but never resend it.
CREATE TABLE IF NOT EXISTS rehearsal_receipts (
 client_id uuid PRIMARY KEY REFERENCES rehearsal_orders,
 report jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS rehearsal_fills (
 client_id uuid NOT NULL REFERENCES rehearsal_orders,
 trade_id text NOT NULL,
 amount numeric NOT NULL CHECK (amount > 0),
 price numeric NOT NULL CHECK (price > 0),
 fee numeric NOT NULL CHECK (fee >= 0),
 PRIMARY KEY (client_id,trade_id)
);
-- Derive balances from the immutable initial funds and the deduplicated fills.
-- An uncertain read never releases a reservation.
CREATE OR REPLACE VIEW rehearsal_status AS
 WITH totals AS (
   SELECT client_id, sum(amount) AS filled, sum(amount*price) AS cost,
          sum(fee) AS fees, count(*) AS fills
   FROM rehearsal_fills GROUP BY client_id
 ), positions AS (
   SELECT o.*, coalesce(t.filled,0) AS filled, coalesce(t.cost,0) AS cost,
          coalesce(t.fees,0) AS fees, coalesce(t.fills,0) AS fills,
          CASE WHEN o.verified_state IN ('filled','cancelled','rejected') THEN 0
               ELSE o.amount-coalesce(t.filled,0) END AS remaining
   FROM rehearsal_orders o LEFT JOIN totals t USING (client_id)
 ), balances AS (
   SELECT p.*, CASE WHEN side='buy' THEN initial_base+filled ELSE initial_base-filled END AS base_balance,
          CASE WHEN side='buy' THEN initial_quote-cost-fees ELSE initial_quote+cost-fees END AS quote_balance,
          CASE WHEN side='buy' THEN remaining*price*(1+rate) ELSE 0 END AS quote_reserved,
          CASE WHEN side='sell' THEN remaining ELSE 0 END AS base_reserved
   FROM positions p
 )
 SELECT client_id,scenario,symbol,side,price,amount,remote_id,verified_state,issue,
        CASE WHEN issue IS NULL THEN verified_state ELSE 'unknown' END AS state,
        filled,fills,fees,base_reserved,quote_reserved,
        base_balance-base_reserved AS base_free,quote_balance-quote_reserved AS quote_free,
        created_at,updated_at
 FROM balances;
INSERT INTO schema_versions(version) VALUES (6) ON CONFLICT DO NOTHING;
