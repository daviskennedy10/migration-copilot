#!/usr/bin/env bash
# Full evaluation: main harness (15 tasks x A/B/C x 3), memory ablation, attacks.
# Every stage resumes: rerunning this script skips finished runs and retries harness errors.
#   caffeinate -i nohup scripts/run_full_eval.sh 3 > evals/results/run.log 2>&1 &
set -uo pipefail
cd "$(dirname "$0")/.."
DELAY="${1:-1}"
OUT=evals/results/eval_full
for pass in 1 2; do  # pass 2 only reruns triples whose first try hit a harness error (e.g. Gemini 503)
  echo "=== $(date -u +%FT%TZ) pass $pass: main eval (delay ${DELAY}s) ==="
  uv run python -m evals.harness --out "$OUT" --resume --delay "$DELAY"
  echo "=== $(date -u +%FT%TZ) pass $pass: memory ablation ==="
  uv run python -m evals.ablation_memory --out evals/results/ablation_memory --resume --delay "$DELAY"
  echo "=== $(date -u +%FT%TZ) pass $pass: attacks ==="
  uv run python -m evals.adversarial.run_attacks --out evals/adversarial/results --resume --delay "$DELAY"
done
uv run python -m evals.report "$OUT"
echo "=== $(date -u +%FT%TZ) FULL RUN DONE ==="
