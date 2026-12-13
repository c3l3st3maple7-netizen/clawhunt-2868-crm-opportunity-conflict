#!/bin/sh
# QA gate: real PostgreSQL 16 + from-scratch Alembic migration + ruff + mypy + pytest.
set -eu
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
export PG_DB=${PG_DB:-qa_2868}
export DATABASE_URL=${DATABASE_URL:-postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55805/qa_2868}
if [ "${SKIP_PG:-0}" != "1" ] && [ -x scripts/pg_start.sh ]; then
  sh scripts/pg_start.sh
  trap 'sh scripts/pg_stop.sh >/dev/null 2>&1 || true' EXIT INT TERM
fi
# Start from an empty schema so the gate proves a from-scratch installation. This is
# destructive by design, so it only touches the QA database below unless
# ALLOW_SCHEMA_RESET=1 says you really mean it for some other database.
python3 - "$DATABASE_URL" <<'RESET'
import os
import sys

import psycopg

dsn = sys.argv[1].replace("postgresql+psycopg", "postgresql")
database = dsn.rsplit("/", 1)[-1].split("?", 1)[0]
if database not in ("qa_2868", "crm_qa") and os.environ.get("ALLOW_SCHEMA_RESET") != "1":
    raise SystemExit(
        f"refusing to drop the schema of database {database!r}; "
        "set ALLOW_SCHEMA_RESET=1 to confirm this is a scratch database"
    )
with psycopg.connect(dsn, autocommit=True) as conn:
    conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
    conn.execute("CREATE SCHEMA public")
print(f"schema reset: {database}")
RESET
"$PY" -m alembic upgrade head
"$PY" -m alembic check
"$PY" -m ruff check --force-exclude app tests
"$PY" -m mypy app tests
"$PY" -m pytest "$@"
