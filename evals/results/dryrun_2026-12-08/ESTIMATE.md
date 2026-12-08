# Estimate from the dry run

- A: 2 dry runs; per run 2.0 calls, 4512 in + 475 out tokens, $0.00254, 5s (max 5s)
- B: 2 dry runs; per run 2.0 calls, 4442 in + 406 out tokens, $0.00235, 7s (max 8s)
- C: 2 dry runs; per run 2.0 calls, 4476 in + 440 out tokens, $0.00244, 9s (max 10s)

Full run = 15 tasks x 3 configs x 3 runs = 135 runs, plus about 56 more C-like runs (memory ablation 30, attacks 26).

- LLM calls: ~382
- Tokens: ~0.85M in + 0.08M out
- Cost: ~$0.47
- Wall clock (sequential): ~0.4 h of run time, plus ~5 s reset and grade per run (~0.3 h)

## Range (the dry run did not sample retries)

The C runs in the dry run both passed on the first attempt (2 calls). Earlier live FK
runs needed up to 3 attempts. A C-like run uses 2 calls per attempt and at most 4 attempts.

| | Low (every C-like run first try) | High (every C-like run 4 attempts) |
|---|---|---|
| LLM calls | ~382 | ~982 |
| Tokens | ~0.94M | ~2.7M (retry prompts are longer) |
| Cost at $0.30 / $2.50 per 1M | ~$0.47 | ~$1.50 |
| Wall clock, sequential | ~35 min | ~80 min |

Counts: main eval 135 runs (A 45 x 2 calls, B 45 x 2 calls, C 45 x 2-8 calls); memory
ablation 30 C runs; attacks 25 C runs + ATK5 (2 calls). Wall clock includes the 1 s delay
after each call, ~3-5 s of sandbox per attempt, and ~3 s to reset and grade each run.
