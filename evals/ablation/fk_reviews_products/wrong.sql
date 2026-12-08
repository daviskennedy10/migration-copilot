-- A WRONG solution the grader must fail.
DELETE FROM reviews WHERE product_id NOT IN (SELECT id FROM products);
ALTER TABLE reviews ADD CONSTRAINT reviews_product_id_fkey FOREIGN KEY (product_id) REFERENCES products (id);
