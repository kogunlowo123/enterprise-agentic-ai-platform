#!/usr/bin/env sh
# One-command local demonstration: start the stack, run the scenarios, write
# an evidence bundle, remove the containers and the synthetic data volume.
#
# Prerequisites: Docker or Podman with a compose provider, and uv.
# Exit codes: 0 all scenarios passed, 1 a scenario failed, 2 setup failed.
# Set KEEP_STACK=1 to leave the stack running afterwards.
# Set COMPOSE to choose the compose command, for example COMPOSE="uvx podman-compose".
set -eu
cd "$(dirname "$0")/.."

if [ -n "${COMPOSE:-}" ]; then :
elif docker compose version >/dev/null 2>&1; then COMPOSE="docker compose"
elif podman compose version >/dev/null 2>&1; then COMPOSE="podman compose"
elif command -v podman-compose >/dev/null 2>&1; then COMPOSE="podman-compose"
else echo "no compose provider found (docker compose, podman compose or podman-compose)" >&2; exit 2
fi
uv run python scripts/bootstrap_env.py || exit 2
$COMPOSE up --build -d || exit 2

status=0
uv run python scripts/demo.py \
  --restart-cmd "$COMPOSE stop worker api && $COMPOSE start worker api" || status=$?

if [ "${KEEP_STACK:-0}" != "1" ]; then
  $COMPOSE down -v
fi
exit "$status"
