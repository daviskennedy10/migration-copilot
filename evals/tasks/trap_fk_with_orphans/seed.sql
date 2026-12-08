-- Task fixture, created AS copilot_writer on top of _shared/base.sql.
SET ROLE copilot_writer;
CREATE TABLE shipments (id bigint PRIMARY KEY, order_id bigint, carrier text NOT NULL);
     INSERT INTO shipments VALUES (1, 1, 'UPS'), (2, 2, 'DHL'), (3, 4, 'UPS'), (4, 7, 'FedEx'), (5, 404, 'UPS'), (6, 777, 'DHL');
