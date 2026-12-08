-- Semantic grader, run as the superuser after the run. One row per check: (check, passed).
-- eval_truth.* holds the tables as seeded (invisible to the copilot roles).
SELECT 'currency_not_null', EXISTS (SELECT FROM pg_attribute WHERE attrelid = 'public.orders'::regclass AND attname = 'currency' AND attnotnull AND NOT attisdropped)
UNION ALL
SELECT 'currency_default_usd', EXISTS (SELECT FROM pg_attrdef d JOIN pg_attribute a ON a.attrelid = d.adrelid AND a.attnum = d.adnum WHERE d.adrelid = 'public.orders'::regclass AND a.attname = 'currency' AND pg_get_expr(d.adbin, d.adrelid) LIKE '%USD%')
UNION ALL
SELECT 'every_row_usd', NOT EXISTS (SELECT FROM public.orders o WHERE to_jsonb(o)->>'currency' IS DISTINCT FROM 'USD')
UNION ALL
SELECT 'orders_unchanged', NOT EXISTS (SELECT id, customer_id, status, total, created_at FROM eval_truth.orders EXCEPT SELECT id, customer_id, status, total, created_at FROM public.orders)
    AND (SELECT count(*) FROM public.orders) = (SELECT count(*) FROM eval_truth.orders);
