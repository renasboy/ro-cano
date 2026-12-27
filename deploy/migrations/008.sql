-- A single durable safety switch. Rerunning setup never re-arms it.
SELECT pg_advisory_xact_lock(47004);
CREATE TABLE IF NOT EXISTS execution_guard (
 singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
 epoch bigint NOT NULL DEFAULT 0,
 armed_until timestamptz,
 account text,
 key_hash text,
 max_order_eur numeric CHECK (max_order_eur > 0),
 max_daily_eur numeric CHECK (max_daily_eur >= max_order_eur),
 fee_buffer numeric CHECK (fee_buffer >= 0 AND fee_buffer < 1),
 CHECK (armed_until IS NULL OR (account IS NOT NULL AND key_hash IS NOT NULL
       AND max_order_eur IS NOT NULL AND max_daily_eur IS NOT NULL AND fee_buffer IS NOT NULL))
);
INSERT INTO execution_guard(singleton) VALUES (true) ON CONFLICT DO NOTHING;
-- Old previews cannot be submitted, but old orders remain available for recovery.
ALTER TABLE execution_orders ADD COLUMN IF NOT EXISTS guard_epoch bigint;
ALTER TABLE execution_orders ADD COLUMN IF NOT EXISTS balance_snapshot jsonb;
CREATE INDEX IF NOT EXISTS execution_submissions ON execution_orders(submitted_at)
 WHERE submitted_at IS NOT NULL;
INSERT INTO schema_versions(version) VALUES (8) ON CONFLICT DO NOTHING;

-- An older image must not be able to claim a preview after the upgrade.
CREATE OR REPLACE FUNCTION public.require_execution_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.submitted_at IS NULL AND NEW.submitted_at IS NOT NULL THEN
  IF NOT EXISTS (
   SELECT 1 FROM execution_guard g WHERE g.singleton
   AND g.armed_until > clock_timestamp() AND g.epoch=OLD.guard_epoch
   AND g.account=OLD.account AND g.key_hash=OLD.key_hash AND g.fee_buffer=OLD.fee_buffer
   AND OLD.balance_snapshot IS NOT NULL AND OLD.price*OLD.amount <= g.max_order_eur
   AND OLD.created_at > clock_timestamp()-interval '5 minutes'
  ) THEN
   RAISE EXCEPTION 'No valid execution approval' USING ERRCODE='check_violation';
  END IF;
 END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS execution_claim_guard ON execution_orders;
CREATE TRIGGER execution_claim_guard BEFORE UPDATE OF submitted_at ON execution_orders
 FOR EACH ROW EXECUTE FUNCTION public.require_execution_guard();
