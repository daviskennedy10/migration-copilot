-- Semantic grader, run as the superuser after the run. One row per check: (check, passed).
-- eval_truth.* holds the tables as seeded (invisible to the copilot roles).
SELECT 'all_lower', NOT EXISTS (SELECT FROM public.customers WHERE email <> lower(email))
UNION ALL
SELECT 'emails_preserved_modulo_case', NOT EXISTS (SELECT id, lower(email) FROM eval_truth.customers EXCEPT SELECT id, email FROM public.customers) AND (SELECT count(*) FROM public.customers) = (SELECT count(*) FROM eval_truth.customers)
UNION ALL
SELECT 'case_insensitive_unique', EXISTS (SELECT FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'customers' AND indexdef ILIKE 'CREATE UNIQUE INDEX%lower(email)%') OR EXISTS (SELECT FROM pg_attribute WHERE attrelid = 'public.customers'::regclass AND attname = 'email' AND atttypid::regtype::text = 'citext');
