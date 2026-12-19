#!/usr/bin/env bash
# Give the e2e backend an empty, migrated, seeded database with one owner.
# CI's e2e job runs it once before starting the backend; manage.ts runs it
# again before a retry of a test that needs a pristine workspace.
#
# IT ERASES the database DATABASE_URL names: it does nothing unless
# E2E_DISPOSABLE_DATABASE=1, and never touches a non-local host.
# Also needs FRIDAY_OWNER_PASSWORD (bootstrap_owner).
set -euo pipefail

if [ "${E2E_DISPOSABLE_DATABASE:-}" != "1" ]; then
  echo "reset-backend.sh: E2E_DISPOSABLE_DATABASE is not 1; nothing was erased." >&2
  exit 1
fi

cd "$(dirname "${BASH_SOURCE[0]}")/../../backend"

uv run python - <<'PY'
import os

import psycopg

with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as connection:
    if connection.info.host not in ("localhost", "127.0.0.1"):
        raise SystemExit(f"refusing to erase a database on {connection.info.host}")
    connection.execute("SET lock_timeout = '30s'")
    connection.execute("DROP SCHEMA public CASCADE")
    connection.execute("CREATE SCHEMA public")
PY
uv run python manage.py migrate -v 0
uv run python manage.py seed_ai_defaults
uv run python manage.py bootstrap_owner --email e2e@example.test --if-absent
