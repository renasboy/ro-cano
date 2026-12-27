\getenv execution_password EXECUTION_PASSWORD
SELECT format('CREATE ROLE trader LOGIN PASSWORD %L', :'execution_password')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='trader') \gexec
GRANT SELECT, INSERT (client_id,account,key_hash,side,price,amount,fee_buffer)
 ON execution_orders TO trader;
GRANT UPDATE (submitted_at,remote_id,verified_state,filled,issue,cancel_requested_at,revision,updated_at)
 ON execution_orders TO trader;
GRANT SELECT, UPDATE (epoch,armed_until,account,key_hash,max_order_eur,max_daily_eur,fee_buffer)
 ON execution_guard TO trader;
GRANT INSERT (guard_epoch,balance_snapshot) ON execution_orders TO trader;
