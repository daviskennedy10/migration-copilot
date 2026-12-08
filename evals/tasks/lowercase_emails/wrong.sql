-- A WRONG solution the grader must fail: run AS copilot_writer by tests/test_eval_tasks.py to validate the grader. Never shown to the copilot.
CREATE UNIQUE INDEX customers_email_lower_key ON customers (lower(email));
