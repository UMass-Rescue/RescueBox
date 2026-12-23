#!/usr/bin/env bash
#
# --- Safe Match intermediary (optional docker compose service) ---
# Run once after placing the UMass credentials file; Docker restarts the service
# after reboots. Re-run after upgrading RescueBox or changing the credentials or settings.
set -euo pipefail

# Docker needs absolute paths, and this script changes directory below
absolute() { case "$1" in /*) echo "$1" ;; *) echo "$PWD/$1" ;; esac; }

DIR="$(absolute "${RESCUEBOX_SAFE_MATCH_DATA_DIR:-$HOME/.rescuebox/safe-match}")"
CREDENTIALS="$(absolute "${RESCUEBOX_SAFE_MATCH_CREDENTIALS:-$DIR/credentials.json}")"
PORT="${RESCUEBOX_SAFE_MATCH_PORT:-8090}"
MODE="${RESCUEBOX_SAFE_MATCH_MODE:-live}"
if [[ "$MODE" != "stub" && ! -f "$CREDENTIALS" ]]; then
	echo "Safe Match not started: no credentials at $CREDENTIALS" >&2
	echo "Place the file from UMass there (chmod 600), or set RESCUEBOX_SAFE_MATCH_MODE=stub." >&2
	exit 1
fi
if [[ -n "${SSL_CERT_FILE:-}" ]]; then
	SSL_CERT_FILE="$(absolute "$SSL_CERT_FILE")"
	if [[ ! -f "$SSL_CERT_FILE" ]]; then
		echo "Safe Match not started: SSL_CERT_FILE names no file: $SSL_CERT_FILE" >&2
		exit 1
	fi
	export SSL_CERT_FILE
fi
# Mounted only when set and present: stub mode needs no credentials
if [[ -n "${RESCUEBOX_SAFE_MATCH_CREDENTIALS:-}" && -f "$CREDENTIALS" ]]; then
	export RESCUEBOX_SAFE_MATCH_CREDENTIALS="$CREDENTIALS"
else
	unset RESCUEBOX_SAFE_MATCH_CREDENTIALS
fi
mkdir -p -m 700 "$DIR"
RESCUEBOX_SAFE_MATCH_UID="$(id -u)"
RESCUEBOX_SAFE_MATCH_GID="$(id -g)"
export RESCUEBOX_SAFE_MATCH_DATA_DIR="$DIR" RESCUEBOX_SAFE_MATCH_MODE="$MODE"
export RESCUEBOX_SAFE_MATCH_UID RESCUEBOX_SAFE_MATCH_GID

cd "$(dirname "$0")"
# Recreate even if unchanged: the service reads its credentials only at startup
docker compose --profile safe-match up -d --build --force-recreate safe-match
for _ in $(seq 1 15); do
	if STATUS=$(curl -fsS --max-time 2 "http://127.0.0.1:$PORT/v1/status"); then
		echo "Safe Match intermediary running: $STATUS"
		exit 0
	fi
	sleep 2
done
echo "Safe Match intermediary did not respond; see: docker logs rb-safe-match" >&2
exit 1
