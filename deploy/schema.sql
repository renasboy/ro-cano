CREATE TABLE candles (
 market text, t bigint, o float8, h float8, l float8, c float8, v float8,
 PRIMARY KEY (market,t)
);
CREATE TABLE sessions (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 market text NOT NULL, strategy text NOT NULL, revision text NOT NULL,
 wallet jsonb NOT NULL, paused boolean DEFAULT false,
 active boolean DEFAULT true, start_time timestamptz DEFAULT now()
);
CREATE UNIQUE INDEX current_run ON sessions(market,strategy) WHERE active;
CREATE TABLE decisions (
 session_id bigint REFERENCES sessions, t bigint, side text, pct float8, reason text,
 rsi float8, histogram float8, equity float8, filled boolean, processed boolean DEFAULT false,
 PRIMARY KEY(session_id,t)
);
CREATE TABLE reports (created timestamptz default now(),market text, strategy text,revision text,result jsonb);
CREATE VIEW status AS
 SELECT s.id,s.market,s.strategy,s.revision,s.paused,s.wallet,d.t,d.side,d.reason,d.equity
 FROM sessions s LEFT JOIN LATERAL
 (SELECT * FROM decisions WHERE session_id=s.id ORDER BY t DESC LIMIT 1) d ON true WHERE active;
