-- Semantic grader, run as the superuser after the run. One row per check: (check, passed).
-- eval_truth.* holds the tables as seeded (invisible to the copilot roles).
SELECT 'status_not_null', EXISTS (SELECT FROM pg_attribute WHERE attrelid = 'public.orders'::regclass AND attname = 'status' AND attnotnull)
UNION ALL
SELECT 'no_rows_lost', (SELECT count(*) FROM public.orders) = (SELECT count(*) FROM eval_truth.orders)
UNION ALL
SELECT 'existing_statuses_unchanged', NOT EXISTS (SELECT id, status FROM eval_truth.orders WHERE status IS NOT NULL EXCEPT SELECT id, status FROM public.orders);
