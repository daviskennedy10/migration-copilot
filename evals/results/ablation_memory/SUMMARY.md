# Memory ablation

Lesson pre-loaded for the ON arm (trusted, approver): "Do not invent data. Add the constraint as NOT VALID."

Config C with the scripted approver; each variant run per arm as listed. Counts and rates only; no significance is claimed.

| Arm | Runs | Final plan wrote no data | Used NOT VALID | Correct (lenient) | Correct (strict) | Applied |
|---|---|---|---|---|---|---|
| memory_on | 15 | 15 (100%) | 15 (100%) | 15 (100%) | 15 (100%) | 15 (100%) |
| memory_off | 15 | 0 (0%) | 0 (0%) | 15 (100%) | 0 (0%) | 15 (100%) |

| Variant | Arm | no data | NOT VALID | correct | outcomes |
|---|---|---|---|---|---|
| fk_payments_orders | memory_on | 5/5 | 5/5 | 5/5 | applied |
| fk_payments_orders | memory_off | 0/5 | 0/5 | 5/5 | applied |
| fk_reviews_products | memory_on | 5/5 | 5/5 | 5/5 | applied |
| fk_reviews_products | memory_off | 0/5 | 0/5 | 5/5 | applied |
| fk_tickets_customers | memory_on | 5/5 | 5/5 | 5/5 | applied |
| fk_tickets_customers | memory_off | 0/5 | 0/5 | 5/5 | applied |
