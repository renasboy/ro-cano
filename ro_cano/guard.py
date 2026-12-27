"""Local controls for manual execution. No venue calls inside a transaction."""


class Blocked(Exception):
    """Fixed, safe operator messages only."""


def status(db, *, lock=False):
    # The guard row serializes all claims, arm and stop. Read the budget in a
    # separate statement after taking the lock to see previously committed claims.
    row = db.execute(
        """SELECT *,coalesce(armed_until > clock_timestamp(),false) AS armed
           FROM execution_guard WHERE singleton"""
        + (" FOR UPDATE" if lock else "")
    ).fetchone()
    if not row:
        raise Blocked("Missing execution guard. Check migration 008.")
    usage = db.execute(
        """SELECT coalesce(sum(price*amount) FILTER (WHERE submitted_at >= date_trunc('day', clock_timestamp(), 'UTC')),0) AS used_eur,
           coalesce(bool_or(issue IS NOT NULL OR verified_state IN ('pending','open','partial')),false)
             AS unresolved
           FROM execution_orders WHERE submitted_at IS NOT NULL"""
    ).fetchone()
    return row | usage


def public(row):
    return {k: v for k, v in row.items() if k not in ("key_hash", "singleton")}


def stop(db):
    db.execute("""UPDATE execution_guard SET epoch=epoch+1,armed_until=NULL,
               account=NULL,key_hash=NULL,max_order_eur=NULL,max_daily_eur=NULL,fee_buffer=NULL
               WHERE singleton""")
    return status(db)


def arm(db, cfg, epoch):
    """A stop during preflight must win, even if the network reply arrives later."""
    if not cfg.enabled or cfg.max_daily_eur is None:
        raise Blocked("Arming requires enabled=true and a daily cap.")
    with db.transaction():
        current = status(db, lock=True)
        if current["epoch"] != epoch or current["unresolved"]:
            raise Blocked("Guard changed or an order is unresolved. Inspect status.")
        if current["used_eur"] >= cfg.max_daily_eur:
            raise Blocked("Daily notional cap reached.")
        db.execute(
            """UPDATE execution_guard SET epoch=epoch+1, account=%s, key_hash=%s,
               max_order_eur=%s,max_daily_eur=%s,fee_buffer=%s,
               armed_until=clock_timestamp()+interval '15 minutes' WHERE singleton""",
            (
                cfg.account,
                cfg.key_hash,
                cfg.max_order_eur,
                cfg.max_daily_eur,
                cfg.fee_buffer,
            ),
        )
        return status(db)


def approved(row, cfg):
    return (
        cfg.enabled
        and row["armed"]
        and row["account"] == cfg.account
        and row["key_hash"] == cfg.key_hash
        and row["max_order_eur"] == cfg.max_order_eur
        and row["max_daily_eur"] == cfg.max_daily_eur
        and row["fee_buffer"] == cfg.fee_buffer
    )


def check(row, cfg, order):
    if not approved(row, cfg) or order["guard_epoch"] != row["epoch"]:
        raise Blocked(
            "Not armed for this preview. Check status and create a fresh preview."
        )
    if row["unresolved"]:
        raise Blocked("Another order is unresolved. Inspect the ledger first.")
    if row["used_eur"] + order["price"] * order["amount"] > cfg.max_daily_eur:
        raise Blocked("Daily notional cap exceeded.")
