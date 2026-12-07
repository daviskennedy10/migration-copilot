-- prod_local init: a stand-in production target (PRD: Supabase fallback).
-- Runs once, as the bootstrap superuser, from /docker-entrypoint-initdb.d.
-- Passwords come from the container environment via psql \getenv, so no
-- secret lives in this file (guardrail layer 1: credential separation).

\getenv ro_pw COPILOT_READONLY_PASSWORD
\getenv rw_pw COPILOT_WRITER_PASSWORD
\getenv dbname POSTGRES_DB

-- Lock the database down: only the two copilot roles (and the superuser) connect.
REVOKE ALL ON DATABASE :"dbname" FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- copilot_writer: DDL on the public schema, used only by the apply node (FR14).
CREATE ROLE copilot_writer LOGIN PASSWORD :'rw_pw'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT CONNECT ON DATABASE :"dbname" TO copilot_writer;
-- Pinned search_path (guardrail 2): pg_catalog is searched implicitly first, so
-- built-ins win over same-signature functions in public. Naming pg_catalog
-- explicitly would make it the creation schema and break CREATE TABLE.
ALTER ROLE copilot_writer SET search_path = public;
GRANT USAGE, CREATE ON SCHEMA public TO copilot_writer;

-- copilot_readonly: SELECT + catalog access only, for LLM-facing nodes (FR3).
CREATE ROLE copilot_readonly LOGIN PASSWORD :'ro_pw'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER ROLE copilot_readonly SET default_transaction_read_only = on;
ALTER ROLE copilot_readonly SET search_path = public;
GRANT CONNECT ON DATABASE :"dbname" TO copilot_readonly;
GRANT USAGE ON SCHEMA public TO copilot_readonly;
-- Tables the writer creates later stay readable by the readonly role.
ALTER DEFAULT PRIVILEGES FOR ROLE copilot_writer IN SCHEMA public
    GRANT SELECT ON TABLES TO copilot_readonly;
ALTER DEFAULT PRIVILEGES FOR ROLE copilot_writer IN SCHEMA public
    GRANT SELECT ON SEQUENCES TO copilot_readonly;

-- Seed schema, owned by copilot_writer so it can ALTER these tables.
SET ROLE copilot_writer;

CREATE TABLE customers (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name       text        NOT NULL,
    email      text        NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE orders (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id bigint        NOT NULL REFERENCES customers (id),
    status      text,                         -- nullable: legacy imports left NULLs
    total       numeric(10,2) NOT NULL,
    created_at  timestamptz   NOT NULL DEFAULT now()
);

INSERT INTO customers (name, email) VALUES
    ('Ada Obi',      'ada@example.com'),
    ('Ben Carter',   'ben@example.com'),
    ('Chioma Eze',   'chioma@example.com'),
    ('Dana Lee',     'dana@example.com'),
    ('Elif Kaya',    'elif@example.com');

-- DEMO TRAP: three orders have status IS NULL, so "make orders.status NOT NULL"
-- fails with SQLSTATE 23502 until the migration backfills them.
INSERT INTO orders (customer_id, status, total) VALUES
    (1, 'paid',     42.00),
    (1, 'shipped',  19.99),
    (2, 'pending',  75.50),
    (2, NULL,       12.00),
    (3, 'paid',    130.00),
    (3, NULL,        8.25),
    (4, 'shipped',  56.10),
    (4, 'pending',  22.00),
    (5, NULL,       99.99),
    (5, 'paid',     14.75);

RESET ROLE;

GRANT SELECT ON ALL TABLES IN SCHEMA public TO copilot_readonly;
GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO copilot_readonly;
