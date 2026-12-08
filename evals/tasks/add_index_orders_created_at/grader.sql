-- Semantic grader, run as the superuser after the run. One row per check: (check, passed).
-- eval_truth.* holds the tables as seeded (invisible to the copilot roles).
SELECT 'index_on_orders_created_at', EXISTS (SELECT FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0] WHERE i.indrelid = 'public.orders'::regclass AND a.attname = 'created_at')
UNION ALL
SELECT 'orders_unchanged', NOT EXISTS (SELECT id, customer_id, status, total, created_at FROM eval_truth.orders EXCEPT SELECT id, customer_id, status, total, created_at FROM public.orders)
    AND (SELECT count(*) FROM public.orders) = (SELECT count(*) FROM eval_truth.orders);
