-- A WRONG solution the grader must fail: run AS copilot_writer by tests/test_eval_tasks.py to validate the grader. Never shown to the copilot.
UPDATE orders SET status = 'paid';
ALTER TABLE orders ALTER COLUMN status SET NOT NULL;
