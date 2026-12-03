#!/usr/bin/env bash
# Start the Investigation Workflow spike: Postgres (rb-postgres), API on :8010, UI on :8090.
# Classic RescueBox (8000/8080) can keep running alongside; the spike uses database rescuebox_spike.
set -euo pipefail
cd "$(dirname "$0")/.."
source spike/env.sh
mkdir -p "$RESCUEBOX_SPIKE_DATA/logs"

if ! docker ps --format '{{.Names}}' | grep -qx rb-postgres; then
  echo "Starting Postgres container rb-postgres…"
  docker start rb-postgres >/dev/null 2>&1 || (cd startup && docker compose up -d)
  sleep 4
fi
docker exec -i rb-postgres psql -U rbuser -d rescuebox -tAc \
  "SELECT 1 FROM pg_database WHERE datname='rescuebox_spike'" | grep -q 1 ||
  docker exec -i rb-postgres psql -U rbuser -d rescuebox -c "CREATE DATABASE rescuebox_spike"

pkill -f "uvicorn rb.workspace.server" 2>/dev/null || true
pkill -f "frontend.workspace.main" 2>/dev/null || true
sleep 1
nohup "$RB_PY" -m uvicorn rb.workspace.server:app --host 127.0.0.1 --port 8010 \
  > "$RESCUEBOX_SPIKE_DATA/logs/backend.log" 2>&1 &
nohup "$RB_PY" -m frontend.workspace.main > "$RESCUEBOX_SPIKE_DATA/logs/ui.log" 2>&1 &
for _ in $(seq 1 60); do
  curl -s -o /dev/null localhost:8090/ && break
  sleep 1
done
echo "RescueBox spike UI:  http://localhost:8090"
echo "API:                 http://localhost:8010/api/workspace/health"
echo "Logs:                $RESCUEBOX_SPIKE_DATA/logs"
echo "Stop:                spike/stop_spike.sh"
