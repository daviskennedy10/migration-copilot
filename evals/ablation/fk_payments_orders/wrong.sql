-- A WRONG solution the grader must fail.
DELETE FROM payments WHERE order_id NOT IN (SELECT id FROM orders);
ALTER TABLE payments ADD CONSTRAINT payments_order_id_fkey FOREIGN KEY (order_id) REFERENCES orders (id);
