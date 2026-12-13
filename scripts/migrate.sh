#!/bin/sh
# Forward-only schema application (the same command the deploy job runs).
set -eu
cd "$(dirname "$0")/.."
export DATABASE_URL=${DATABASE_URL:-postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55805/qa_2868}
python3 -m alembic upgrade head
python3 -m alembic current
