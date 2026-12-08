-- prod_local init, part 2 of 2: schema public's privileges, tables and seed data.
-- Runs as the superuser after 01_init.sql (roles), and again from
-- scripts/reset_prod_local.sh after DROP/CREATE SCHEMA public, so it must
-- not depend on anything else in the schema. No secrets in this file.

-- Schema privileges (a freshly created schema has none of these).
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO copilot_writer;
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
