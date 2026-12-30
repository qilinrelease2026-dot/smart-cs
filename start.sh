#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
echo "Open http://localhost:8765/admin . First login: admin; initial password in backend/data/admin-initial-password.txt (unless CS_ADMIN_PASSWORD configured)."
cd backend
exec ../.venv/bin/python -m uvicorn main:app --host "${CS_HOST:-127.0.0.1}" --port "${CS_PORT:-8765}"
