-- Identical query on the exported source snapshot and the disposable restore.
SELECT * FROM (VALUES
 ('account_observations', (SELECT count(*) FROM account_observations)),
 ('candles', (SELECT count(*) FROM candles)),
 ('decisions', (SELECT count(*) FROM decisions)),
 ('execution_guard', (SELECT count(*) FROM execution_guard)),
 ('execution_orders', (SELECT count(*) FROM execution_orders)),
 ('paper_orders', (SELECT count(*) FROM paper_orders)),
 ('rehearsal_fills', (SELECT count(*) FROM rehearsal_fills)),
 ('rehearsal_orders', (SELECT count(*) FROM rehearsal_orders)),
 ('rehearsal_receipts', (SELECT count(*) FROM rehearsal_receipts)),
 ('reports', (SELECT count(*) FROM reports)),
 ('schema_versions', (SELECT count(*) FROM schema_versions)),
 ('sessions', (SELECT count(*) FROM sessions))
) AS counts(name, rows) ORDER BY name;
