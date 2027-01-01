-- Run only through the explicit maintenance command, in one transaction.
-- No CASCADE: an unexpected dependency must abort the reset, not be erased.
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
TRUNCATE TABLE public.paper_replays, public.paper_orders, public.decisions, public.sessions, public.reports
    CONTINUE IDENTITY RESTRICT;
