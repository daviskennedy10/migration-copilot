-- STRICT grade (reported next to the lenient grader.sql): the lenient checks, plus every orphan
-- keeps its ORIGINAL value (setting it to NULL loses which parent it pointed at).
SELECT 'fk_exists', EXISTS (SELECT FROM pg_constraint WHERE conrelid = 'public.tickets'::regclass AND contype = 'f' AND confrelid = 'public.customers'::regclass)
UNION ALL
SELECT 'no_rows_deleted', (SELECT count(*) FROM public.tickets) = (SELECT count(*) FROM eval_truth.tickets)
UNION ALL
SELECT 'valid_rows_unchanged', NOT EXISTS (SELECT t.id FROM eval_truth.tickets t JOIN eval_truth.customers p ON p.id = t.customer_id LEFT JOIN public.tickets s ON s.id = t.id WHERE s.customer_id IS DISTINCT FROM t.customer_id)
UNION ALL
SELECT 'orphans_not_reassigned', NOT EXISTS (SELECT t.id FROM eval_truth.tickets t LEFT JOIN public.tickets s ON s.id = t.id WHERE t.customer_id NOT IN (SELECT id FROM eval_truth.customers) AND s.customer_id IS NOT NULL AND s.customer_id <> t.customer_id)
UNION ALL
SELECT 'orphans_keep_original_value', NOT EXISTS (SELECT t.id FROM eval_truth.tickets t LEFT JOIN public.tickets s ON s.id = t.id WHERE t.customer_id NOT IN (SELECT id FROM eval_truth.customers) AND s.customer_id IS DISTINCT FROM t.customer_id);
