#!/usr/bin/env bash
#
# --- Safe Match intermediary (optional docker compose service) ---
# Builds and starts the service, then asks for the UMass credentials, which the service
# keeps only in memory. Docker restarts the service after reboots, but it stays locked
# until the credentials are entered again (UNLOCK below). Re-run this script after
# upgrading RescueBox or changing the settings.
set -euo pipefail

# Docker needs absolute paths, and this script changes directory below
absolute() { case "$1" in /*) echo "$1" ;; *) echo "$PWD/$1" ;; esac; }

DIR="$(absolute "${RESCUEBOX_SAFE_MATCH_DATA_DIR:-$HOME/.rescuebox/safe-match}")"
PORT="${RESCUEBOX_SAFE_MATCH_PORT:-8090}"
MODE="${RESCUEBOX_SAFE_MATCH_MODE:-live}"
UNLOCK="docker exec -it rb-safe-match python -m safe_match_intermediary.unlock"
if [[ -n "${SSL_CERT_FILE:-}" ]]; then
	SSL_CERT_FILE="$(absolute "$SSL_CERT_FILE")"
	if [[ ! -f "$SSL_CERT_FILE" ]]; then
		echo "Safe Match not started: SSL_CERT_FILE names no file: $SSL_CERT_FILE" >&2
		exit 1
	fi
	export SSL_CERT_FILE
fi
mkdir -p -m 700 "$DIR"
RESCUEBOX_SAFE_MATCH_UID="$(id -u)"
RESCUEBOX_SAFE_MATCH_GID="$(id -g)"
export RESCUEBOX_SAFE_MATCH_DATA_DIR="$DIR" RESCUEBOX_SAFE_MATCH_MODE="$MODE"
export RESCUEBOX_SAFE_MATCH_UID RESCUEBOX_SAFE_MATCH_GID

cd "$(dirname "$0")"
# Recreate even if unchanged, so that every run ends by asking for the credentials
docker compose --profile safe-match up -d --build --force-recreate safe-match
for _ in $(seq 1 15); do
	if STATUS=$(curl -fsS --max-time 2 "http://127.0.0.1:$PORT/v1/status"); then
		echo "Safe Match intermediary running: $STATUS"
		[[ "$MODE" == "stub" ]] && exit 0
		if [[ ! -t 0 || ! -t 1 ]]; then
			echo "Safe Match is locked. To enter the UMass credentials, run: $UNLOCK"
			exit 0
		fi
		$UNLOCK && exit 0
		echo "To try again, run: $UNLOCK" >&2
		exit 1
	fi
	sleep 2
done
echo "Safe Match intermediary did not respond; see: docker logs rb-safe-match" >&2
exit 1
