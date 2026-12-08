-- Task fixture, created AS copilot_writer on top of _shared/base.sql.
SET ROLE copilot_writer;
UPDATE customers SET email = 'Ben@Example.com' WHERE id = 2;
UPDATE customers SET email = 'DANA@example.com' WHERE id = 4;
