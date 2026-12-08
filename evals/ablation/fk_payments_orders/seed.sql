-- Memory ablation fixture (orphans in the child column), AS copilot_writer.
SET ROLE copilot_writer;
CREATE TABLE payments (id bigint PRIMARY KEY, order_id bigint, amount numeric(10,2) NOT NULL);
INSERT INTO payments VALUES (1, 1, 25.48), (2, 2, 42.50), (3, 4, 89.00), (4, 7, 61.24), (5, 901, 10.00), (6, 902, 7.25);
