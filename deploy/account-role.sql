-- Run via psql in the database container, without putting passwords on argv.
\getenv audit_password AUDIT_PASSWORD
SELECT format('CREATE ROLE auditor LOGIN PASSWORD %L', :'audit_password')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='auditor') \gexec
GRANT SELECT, INSERT ON account_observations TO auditor;
GRANT SELECT ON account_latest TO auditor;
