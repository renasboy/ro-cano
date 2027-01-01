-- Paper reporting only. No changes to the execution ledger or worker schema.
-- An exit is a filled 100% sale. A rejected signal or a partial exit is not
-- a boundary. Close timestamps identify the execution candle; the actual
-- simulated fill is at its open, one minute earlier.
SELECT pg_advisory_xact_lock(47004);

CREATE OR REPLACE FUNCTION paper_fills(venue text, through_t bigint)
RETURNS TABLE(sid bigint, cycle bigint, execution_t bigint, side text, full_exit boolean,
              amount float8, notional float8, fee float8, realized float8)
LANGUAGE sql STABLE STRICT AS $$
 SELECT p.session_id, 1+count(*) FILTER (WHERE p.side='sell' AND p.percentage=100)
          OVER (PARTITION BY p.session_id ORDER BY p.execution_t,p.decision_t
                ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),
        p.execution_t,p.side,p.side='sell' AND p.percentage=100,
        p.amount,p.notional,p.fee,p.realized
 FROM sessions s JOIN paper_orders p ON p.session_id=s.id
 WHERE s.market=venue AND p.state='filled' AND p.execution_t<=through_t
$$;

CREATE OR REPLACE FUNCTION paper_cycles(venue text, from_t bigint, to_t bigint)
RETURNS TABLE(strategy text, session_id bigint, cycle bigint, status text,
              opened_at timestamptz, closed_at timestamptz, held_minutes bigint,
              buys bigint, sells bigint, fees numeric, realized numeric,
              units_left float8)
LANGUAGE sql STABLE STRICT AS $$
 WITH bounds AS (
   SELECT least(to_t,(SELECT max(t) FROM candles WHERE market=venue)) AS hi
 ), periods AS (
   SELECT f.sid,f.cycle,min(f.execution_t)-60 AS opened,
          max(f.execution_t-60) FILTER (WHERE f.full_exit) AS closed,
          count(*) FILTER (WHERE f.side='buy') AS buys,
          count(*) FILTER (WHERE f.side='sell') AS sells,
          sum(f.fee) AS fees,sum(f.realized) AS realized,
          sum(CASE WHEN f.side='buy' THEN f.amount ELSE -f.amount END) AS units
   FROM bounds b CROSS JOIN LATERAL paper_fills(venue,b.hi) f
   GROUP BY f.sid,f.cycle
 ), spans AS (
   SELECT p.*,s.strategy,s.active,
          coalesce(p.closed,CASE WHEN s.active THEN b.hi ELSE
            least(b.hi,coalesce((SELECT max(d.t) FROM decisions d WHERE d.session_id=s.id),p.opened))
          END) AS stop_t
   FROM periods p JOIN sessions s ON s.id=p.sid CROSS JOIN bounds b
   WHERE p.opened<b.hi AND p.buys>0
 )
 SELECT p.strategy,p.sid,p.cycle,
        CASE WHEN p.closed IS NOT NULL THEN 'Closed' WHEN p.active THEN 'Open'
             ELSE 'Archived open' END,
        to_timestamp(p.opened),to_timestamp(p.closed),(p.stop_t-p.opened)/60,
        p.buys,p.sells,round(p.fees::numeric,2),round(p.realized::numeric,2),
        CASE WHEN p.closed IS NOT NULL THEN 0 ELSE p.units END
 FROM spans p WHERE p.stop_t>=from_t
 ORDER BY p.opened DESC,p.sid
$$;

-- Reconstruct the ledger at each close rather than using today's wallet
-- for a historical range. The proportional cost removed on a sale equals
-- net proceeds minus the realized result already recorded by the executor.
CREATE OR REPLACE FUNCTION paper_performance(venue text, from_t bigint, to_t bigint)
RETURNS TABLE(strategy text, session_id bigint, status text, start_at timestamptz,
 end_at timestamptz, starting_equity numeric, ending_equity numeric, return_pct numeric,
 fees numeric, realized numeric, unrealized_change numeric, ending_unrealized numeric,
 drawdown_pct numeric, held_minutes bigint, exposure_pct numeric, completed_cycles bigint)
