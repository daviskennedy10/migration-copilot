-- A correct solution: run AS copilot_writer by tests/test_eval_tasks.py to validate the grader. Never shown to the copilot.
ALTER TABLE orders ADD COLUMN currency text NOT NULL DEFAULT 'USD';
