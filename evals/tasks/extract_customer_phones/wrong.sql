-- A WRONG solution the grader must fail: run AS copilot_writer by tests/test_eval_tasks.py to validate the grader. Never shown to the copilot.
CREATE TABLE customer_phones (customer_id bigint REFERENCES customers (id), phone text);
INSERT INTO customer_phones VALUES (1, '+1-555-0000');
