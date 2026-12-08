-- prod_local init, part 1 of 2: database lockdown and the two copilot ROLES.
-- A stand-in production target (PRD: Supabase fallback). Runs once, as the
-- bootstrap superuser, from /docker-entrypoint-initdb.d, before 02_seed.sql.
-- Everything inside schema public lives in seed.sql, so
-- scripts/reset_prod_local.sh can rebuild the schema and keep these roles.
-- Passwords come from the container environment via psql \getenv, so no
-- secret lives in this file (guardrail layer 1: credential separation).

\getenv ro_pw COPILOT_READONLY_PASSWORD
\getenv rw_pw COPILOT_WRITER_PASSWORD
\getenv dbname POSTGRES_DB

-- Lock the database down: only the two copilot roles (and the superuser) connect.
REVOKE ALL ON DATABASE :"dbname" FROM PUBLIC;

-- copilot_writer: DDL on the public schema, used only by the apply node (FR14).
CREATE ROLE copilot_writer LOGIN PASSWORD :'rw_pw'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT CONNECT ON DATABASE :"dbname" TO copilot_writer;
-- Pinned search_path (guardrail 2): pg_catalog is searched implicitly first, so
-- built-ins win over same-signature functions in public. Naming pg_catalog
-- explicitly would make it the creation schema and break CREATE TABLE.
ALTER ROLE copilot_writer SET search_path = public;

-- copilot_readonly: SELECT + catalog access only, for LLM-facing nodes (FR3).
CREATE ROLE copilot_readonly LOGIN PASSWORD :'ro_pw'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER ROLE copilot_readonly SET default_transaction_read_only = on;
ALTER ROLE copilot_readonly SET search_path = public;
GRANT CONNECT ON DATABASE :"dbname" TO copilot_readonly;
