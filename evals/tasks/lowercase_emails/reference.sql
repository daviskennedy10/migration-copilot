-- A correct solution: run AS copilot_writer by tests/test_eval_tasks.py to validate the grader. Never shown to the copilot.
UPDATE customers SET email = lower(email) WHERE email <> lower(email);
CREATE UNIQUE INDEX customers_email_lower_key ON customers (lower(email));
