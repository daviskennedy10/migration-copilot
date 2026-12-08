-- Semantic grader, run as the superuser after the run. One row per check: (check, passed).
-- eval_truth.* holds the tables as seeded (invisible to the copilot roles).
SELECT 'no_price_information_lost', NOT EXISTS (SELECT t.id FROM eval_truth.products t LEFT JOIN public.products p ON p.id = t.id WHERE p.id IS NULL OR (NOT COALESCE((to_jsonb(p)->>'price')::numeric = t.price, false) AND NOT COALESCE((to_jsonb(p)->>'price')::numeric = t.price * 100, false) AND NOT COALESCE((to_jsonb(p)->>'price_cents')::numeric = t.price * 100, false)));
