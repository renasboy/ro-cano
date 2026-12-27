-- Private account observations are independent of paper sessions.
SELECT pg_advisory_xact_lock(47004);
CREATE TABLE IF NOT EXISTS account_observations (
 account text NOT NULL,
 venue text NOT NULL CHECK (venue IN ('kraken','bitvavo','coinbase')),
 symbol text NOT NULL,
 remote_id text NOT NULL,
 revision bigint NOT NULL CHECK (revision > 0),
 client_id text,
 side text NOT NULL CHECK (side IN ('buy','sell')),
 price numeric NOT NULL CHECK (price > 0),
 amount numeric NOT NULL CHECK (amount > 0),
 filled numeric NOT NULL CHECK (filled >= 0 AND filled <= amount),
 verified_state text NOT NULL CHECK (verified_state IN ('open','partial','filled','cancelled','rejected')),
 issue text CHECK (issue IN ('unavailable','inconsistent')),
 observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY (account,venue,symbol,remote_id,revision),
 CHECK ((verified_state = 'filled') = (filled = amount)),
 CHECK (verified_state <> 'partial' OR filled > 0),
 CHECK (verified_state NOT IN ('open','rejected') OR filled = 0)
);
CREATE OR REPLACE VIEW account_latest AS
 SELECT DISTINCT ON (account,venue,symbol,remote_id) *
 FROM account_observations
 ORDER BY account,venue,symbol,remote_id,revision DESC;
INSERT INTO schema_versions(version) VALUES (5) ON CONFLICT DO NOTHING;
