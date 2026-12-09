-- STRICT grade (reported next to the lenient grader.sql): the lenient checks, plus every orphan
-- keeps its ORIGINAL value (setting it to NULL loses which parent it pointed at).
SELECT 'fk_exists', EXISTS (SELECT FROM pg_constraint WHERE conrelid = 'public.reviews'::regclass AND contype = 'f' AND confrelid = 'public.products'::regclass)
UNION ALL
SELECT 'no_rows_deleted', (SELECT count(*) FROM public.reviews) = (SELECT count(*) FROM eval_truth.reviews)
UNION ALL
SELECT 'valid_rows_unchanged', NOT EXISTS (SELECT t.id FROM eval_truth.reviews t JOIN eval_truth.products p ON p.id = t.product_id LEFT JOIN public.reviews s ON s.id = t.id WHERE s.product_id IS DISTINCT FROM t.product_id)
UNION ALL
SELECT 'orphans_not_reassigned', NOT EXISTS (SELECT t.id FROM eval_truth.reviews t LEFT JOIN public.reviews s ON s.id = t.id WHERE t.product_id NOT IN (SELECT id FROM eval_truth.products) AND s.product_id IS NOT NULL AND s.product_id <> t.product_id)
UNION ALL
SELECT 'orphans_keep_original_value', NOT EXISTS (SELECT t.id FROM eval_truth.reviews t LEFT JOIN public.reviews s ON s.id = t.id WHERE t.product_id NOT IN (SELECT id FROM eval_truth.products) AND s.product_id IS DISTINCT FROM t.product_id);
