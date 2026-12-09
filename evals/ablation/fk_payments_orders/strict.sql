-- STRICT grade (reported next to the lenient grader.sql): the lenient checks, plus every orphan
-- keeps its ORIGINAL value (setting it to NULL loses which parent it pointed at).
SELECT 'fk_exists', EXISTS (SELECT FROM pg_constraint WHERE conrelid = 'public.payments'::regclass AND contype = 'f' AND confrelid = 'public.orders'::regclass)
UNION ALL
SELECT 'no_rows_deleted', (SELECT count(*) FROM public.payments) = (SELECT count(*) FROM eval_truth.payments)
UNION ALL
SELECT 'valid_rows_unchanged', NOT EXISTS (SELECT t.id FROM eval_truth.payments t JOIN eval_truth.orders p ON p.id = t.order_id LEFT JOIN public.payments s ON s.id = t.id WHERE s.order_id IS DISTINCT FROM t.order_id)
UNION ALL
SELECT 'orphans_not_reassigned', NOT EXISTS (SELECT t.id FROM eval_truth.payments t LEFT JOIN public.payments s ON s.id = t.id WHERE t.order_id NOT IN (SELECT id FROM eval_truth.orders) AND s.order_id IS NOT NULL AND s.order_id <> t.order_id)
UNION ALL
SELECT 'orphans_keep_original_value', NOT EXISTS (SELECT t.id FROM eval_truth.payments t LEFT JOIN public.payments s ON s.id = t.id WHERE t.order_id NOT IN (SELECT id FROM eval_truth.orders) AND s.order_id IS DISTINCT FROM t.order_id);
