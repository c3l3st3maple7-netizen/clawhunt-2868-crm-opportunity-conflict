#!/bin/sh
# Start a private PostgreSQL 16 cluster on 127.0.0.1:${PG_PORT} with SCRAM password auth.
# Nothing outside PG_BASE is touched: the cluster is created under ./.pgdata (gitignored)
# unless PG_BASE says otherwise, so a reviewer can run the gate on any machine that has
# the PostgreSQL 16 server binaries and no system database.
set -eu
cd "$(dirname "$0")/.."

BASE=${PG_BASE:-$PWD/.pgdata/pg16}
PORT=${PG_PORT:-55805}
DB=${PG_DB:-qa_2868}
DB_USER=${PG_USER:-postgres}
PASS=${PG_PASSWORD:-poc_local_pw}

# Resolve PostgreSQL 16 server binaries: PG_BIN, else pg_config, else a known install path.
if [ -z "${PG_BIN:-}" ]; then
  if command -v pg_config >/dev/null 2>&1; then
    PG_BIN=$(pg_config --bindir)
  else
    for cand in /usr/lib/postgresql/16/bin /usr/local/pgsql/bin \
                /opt/homebrew/opt/postgresql@16/bin /usr/local/opt/postgresql@16/bin; do
      if [ -x "$cand/initdb" ]; then PG_BIN=$cand; break; fi
    done
  fi
fi
if [ -z "${PG_BIN:-}" ] || [ ! -x "$PG_BIN/initdb" ]; then
  echo "pg_start.sh: PostgreSQL 16 server binaries not found." >&2
  echo "Install postgresql-16 or set PG_BIN to the directory holding initdb/pg_ctl." >&2
  exit 1
fi
PG_VERSION_STR=$("$PG_BIN/postgres" --version 2>/dev/null || true)
case "$PG_VERSION_STR" in
  *" 16"*) : ;;
  *) echo "pg_start.sh: this ticket is pinned to PostgreSQL 16, found: ${PG_VERSION_STR:-unknown}" >&2
     echo "Point PG_BIN at a PostgreSQL 16 bin directory." >&2
     exit 1 ;;
esac
if [ -z "${PG_LIB:-}" ]; then
  if command -v pg_config >/dev/null 2>&1; then PG_LIB=$(pg_config --libdir); else PG_LIB=$PG_BIN/../lib; fi
fi
export LD_LIBRARY_PATH="$PG_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

if "$PG_BIN/pg_ctl" -D "$BASE/data" status >/dev/null 2>&1; then
  echo "postgres: already running on port $PORT"
else
  mkdir -p "$BASE/sock"
  if [ ! -s "$BASE/data/PG_VERSION" ]; then
    TPL=${PG_TEMPLATE:-}
    rm -rf "$BASE/data"
    mkdir -p "$BASE/data"
    if [ -n "$TPL" ] && [ -s "$TPL/PG_VERSION" ]; then
      # An existing cluster template is copied when one is offered (the QA image keeps
      # one to skip initdb); only the system databases and WAL directories are needed.
      for f in PG_VERSION postgresql.conf postgresql.auto.conf pg_ident.conf; do
        cp -a "$TPL/$f" "$BASE/data/$f"
      done
      for d in base/1 base/4 base/5 global pg_wal pg_xact pg_multixact pg_subtrans \
               pg_commit_ts pg_logical pg_stat pg_stat_tmp pg_tblspc pg_twophase \
               pg_notify pg_serial pg_snapshots pg_dynshmem pg_replslot; do
        mkdir -p "$BASE/data/$(dirname "$d")"
        cp -a "$TPL/$d" "$BASE/data/$d"
      done
      chmod 700 "$BASE/data"
    else
      # Plain initdb: nothing from the host is reused, only system catalogues appear.
      "$PG_BIN/initdb" -D "$BASE/data" -U "$DB_USER" --encoding=UTF8 --locale=C \
        --auth-local=trust --auth-host=trust >/dev/null
    fi
  fi
  rm -f "$BASE/data/postmaster.pid"
  cat > "$BASE/data/pg_hba.conf" <<'HBA'
local   all             all                                     trust
host    all             all             127.0.0.1/32            trust
host    all             all             ::1/128                 trust
HBA
  "$PG_BIN/pg_ctl" -D "$BASE/data" -o "-p $PORT -k $BASE/sock -c listen_addresses=127.0.0.1 \
    -c fsync=off -c max_connections=100 -c password_encryption=scram-sha-256" \
    -l "$BASE/server.log" -w -t 60 start >/dev/null
fi

export PGPASSWORD=""
python3 - "$PORT" "$DB_USER" "$PASS" "$DB" <<'PY'
import sys

import psycopg
from psycopg import sql

port, user, password, db = sys.argv[1:5]
with psycopg.connect(host="127.0.0.1", port=port, user=user, password=None,
                     dbname="postgres", autocommit=True) as conn:
    # Prune catalog rows whose data directory was not carried over above.
    conn.execute("DELETE FROM pg_database WHERE datname NOT IN ('postgres','template0','template1')")
    conn.execute(sql.SQL("ALTER ROLE {} WITH PASSWORD {}").format(sql.Identifier(user), sql.Literal(password)))
    exists = conn.execute("select 1 from pg_database where datname = %s", (db,)).fetchone()
    if not exists:
        conn.execute(f'CREATE DATABASE "{db}"')
PY

cat > "$BASE/data/pg_hba.conf" <<'HBA'
local   all             all                                     trust
host    all             all             127.0.0.1/32            scram-sha-256
host    all             all             ::1/128                 scram-sha-256
HBA
python3 - "$PORT" "$DB_USER" <<'PY'
import sys

import psycopg

port, user = sys.argv[1:3]
with psycopg.connect(host="127.0.0.1", port=port, user=user, dbname="postgres",
                     autocommit=True) as conn:
    conn.execute("SELECT pg_reload_conf()")
PY

export PGPASSWORD="$PASS"
python3 - "$PORT" "$DB_USER" "$PASS" "$DB" <<'PY'
import sys

import psycopg

port, user, password, db = sys.argv[1:5]
with psycopg.connect(host="127.0.0.1", port=port, user=user, password=password, dbname=db) as conn:
    print("postgres:", conn.execute("select version()").fetchone()[0])
PY
