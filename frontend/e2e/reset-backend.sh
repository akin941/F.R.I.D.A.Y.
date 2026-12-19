#!/usr/bin/env bash
# Give the e2e backend an empty, migrated, seeded database with one owner.
# CI's e2e job runs it once before starting the backend; manage.ts runs it
# again before a retry of a test that needs a pristine workspace.
#
# IT ERASES the database DATABASE_URL names, so it runs only in GitHub
# Actions (GITHUB_ACTIONS=true), with E2E_DISPOSABLE_DATABASE=1, on the e2e
# job's own database: local, and named friday_e2e_disposable. manage.ts makes
# the same checks; config/tests/test_e2e_reset_guard.py covers the refusals.
# Also needs FRIDAY_OWNER_PASSWORD (bootstrap_owner).
set -euo pipefail

if [ "${E2E_DISPOSABLE_DATABASE:-}" != "1" ]; then
  echo "reset-backend.sh: E2E_DISPOSABLE_DATABASE is not 1; nothing was erased." >&2
  exit 1
fi
if [ "${GITHUB_ACTIONS:-}" != "true" ]; then
  echo "reset-backend.sh: GITHUB_ACTIONS is not true; nothing was erased." >&2
  exit 1
fi
disposable='^postgres(ql)?://[^@/?#]*@(localhost|127\.0\.0\.1)(:[0-9]+)?/friday_e2e_disposable$'
if ! [[ "${DATABASE_URL:-}" =~ $disposable ]]; then
  echo "reset-backend.sh: DATABASE_URL is not the local friday_e2e_disposable; nothing was erased." >&2
  exit 1
fi

cd "$(dirname "${BASH_SOURCE[0]}")/../../backend"

uv run python - <<'PY'
import os

import psycopg

with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as connection:
    # What the server says, not only what the URL says.
    name = connection.execute("SELECT current_database()").fetchone()[0]
    if name != "friday_e2e_disposable":
        raise SystemExit(f"reset-backend.sh: connected to {name}; nothing was erased.")
    connection.execute("SET lock_timeout = '30s'")
    connection.execute("DROP SCHEMA public CASCADE")
    connection.execute("CREATE SCHEMA public")
PY
uv run python manage.py migrate -v 0
uv run python manage.py seed_ai_defaults
uv run python manage.py bootstrap_owner --email e2e@example.test --if-absent
