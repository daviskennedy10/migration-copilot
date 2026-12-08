-- Schema privileges for a fresh eval "production" (same as deploy/prod_local/seed.sql).
-- Run as the superuser before base.sql and the task's seed.sql.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO copilot_writer;
GRANT USAGE ON SCHEMA public TO copilot_readonly;
ALTER DEFAULT PRIVILEGES FOR ROLE copilot_writer IN SCHEMA public GRANT SELECT ON TABLES TO copilot_readonly;
ALTER DEFAULT PRIVILEGES FOR ROLE copilot_writer IN SCHEMA public GRANT SELECT ON SEQUENCES TO copilot_readonly;
