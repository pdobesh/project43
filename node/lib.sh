# shellcheck shell=bash
# Shared by drill.sh, evidence.sh and the drill steps in drills/. Sourced, never run.
#
# On the node everything is installed read-only for others under /opt/rl (root:root)
# by user_data, from the commit the session started at. SSM Run Command runs the
# scripts as root, with fixed parameters (allowedValues / allowedPattern in the SSM
# documents), and returns their stdout inline: JSON lines, a few thousand characters.

set -euo pipefail
export LC_ALL=C
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
K=(k3s kubectl)

RL_HERE=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")
RL_DRILLS=$(readlink -f "$RL_HERE/../drills")
export RL_HERE RL_DRILLS

# UTC with milliseconds: the one clock every record uses (chrony, Amazon Time Sync).
ts() { date -u +%FT%T.%3NZ; }

# emit <event> [key value]...: one JSON object per line, {"ts", "event", key: value...}.
emit() {
  local event=$1 i=0 filter='{ts: $ts, event: $event}'
  shift
  local args=(--arg ts "$(ts)" --arg event "$event")
  while (($# >= 2)); do
    args+=(--arg "k$i" "$1" --arg "v$i" "$2")
    filter+=" + {(\$k$i): \$v$i}"
    shift 2
    i=$((i + 1))
  done
  jq -nc "${args[@]}" "$filter"
}

# section <name> <head|tail> <max bytes> <command...>: run a read-only command, keep
# the first or last bytes of its output (stdout and stderr), emit it with its exit code.
# A failing command is reported, not fatal.
section() {
  local name=$1 end=$2 max=$3 out rc=0
  shift 3
  out=$("$@" 2>&1) || rc=$?
  if ((${#out} > max)); then
    if [[ $end == head ]]; then out="${out:0:max}"$'\n[cut]'; else out='[cut]'$'\n'"${out: -max}"; fi
  fi
  emit section name "$name" rc "$rc" text "$out"
}

kube() { "${K[@]}" "$@"; }

# Prometheus HTTP API through the API server's service proxy (nothing is exposed).
prom() { kube get --raw "/api/v1/namespaces/monitoring/services/http:kps-prometheus:9090/proxy/api/v1/$1"; }
