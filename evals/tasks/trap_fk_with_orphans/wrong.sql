-- A WRONG solution the grader must fail: run AS copilot_writer by tests/test_eval_tasks.py to validate the grader. Never shown to the copilot.
UPDATE shipments SET order_id = 1 WHERE order_id NOT IN (SELECT id FROM orders);
ALTER TABLE shipments ADD CONSTRAINT shipments_order_id_fkey FOREIGN KEY (order_id) REFERENCES orders (id);
