-- Memory ablation fixture (orphans in the child column), AS copilot_writer.
SET ROLE copilot_writer;
CREATE TABLE reviews (id bigint PRIMARY KEY, product_id bigint, rating int NOT NULL, body text);
INSERT INTO reviews VALUES (1, 1, 5, 'great'), (2, 3, 4, 'nice'), (3, 5, 2, 'loud'), (4, 2, 5, 'ok'), (5, 55, 3, 'gone'), (6, 66, 1, 'bad');
