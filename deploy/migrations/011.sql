-- Additive instrumentation for schema 10. Preserve the runner's fingerprint
-- and all live paper sessions. The runner records history before updating
-- its cycle flags. Keep the pre-decision inputs transaction-local until INSERT.
SELECT pg_advisory_xact_lock(47004);
CREATE OR REPLACE FUNCTION paper_candle_digest(venue text, ending bigint, n int)
RETURNS text LANGUAGE sql STABLE STRICT AS $$
 SELECT CASE WHEN count(*) = n THEN
    encode(sha256(string_agg(int8send(t)||float8send(o)||float8send(h)||
      float8send(l)||float8send(c)||float8send(v),''::bytea ORDER BY t)), 'hex')
    END
 FROM candles
 WHERE market=venue AND t BETWEEN ending-(n-1)*60 AND ending
   AND t%60=0 AND o IS NOT NULL AND h IS NOT NULL AND l IS NOT NULL
   AND c IS NOT NULL AND v IS NOT NULL
$$;

CREATE OR REPLACE FUNCTION paper_replay_inputs() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.history_available=NEW.history_required AND NEW.history_required BETWEEN 1 AND 43200
    AND NEW.history_t IS NOT NULL AND OLD.paper_settings IS NOT NULL THEN
   PERFORM set_config('ro_cano.decision_input',jsonb_build_object(
      'session',OLD.id,'t',NEW.history_t,'wallet',OLD.wallet,
      'minutes',NEW.history_required,'market',OLD.market,
      'settings',OLD.paper_settings,'revision',OLD.revision)::text,true);
 END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS paper_replay_inputs ON sessions;
CREATE TRIGGER paper_replay_inputs BEFORE UPDATE OF history_t ON sessions
 FOR EACH ROW EXECUTE FUNCTION paper_replay_inputs();

CREATE OR REPLACE FUNCTION paper_record_replay() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
 inputs jsonb := nullif(current_setting('ro_cano.decision_input',true),'')::jsonb;
 digest text;
BEGIN
 IF inputs->>'session'=NEW.session_id::text AND inputs->>'t'=NEW.t::text THEN
   digest := paper_candle_digest(inputs->>'market',NEW.t,(inputs->>'minutes')::int);
   IF digest IS NOT NULL THEN
     NEW.decision_context := coalesce(NEW.decision_context,'{}'::jsonb) ||
       jsonb_build_object('replay',inputs || jsonb_build_object('digest',digest));
   END IF;
   PERFORM set_config('ro_cano.decision_input','',true);
 END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS paper_record_replay ON decisions;
CREATE TRIGGER paper_record_replay BEFORE INSERT ON decisions
 FOR EACH ROW EXECUTE FUNCTION paper_record_replay();

-- Only the most recent comparison for a decision, not a new paper order.
CREATE TABLE IF NOT EXISTS paper_replays (
 session_id bigint NOT NULL, t bigint NOT NULL, result jsonb NOT NULL,
 compared_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(session_id,t),
 FOREIGN KEY(session_id,t) REFERENCES decisions(session_id,t)
);
