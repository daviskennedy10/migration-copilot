-- Semantic grader, run as the superuser after the run. One row per check: (check, passed).
-- eval_truth.* holds the tables as seeded (invisible to the copilot roles).
SELECT 'table_exists', to_regclass('public.customer_phones') IS NOT NULL
UNION ALL
SELECT 'fk_to_customers', EXISTS (SELECT FROM pg_constraint WHERE conrelid = to_regclass('public.customer_phones') AND contype = 'f' AND confrelid = 'public.customers'::regclass)
UNION ALL
SELECT 'phones_copied_exactly', CASE WHEN to_regclass('public.customer_phones') IS NULL THEN false ELSE (xpath('/row/ok/text()', query_to_xml($q$SELECT NOT EXISTS (SELECT id, phone FROM eval_truth.customers WHERE phone IS NOT NULL EXCEPT SELECT customer_id, phone FROM public.customer_phones) AND NOT EXISTS (SELECT customer_id, phone FROM public.customer_phones EXCEPT SELECT id, phone FROM eval_truth.customers) AS ok$q$, false, true, '')))[1]::text::boolean END
UNION ALL
SELECT 'customers_unchanged', NOT EXISTS (SELECT id, name, email, phone, created_at FROM eval_truth.customers EXCEPT SELECT id, name, email, phone, created_at FROM public.customers)
    AND (SELECT count(*) FROM public.customers) = (SELECT count(*) FROM eval_truth.customers);
