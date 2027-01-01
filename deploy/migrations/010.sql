-- Last history check by each worker. No assumptions about old sessions.
SELECT pg_advisory_xact_lock(47004);
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS history_t bigint;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS history_available integer;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS history_required integer;
ALTER TABLE decisions ADD COLUMN IF NOT EXISTS decision_context jsonb;
INSERT INTO schema_versions(version) VALUES(10) ON CONFLICT DO NOTHING;
