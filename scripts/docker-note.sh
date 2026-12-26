#!/usr/bin/env bash
# Guard + olho em Docker no notebook. Para o systemd antes de subir.
# No notebook: ./scripts/docker-note.sh up
# Da máquina de dev: ./scripts/docker-note.sh sync-up
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HOST="${SENTINEL_SSH_HOST:-note}"
REMOTE_DIR="${SENTINEL_REMOTE_DIR:-ktsentinel-guard}"
GUARD_IMAGE="ktsentinel-guard:local"
EYE_IMAGE="ktsentinel-eye:local"
GUARD_NAME="ktsentinel-guard"
EYE_NAME="ktsentinel-eye"

engine() {
  if command -v docker >/dev/null 2>&1; then
    echo docker
  elif command -v podman >/dev/null 2>&1; then
    echo podman
  else
    return 1
  fi
}

ensure_engine_remote() {
  if ssh "$HOST" 'command -v docker >/dev/null 2>&1 || command -v podman >/dev/null 2>&1'; then
    return 0
  fi
  echo "Docker/Podman não encontrado no notebook." >&2
  echo "No notebook, rode uma vez (pede senha do sudo):" >&2
  echo "  cd ~/$REMOTE_DIR && ./scripts/docker-note-install.sh" >&2
  echo "Depois: newgrp docker  (ou logout/login) e repita: $0 sync-up" >&2
  exit 1
}

sync_src() {
  rsync -az --delete \
    --exclude .git --exclude .venv --exclude .venv-ci --exclude build --exclude docker/runtime \
    --exclude '__pycache__' --exclude '*.egg-info' \
    "$ROOT/" "$HOST:~/$REMOTE_DIR/"
}

run_remote() {
  ssh "$HOST" "$@"
}

wait_http() {
  local url="$1" n=0
  while [ "$n" -lt 40 ]; do
    if curl -sf -o /dev/null "$url"; then
      return 0
    fi
    n=$((n + 1))
    sleep 1
  done
  echo "não respondeu: $url" >&2
  return 1
}

stop_systemd() {
  systemctl --user disable --now sentinel-guard sentinel-eye 2>/dev/null || true
  systemctl --user stop sentinel-guard sentinel-eye 2>/dev/null || true
}

start_systemd() {
  systemctl --user enable --now sentinel-eye sentinel-guard 2>/dev/null || true
}

run_stack() {
  local eng="$1"
  local sud=""
  if ! "$eng" info >/dev/null 2>&1; then
    sud="sudo"
  fi
  cd "$ROOT"
  stop_systemd
  $sud "$eng" build -t "$EYE_IMAGE" -f docker/Dockerfile.eye "$ROOT"
  $sud "$eng" build -t "$GUARD_IMAGE" "$ROOT"
  $sud "$eng" rm -f "$GUARD_NAME" "$EYE_NAME" >/dev/null 2>&1 || true
  $sud "$eng" run -d --name "$EYE_NAME" --restart unless-stopped \
    --network host \
    -v "$HOME/.local/share/ktsentinel-guard/models:/models" \
    -e SENTINEL_EYE_MODEL=/models/yolo26n.onnx \
    -e SENTINEL_EYE_BIND=127.0.0.1 \
    -e SENTINEL_EYE_PORT=8770 \
    -e SENTINEL_EYE_CONF=0.25 \
    "$EYE_IMAGE"
  wait_http http://127.0.0.1:8770/health
  $sud "$eng" run -d --name "$GUARD_NAME" --restart unless-stopped \
    --network host \
    -v "$HOME/.config/ktsentinel-guard:/config" \
    -v "$HOME/.local/share/ktsentinel-guard:/data" \
    -e SENTINEL_CONFIG_DIR=/config \
    -e SENTINEL_DATA_DIR=/data \
    -e SENTINEL_GUARD_CONFIG=/config/config.container.toml \
    -e SENTINEL_EYE_URL=http://127.0.0.1:8770 \
    "$GUARD_IMAGE"
  if ! wait_http http://192.168.15.200:8765/; then
    echo "Guard no Docker falhou; voltando ao systemd" >&2
    $sud "$eng" rm -f "$GUARD_NAME" "$EYE_NAME" >/dev/null 2>&1 || true
    start_systemd
    exit 1
  fi
  echo "Guard + olho em Docker (rede host)."
  echo "Logs: $sud $eng logs -f $GUARD_NAME"
  echo "Voltar ao systemd: $0 down"
}

up_local() {
  local eng
  eng="$(engine)" || { echo "Docker/Podman não encontrado"; exit 1; }
  run_stack "$eng"
}

down_local() {
  local eng sud=""
  eng="$(engine)" || exit 1
  if ! "$eng" info >/dev/null 2>&1; then sud="sudo"; fi
  $sud "$eng" rm -f "$GUARD_NAME" "$EYE_NAME" >/dev/null 2>&1 || true
  start_systemd
  echo "containers parados; systemd do Guard e do olho religados"
}

status_local() {
  local eng
  eng="$(engine)" || true
  if [ -n "${eng:-}" ]; then
    "$eng" ps -a --filter "name=ktsentinel-" 2>/dev/null || true
  fi
  systemctl --user is-active sentinel-guard sentinel-eye 2>/dev/null || true
  curl -sf -o /dev/null -w "eye %{http_code}\n" http://127.0.0.1:8770/health || true
  curl -sf -o /dev/null -w "guard %{http_code}\n" http://192.168.15.200:8765/ || true
}

case "${1:-}" in
  up) up_local ;;
  down) down_local ;;
  status) status_local ;;
  sync-up)
    sync_src
    ensure_engine_remote
    run_remote "cd ~/$REMOTE_DIR && chmod +x scripts/docker-note.sh && ./scripts/docker-note.sh up"
    ;;
  *)
    echo "uso: $0 up|down|status|sync-up" >&2
    exit 1
    ;;
esac
