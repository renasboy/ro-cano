-- No invented settings for historical sessions. A new runner archives legacy
-- sessions before the executor can settle orders under a different policy.
SELECT pg_advisory_xact_lock(47004);
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS paper_settings jsonb;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS worker_seen_at timestamptz;
INSERT INTO schema_versions(version) VALUES(9) ON CONFLICT DO NOTHING;
