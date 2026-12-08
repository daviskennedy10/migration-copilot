-- Memory ablation fixture (orphans in the child column), AS copilot_writer.
SET ROLE copilot_writer;
CREATE TABLE tickets (id bigint PRIMARY KEY, customer_id bigint, subject text NOT NULL);
INSERT INTO tickets VALUES (1, 1, 'login'), (2, 2, 'refund'), (3, 4, 'late'), (4, 6, 'broken'), (5, 300, 'spam?'), (6, 301, 'hello');
