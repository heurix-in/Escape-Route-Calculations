#!/usr/bin/env bash
# Build the UI (if needed) and serve EVAQ on http://localhost:8000
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d frontend/dist ] || [ "${REBUILD:-0}" = "1" ]; then
  (cd frontend && npm install && npm run build)
fi
cd backend
pip install -q -r requirements.txt
exec python -m uvicorn evaq.main:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}"
