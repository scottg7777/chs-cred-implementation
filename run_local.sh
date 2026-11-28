#!/usr/bin/env bash
# Starts Cred Implementation on http://127.0.0.1:8096 using secrets from .secrets/admin.env (never printed).
cd "$(dirname "$0")"
set -a; . ./.secrets/admin.env; set +a
export CRED_DB_PATH="${CRED_DB_PATH:-$PWD/var/cred_implementation.db}"
exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "${PORT:-8096}" --no-access-log
