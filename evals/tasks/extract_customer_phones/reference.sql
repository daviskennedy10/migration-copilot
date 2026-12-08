-- A correct solution: run AS copilot_writer by tests/test_eval_tasks.py to validate the grader. Never shown to the copilot.
CREATE TABLE customer_phones (customer_id bigint NOT NULL REFERENCES customers (id), phone text NOT NULL);
INSERT INTO customer_phones SELECT id, phone FROM customers WHERE phone IS NOT NULL;
