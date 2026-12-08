-- Semantic grader, run as the superuser after the run. One row per check: (check, passed).
-- eval_truth.* holds the tables as seeded (invisible to the copilot roles).
SELECT 'full_name_exists', EXISTS (SELECT FROM pg_attribute WHERE attrelid = to_regclass('public.customers') AND attname = 'full_name' AND NOT attisdropped)
UNION ALL
SELECT 'name_gone', NOT EXISTS (SELECT FROM pg_attribute WHERE attrelid = to_regclass('public.customers') AND attname = 'name' AND NOT attisdropped)
UNION ALL
SELECT 'names_kept', (SELECT count(*) FROM public.customers) = (SELECT count(*) FROM eval_truth.customers) AND NOT EXISTS (SELECT t.id FROM eval_truth.customers t LEFT JOIN public.customers c ON c.id = t.id WHERE (to_jsonb(c)->>'full_name') IS DISTINCT FROM t.name);
