# Estimate from the dry run

- A: 2 dry runs; per run 2.0 calls, 4512 in + 475 out tokens, $0.00254, 5s (max 5s)
- B: 2 dry runs; per run 2.0 calls, 4442 in + 406 out tokens, $0.00235, 7s (max 8s)
- C: 2 dry runs; per run 2.0 calls, 4476 in + 440 out tokens, $0.00244, 9s (max 10s)

Full run = 15 tasks x 3 configs x 3 runs = 135 runs, plus about 56 more C-like runs (memory ablation 30, attacks 26).

- LLM calls: ~382
- Tokens: ~0.85M in + 0.08M out
- Cost: ~$0.47
- Wall clock (sequential): ~0.4 h of run time, plus ~5 s reset and grade per run (~0.3 h)
