-- Private, manual Kraken limit orders. No paper or dashboard access.
SELECT pg_advisory_xact_lock(47004);
CREATE TABLE IF NOT EXISTS execution_orders (
 client_id uuid PRIMARY KEY,
 account text NOT NULL,
 key_hash text NOT NULL,
 side text NOT NULL CHECK (side IN ('buy','sell')),
 price numeric NOT NULL CHECK (price > 0),
 amount numeric NOT NULL CHECK (amount > 0),
 fee_buffer numeric NOT NULL CHECK (fee_buffer >= 0 AND fee_buffer < 1),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 submitted_at timestamptz,
 remote_id text UNIQUE,
 verified_state text NOT NULL DEFAULT 'pending'
   CHECK (verified_state IN ('pending','open','partial','filled','cancelled','rejected')),
 filled numeric NOT NULL DEFAULT 0 CHECK (filled >= 0 AND filled <= amount),
 issue text CHECK (issue IN ('awaiting_ack','awaiting_read','unavailable','inconsistent','awaiting_cancel')),
 cancel_requested_at timestamptz,
 revision bigint NOT NULL DEFAULT 0,
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 CHECK (submitted_at IS NOT NULL OR (issue IS NULL AND remote_id IS NULL AND verified_state='pending')),
 CHECK (verified_state='pending' OR remote_id IS NOT NULL),
 CHECK ((verified_state='filled') = (filled=amount)),
 CHECK (verified_state <> 'partial' OR filled > 0),
 CHECK (verified_state NOT IN ('pending','open','rejected') OR filled = 0)
);
-- One active order across this installation, even if a key or account label changes.
CREATE UNIQUE INDEX IF NOT EXISTS execution_one_active ON execution_orders ((true))
 WHERE submitted_at IS NOT NULL AND (issue IS NOT NULL OR verified_state IN ('pending','open','partial'));
INSERT INTO schema_versions(version) VALUES (7) ON CONFLICT DO NOTHING;
