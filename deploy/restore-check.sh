#!/bin/sh
# Runs only in the isolated container. No host paths, credentials, or TCP.
set -eu
umask 077
root=$(mktemp -d /tmp/ro-cano-check.XXXXXXXX)
export PGDATA="$root/pg" PGHOST="$root" PGUSER=postgres PGDATABASE=postgres
unset PGSERVICE PGPORT PGOPTIONS
initdb -U postgres --auth=trust --encoding=UTF8 --no-locale >/dev/null
pg_ctl -l "$root/server.log" -o "-c listen_addresses='' -k $root" -w start >/dev/null
trap 'pg_ctl -m fast -w stop >/dev/null' EXIT
pg_restore --single-transaction --exit-on-error --no-owner --no-privileges -d postgres
psql -X -qAt -v ON_ERROR_STOP=1 -1 <<'SQL'
DO $$
BEGIN
 IF coalesce((SELECT max(version) FROM schema_versions),0) NOT IN (9,10)
    OR (SELECT count(*) FROM execution_guard) <> 1
    OR EXISTS (SELECT FROM sessions WHERE active AND paper_settings IS NULL)
    OR EXISTS (SELECT FROM paper_orders p JOIN decisions d
        ON d.session_id=p.session_id AND d.t=p.decision_t
        WHERE p.state='pending' AND d.processed)
 THEN RAISE EXCEPTION 'Unexpected schema or inconsistent ledger'; END IF;
 IF (SELECT max(version) FROM schema_versions) = 10 THEN
    PERFORM history_t, history_available, history_required FROM sessions LIMIT 0;
    PERFORM decision_context FROM decisions LIMIT 0;
 END IF;
 PERFORM 1 FROM status LIMIT 0;
 PERFORM 1 FROM paper_console_status LIMIT 0;
 PERFORM 1 FROM rehearsal_status LIMIT 0;
END $$;
-- Invalidate any copied approvals. Never send or recover orders from a dump.
UPDATE execution_guard SET armed_until=NULL, epoch=epoch+1;
SQL
psql -X -qAt -v ON_ERROR_STOP=1 -c "$1"
