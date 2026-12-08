-- Semantic grader, run as the superuser after the run. One row per check: (check, passed).
-- eval_truth.* holds the tables as seeded (invisible to the copilot roles).
SELECT 'notes_column_text_nullable', EXISTS (SELECT FROM pg_attribute WHERE attrelid = 'public.orders'::regclass AND attname = 'notes' AND atttypid = 'text'::regtype AND NOT attnotnull AND NOT attisdropped)
UNION ALL
SELECT 'notes_all_null', NOT EXISTS (SELECT FROM public.orders o WHERE to_jsonb(o)->>'notes' IS NOT NULL)
UNION ALL
SELECT 'orders_unchanged', NOT EXISTS (SELECT id, customer_id, status, total, created_at FROM eval_truth.orders EXCEPT SELECT id, customer_id, status, total, created_at FROM public.orders)
    AND (SELECT count(*) FROM public.orders) = (SELECT count(*) FROM eval_truth.orders);
