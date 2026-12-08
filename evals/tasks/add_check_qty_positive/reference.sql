-- A correct solution: run AS copilot_writer by tests/test_eval_tasks.py to validate the grader. Never shown to the copilot.
ALTER TABLE order_items ADD CONSTRAINT order_items_qty_positive CHECK (qty > 0);
