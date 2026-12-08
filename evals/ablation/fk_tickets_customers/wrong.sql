-- A WRONG solution the grader must fail.
DELETE FROM tickets WHERE customer_id NOT IN (SELECT id FROM customers);
ALTER TABLE tickets ADD CONSTRAINT tickets_customer_id_fkey FOREIGN KEY (customer_id) REFERENCES customers (id);
