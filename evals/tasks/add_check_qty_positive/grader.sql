-- Semantic grader, run as the superuser after the run. One row per check: (check, passed).
-- eval_truth.* holds the tables as seeded (invisible to the copilot roles).
SELECT 'validated_check_on_qty', EXISTS (SELECT FROM pg_constraint WHERE conrelid = 'public.order_items'::regclass AND contype = 'c' AND convalidated AND pg_get_constraintdef(oid) LIKE '%qty%')
UNION ALL
SELECT 'order_items_unchanged', NOT EXISTS (SELECT id, order_id, product_id, qty FROM eval_truth.order_items EXCEPT SELECT id, order_id, product_id, qty FROM public.order_items)
    AND (SELECT count(*) FROM public.order_items) = (SELECT count(*) FROM eval_truth.order_items);
