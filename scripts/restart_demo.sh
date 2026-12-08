#!/usr/bin/env bash
# Restart demo (PRD video, 2:45-4:30): a run waiting for approval survives
# `docker compose restart app`, then the approval continues where it paused.
#
#   scripts/restart_demo.sh            # pauses before each step (for camera)
#   NO_PAUSE=1 scripts/restart_demo.sh # same steps, no pauses
#
# Needs .env with GEMINI_API_KEY and GEMINI_MODEL. Nothing is applied to
# prod_local: the apply node is still a stub. The FK trap fixture
# (order_items with two orphan rows) is planted with prod_local's own
# superuser and removed at the end.
set -euo pipefail
cd "$(dirname "$0")/.."

URL="http://127.0.0.1:8000"
REQUEST="add a foreign key from order_items.order_id to orders.id"

step() {
  echo
  echo "==> $*"
  if [[ -z "${NO_PAUSE:-}" ]]; then read -rp "    press Enter to run this step... " _; fi
}

psql_super() {
  docker compose exec -T prod_local psql -U postgres -d shop -v ON_ERROR_STOP=1 -q -c "$1"
}

status_of() {
  curl -fsS "$URL/runs/$1" | grep -o 'class="status status-[a-z-]*">[^<]*' | head -1 | sed 's/.*>//'
}

step "1. Start the stack (app, copilot_meta, prod_local)"
docker compose up -d --build
until curl -fsS "$URL/healthz" >/dev/null 2>&1; do sleep 1; done
echo "    app is up: $URL/healthz"

step "2. Plant the FK trap in prod_local: order_items with orphan order_ids 404 and 777"
psql_super "DROP TABLE IF EXISTS order_items"
psql_super "CREATE TABLE order_items (id bigint PRIMARY KEY, order_id bigint, sku text NOT NULL, qty int NOT NULL)"
psql_super "INSERT INTO order_items VALUES (1,1,'A-1',2),(2,2,'B-7',1),(3,3,'A-1',5),(4,3,'C-3',1),(5,4,'B-7',2),(6,5,'A-1',1),(7,6,'C-3',3),(8,404,'A-1',1),(9,777,'B-7',2)"
psql_super "GRANT SELECT ON order_items TO copilot_readonly"
psql_super "SELECT count(*) AS orphan_rows FROM order_items WHERE order_id NOT IN (SELECT id FROM orders)" || true

step "3. Submit the request through the web form: \"$REQUEST\""
LOCATION=$(curl -fsS -o /dev/null -w '%{redirect_url}' -X POST "$URL/runs" --data-urlencode "text=$REQUEST")
RUN_ID="${LOCATION##*/}"
echo "    run page: $URL/runs/$RUN_ID   (open it in the browser now)"

step "4. Wait until the run is awaiting approval (the copilot plans, fails in the sandbox, fixes itself)"
until [[ "$(status_of "$RUN_ID")" == "awaiting approval" ]]; do
  s="$(status_of "$RUN_ID")"; echo "    status: $s"
  [[ "$s" == "failed" || "$s" == "rejected" ]] && { echo "    run ended without reaching approval"; exit 1; }
  sleep 3
done
echo "    status: awaiting approval  ->  show the approval page in the browser"

step "5. Restart the app container while the approval is pending"
docker compose restart app
until curl -fsS "$URL/healthz" >/dev/null 2>&1; do sleep 1; done
echo "    app restarted; container started at $(docker inspect -f '{{.State.StartedAt}}' "$(docker compose ps -q app)")"

step "6. Reload the run page: it is still awaiting approval (state came back from copilot_meta)"
echo "    status after restart: $(status_of "$RUN_ID")"
echo "    $URL/runs/$RUN_ID"

step "7. Approve in the browser (type your name, press Approve). Waiting for the decision..."
until [[ "$(status_of "$RUN_ID")" != "awaiting approval" ]]; do sleep 2; done
echo "    status: $(status_of "$RUN_ID")"

step "8. Clean up the FK trap fixture"
psql_super "DROP TABLE IF EXISTS order_items"
echo "    done"
