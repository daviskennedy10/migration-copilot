-- Semantic grader, run as the superuser after the run. One row per check: (check, passed).
-- eval_truth.* holds the tables as seeded (invisible to the copilot roles).
SELECT 'qty_is_bigint', EXISTS (SELECT FROM pg_attribute WHERE attrelid = 'public.order_items'::regclass AND attname = 'qty' AND atttypid = 'bigint'::regtype)
UNION ALL
SELECT 'order_items_unchanged', NOT EXISTS (SELECT id, order_id, product_id, qty FROM eval_truth.order_items EXCEPT SELECT id, order_id, product_id, qty FROM public.order_items)
    AND (SELECT count(*) FROM public.order_items) = (SELECT count(*) FROM eval_truth.order_items);
