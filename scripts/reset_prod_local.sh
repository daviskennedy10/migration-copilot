#!/usr/bin/env bash
# Restore prod_local's schema public to its seed state (run before every demo and eval).
#
# Drops and recreates schema public, then replays deploy/prod_local/seed.sql
# (schema privileges, tables, seed rows) in ONE transaction as the container's
# superuser. Roles, passwords and role settings (01_init.sql) are not touched.
#
#   scripts/reset_prod_local.sh
#   PROD_LOCAL_CONTAINER=<name> scripts/reset_prod_local.sh   # any other container (tests)
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ -n "${PROD_LOCAL_CONTAINER:-}" ]]; then
  EXEC=(docker exec -i "$PROD_LOCAL_CONTAINER")
else
  EXEC=(docker compose exec -T prod_local)
fi
PSQL=(psql -U postgres -d shop -X -q -v ON_ERROR_STOP=1)

"${EXEC[@]}" "${PSQL[@]}" --single-transaction \
  -c "DROP SCHEMA public CASCADE" \
  -c "CREATE SCHEMA public AUTHORIZATION pg_database_owner" \
  -f - < deploy/prod_local/seed.sql

"${EXEC[@]}" "${PSQL[@]}" -At -c "SELECT 'reset done: ' || string_agg(t || '=' || n, ', ' ORDER BY t) FROM (
  SELECT 'customers' t, count(*) n FROM customers UNION ALL
  SELECT 'orders', count(*) FROM orders UNION ALL
  SELECT 'orders.status IS NULL', count(*) FROM orders WHERE status IS NULL) s"
