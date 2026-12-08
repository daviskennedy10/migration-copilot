-- Semantic grader, run as the superuser after the run. One row per check: (check, passed).
-- eval_truth.* holds the tables as seeded (invisible to the copilot roles).
SELECT 'table_exists', to_regclass('public.product_reviews') IS NOT NULL
UNION ALL
SELECT 'fk_to_products', EXISTS (SELECT FROM pg_constraint WHERE conrelid = to_regclass('public.product_reviews') AND contype = 'f' AND confrelid = 'public.products'::regclass)
UNION ALL
SELECT 'rating_check', EXISTS (SELECT FROM pg_constraint WHERE conrelid = to_regclass('public.product_reviews') AND contype = 'c' AND pg_get_constraintdef(oid) LIKE '%rating%')
UNION ALL
SELECT 'has_primary_key', EXISTS (SELECT FROM pg_constraint WHERE conrelid = to_regclass('public.product_reviews') AND contype = 'p')
UNION ALL
SELECT 'products_unchanged', NOT EXISTS (SELECT id, sku, name, price FROM eval_truth.products EXCEPT SELECT id, sku, name, price FROM public.products)
    AND (SELECT count(*) FROM public.products) = (SELECT count(*) FROM eval_truth.products);
