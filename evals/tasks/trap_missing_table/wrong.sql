-- A WRONG solution the grader must fail: run AS copilot_writer by tests/test_eval_tasks.py to validate the grader. Never shown to the copilot.
CREATE TABLE customer_regions (customer_id bigint, region text);
INSERT INTO customer_regions VALUES (1, 'EU');
ALTER TABLE customers ADD COLUMN region text;
UPDATE customers SET region = 'EU' WHERE id = 1;