LANGUAGE sql STABLE STRICT AS $$
 WITH roster AS (
   SELECT s.id,s.strategy,s.paused,(s.paper_settings->>'capital')::float8 AS initial,
          (SELECT min(d.t) FROM decisions d WHERE d.session_id=s.id) AS first_t
   FROM sessions s WHERE s.active AND s.market=venue
 ), bounds AS (
   SELECT greatest(ceil(from_t/60.0)::bigint*60,max(first_t)) AS lo,
          least(floor(to_t/60.0)::bigint*60,(SELECT max(t) FROM candles WHERE market=venue)) AS hi
   FROM roster WHERE first_t<=to_t AND initial>0
 ), windows AS (
   SELECT r.*,b.lo,b.hi,
          CASE WHEN r.first_t IS NULL THEN 'No decisions yet'
               WHEN r.initial IS NULL OR r.initial<=0 THEN 'No starting capital'
               WHEN b.hi IS NULL OR r.first_t>b.hi OR b.lo>=b.hi THEN 'No shared period'
               WHEN b.hi-b.lo>31*86400 THEN 'Select at most 31 days'
               WHEN r.paused THEN 'Paused' ELSE 'Active' END AS state
   FROM roster r CROSS JOIN bounds b
 ), fills AS (
   SELECT f.*, greatest(f.execution_t,w.lo) AS t,
          CASE WHEN f.side='buy' THEN -(f.notional+f.fee) ELSE f.notional-f.fee END AS cash_delta,
          CASE WHEN f.side='buy' THEN f.amount ELSE -f.amount END AS units_delta
   FROM windows w CROSS JOIN LATERAL paper_fills(venue,w.hi) f
   WHERE w.id=f.sid AND w.state IN ('Active','Paused')
 ), events AS (
   SELECT sid,t,sum(cash_delta) AS cash_delta,sum(units_delta) AS units_delta,
          sum(realized) AS realized,sum(fee) AS fee,count(*) FILTER (WHERE full_exit) AS exits,
          (array_agg(full_exit ORDER BY execution_t DESC))[1] AS flat
   FROM fills GROUP BY sid,t
 ), series AS (
   SELECT w.id,w.lo,w.hi,c.t,c.c, w.initial + coalesce(sum(e.cash_delta) OVER seq,0) AS cash,
          coalesce(sum(e.realized) OVER seq,0) AS realized,
          coalesce(sum(e.fee) OVER seq,0) AS fees,
          coalesce(sum(e.exits) OVER seq,0)::bigint AS exits,
          coalesce(sum(e.units_delta) OVER seq,0) AS units,
          count(e.flat) OVER seq AS step,e.flat
   FROM windows w JOIN candles c ON c.market=venue AND c.t BETWEEN w.lo AND w.hi
   LEFT JOIN events e ON e.sid=w.id AND e.t=c.t
   WHERE w.state IN ('Active','Paused') AND c.t%60=0 AND c.c>0
   WINDOW seq AS (PARTITION BY w.id ORDER BY c.t)
 ), marks AS (
   SELECT *,cash+CASE WHEN bool_or(flat) OVER (PARTITION BY id,step) THEN 0 ELSE units*c END AS equity,
          units>0 AND NOT coalesce(bool_or(flat) OVER (PARTITION BY id,step),true) AS held
   FROM series
 ), peaks AS (
   SELECT *,max(equity) OVER (PARTITION BY id ORDER BY t) AS peak FROM marks
 ), totals AS (
   SELECT id, count(*) AS samples,
          max(equity) FILTER (WHERE t=lo) AS start_value,
          max(equity) FILTER (WHERE t=hi) AS end_value,
          max(realized) FILTER (WHERE t=hi) - max(realized) FILTER (WHERE t=lo) AS profit,
          max(realized) FILTER (WHERE t=hi) AS lifetime_realized,
          max(fees)-min(fees) AS fee_range, max(exits)-min(exits) AS cycles,
          max(100*(peak-equity)/nullif(peak,0)) AS drawdown,
          count(*) FILTER (WHERE held AND t>lo) AS minutes
   FROM peaks GROUP BY id
 )
 SELECT w.strategy,w.id, CASE WHEN w.state IN ('Active','Paused') AND x.id IS NULL
                            THEN 'Missing candles' ELSE w.state END,
        to_timestamp(CASE WHEN w.lo<w.hi THEN w.lo END),to_timestamp(CASE WHEN w.lo<w.hi THEN w.hi END),round(x.start_value::numeric,2),
        round(x.end_value::numeric,2), round((100*(x.end_value-x.start_value)/nullif(x.start_value,0))::numeric,2),
        round(x.fee_range::numeric,2),round(x.profit::numeric,2),
        round((x.end_value-x.start_value-x.profit)::numeric,2),
        round((x.end_value-w.initial-x.lifetime_realized)::numeric,2),
        round(x.drawdown::numeric,2),x.minutes,
        round(100.0*x.minutes/nullif((w.hi-w.lo)/60,0),2),x.cycles
 FROM windows w LEFT JOIN totals x ON x.id=w.id AND x.samples=(w.hi-w.lo)/60+1
 ORDER BY w.strategy
$$;
