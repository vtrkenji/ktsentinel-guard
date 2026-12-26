#!/usr/bin/env bash
# Sobe o Guard em container (Docker ou Podman). Não mexe no systemd do notebook.
# Uso: scripts/docker-up.sh [--build]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUNTIME="$ROOT/docker/runtime"
CONFIG_DIR="$RUNTIME/config"
DATA_DIR="$RUNTIME/data"
IMAGE="ktsentinel-guard:local"
NAME="ktsentinel-guard"

engine=""
if command -v docker >/dev/null 2>&1; then
  engine=docker
elif command -v podman >/dev/null 2>&1; then
  engine=podman
else
  echo "instale Docker ou Podman para subir o Guard em container" >&2
  exit 1
fi

mkdir -p "$CONFIG_DIR" "$DATA_DIR/models"
chmod 700 "$CONFIG_DIR" "$DATA_DIR"

if [ ! -f "$CONFIG_DIR/config.toml" ]; then
  cp "$ROOT/docker/config.example.toml" "$CONFIG_DIR/config.toml"
  chmod 600 "$CONFIG_DIR/config.toml"
  echo "criei $CONFIG_DIR/config.toml a partir do exemplo (sem câmeras ainda)"
fi

if [ "${1:-}" = "--build" ] || ! "$engine" image inspect "$IMAGE" >/dev/null 2>&1; then
  "$engine" build -t "$IMAGE" "$ROOT"
fi

"$engine" rm -f "$NAME" >/dev/null 2>&1 || true
"$engine" run -d --name "$NAME" \
  -p 8765:8765 \
  -v "$CONFIG_DIR:/config:Z" \
  -v "$DATA_DIR:/data:Z" \
  "$IMAGE"

echo "Guard em container: http://127.0.0.1:8765/"
echo "token: $CONFIG_DIR/api-token"
echo "logs: $engine logs -f $NAME"
