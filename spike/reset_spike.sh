#!/usr/bin/env bash
# Wipe the spike's own data (database rescuebox_spike + ~/.rescuebox/spike) to start the demo from scratch.
# Never touches evidence folders/UFDRs, the classic "rescuebox" database, or downloaded models.
set -euo pipefail
cd "$(dirname "$0")"
read -r -p "Delete database rescuebox_spike and $HOME/.rescuebox/spike? [y/N] " ok
[[ "$ok" == "y" || "$ok" == "Y" ]] || exit 1
./stop_spike.sh
docker exec -i rb-postgres psql -U rbuser -d rescuebox -c "DROP DATABASE IF EXISTS rescuebox_spike"
rm -rf "${HOME:?}/.rescuebox/spike"
echo "Reset done. Start again with spike/run_spike.sh"
