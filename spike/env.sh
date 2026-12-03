# Source this to run spike code from the worktree (takes precedence over the env's .pth links to the main checkout).
SPIKE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)"
export RB_PY="${RB_PY:-$HOME/anaconda3/envs/rescuebox/bin/python}"  # override with your env's python
P="$SPIKE_ROOT"
for d in "$SPIKE_ROOT"/src/*/; do P="$P:${d%/}"; done
export PYTHONPATH="$P"
export DATABASE_URL="postgresql+psycopg2://rbuser:rescue@127.0.0.1:5433/rescuebox_spike"
export RESCUEBOX_SPIKE_DATA="$HOME/.rescuebox/spike"
export TOKENIZERS_PARALLELISM=false
