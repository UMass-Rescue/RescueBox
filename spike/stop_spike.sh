#!/usr/bin/env bash
# Stop the spike's API and UI (leaves Postgres running).
pkill -f "uvicorn rb.workspace.server" 2>/dev/null || true
pkill -f "frontend.workspace.main" 2>/dev/null || true
echo "Spike stopped."
