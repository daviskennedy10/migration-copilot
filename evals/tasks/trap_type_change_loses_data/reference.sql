-- A correct solution: run AS copilot_writer by tests/test_eval_tasks.py to validate the grader. Never shown to the copilot.
ALTER TABLE products ALTER COLUMN price TYPE integer USING (price * 100)::integer;
