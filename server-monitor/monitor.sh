#!/usr/bin/env bash
# Runs the stack on the native Docker engine (Docker Desktop can't mount ~/.ssh).
#   ./monitor.sh up        start / apply changes (rebuilds dashboards first)
#   ./monitor.sh down      stop (keeps history)
#   ./monitor.sh logs      follow the collector's log
#   ./monitor.sh status
set -euo pipefail
cd "$(dirname "$0")"
dc() { docker --context default compose "$@"; }
case "${1:-up}" in
  up)     python3 grafana/build_dashboards.py >/dev/null && dc up -d --build && echo "Grafana: http://localhost:3030" ;;
  down)   dc down ;;
  logs)   dc logs -f collector ;;
  status) dc ps ;;
  *)      echo "usage: $0 up|down|logs|status"; exit 1 ;;
esac
