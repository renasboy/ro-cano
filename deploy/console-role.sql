-- Installed by bin/migrate, after 009. No change to the worker schema or
-- strategy fingerprint. Only the console can invoke the two state transitions.
\getenv console_password CONSOLE_PASSWORD
SELECT format('CREATE ROLE paper_console LOGIN PASSWORD %L', :'console_password')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='paper_console') \gexec

CREATE OR REPLACE VIEW public.paper_console_status AS
 SELECT s.id, s.strategy, s.market, s.paused, s.pause_reason, s.wallet,
        s.paper_settings, s.worker_seen_at,
        coalesce(s.worker_seen_at > clock_timestamp() - interval '90 seconds', false) AS online,
        (SELECT max(c.t) FROM public.candles c WHERE c.market = s.market) AS candle_t,
        d.t, d.side, d.reason, d.equity,
        (SELECT count(*) FROM public.paper_orders p
          WHERE p.session_id = s.id AND p.state = 'pending') AS pending
 FROM public.sessions s
 LEFT JOIN LATERAL (
     SELECT t, side, reason, equity FROM public.decisions
     WHERE session_id = s.id ORDER BY t DESC LIMIT 1
 ) d ON true
 WHERE s.active AND s.paper_settings IS NOT NULL;

CREATE OR REPLACE VIEW public.paper_console_orders AS
 SELECT s.id, p.decision_t, p.side, p.percentage, p.state, p.reason, p.notional, p.fee
 FROM public.sessions s
 CROSS JOIN LATERAL (
     SELECT * FROM public.paper_orders WHERE session_id = s.id
     ORDER BY decision_t DESC LIMIT 5
 ) p
 WHERE s.active AND s.paper_settings IS NOT NULL;

-- Take the same session lock as the runner, executor and CLI before inspecting
-- current state. Never accept a stale page for a replacement session or a new
-- decision. A manual resume must not acknowledge or reset a risk baseline.
CREATE OR REPLACE FUNCTION public.paper_console_control(target_id bigint, expected_t bigint, stop boolean)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    current_session public.sessions%ROWTYPE;
BEGIN
    SELECT * INTO current_session FROM public.sessions
    WHERE id = target_id AND active AND paper_settings IS NOT NULL FOR UPDATE;
    IF NOT FOUND OR stop IS NULL OR current_session.paused IS DISTINCT FROM NOT stop
        OR (SELECT max(t) FROM public.decisions WHERE session_id = target_id) IS DISTINCT FROM expected_t
        OR (NOT stop AND current_session.pause_reason IS DISTINCT FROM 'manual') THEN
        RETURN false;
    END IF;
    IF stop THEN
        UPDATE public.paper_orders SET state='cancelled', reason='operator_pause', updated_at=now()
        WHERE session_id=target_id AND state='pending';
        UPDATE public.decisions SET processed=true, filled=false
        WHERE session_id=target_id AND NOT processed;
    END IF;
    UPDATE public.sessions SET paused=stop, pause_reason=CASE WHEN stop THEN 'manual' END
    WHERE id=target_id;
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION public.paper_console_control(bigint,bigint,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.paper_console_control(bigint,bigint,boolean) TO paper_console;
GRANT SELECT ON public.paper_console_status, public.paper_console_orders TO paper_console;
