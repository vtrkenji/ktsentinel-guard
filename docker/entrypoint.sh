#!/bin/sh
# Prepara config, token e modelo de pessoa; depois sobe o daemon.
set -eu

CONFIG_DIR="${SENTINEL_CONFIG_DIR:-/config}"
DATA_DIR="${SENTINEL_DATA_DIR:-/data}"
CONFIG="${SENTINEL_GUARD_CONFIG:-$CONFIG_DIR/config.container.toml}"
TOKEN="${SENTINEL_TOKEN_FILE:-$CONFIG_DIR/api-token}"
MODEL_DIR="$DATA_DIR/models"

mkdir -p "$CONFIG_DIR" "$DATA_DIR" "$MODEL_DIR"

if [ ! -f "$CONFIG_DIR/config.toml" ]; then
  echo "config ausente: $CONFIG_DIR/config.toml" >&2
  exit 2
fi
python /docker/render_config.py
chmod 600 "$CONFIG" 2>/dev/null || true

if [ ! -f "$TOKEN" ]; then
  python -c "import secrets, pathlib; p=pathlib.Path('$TOKEN'); p.write_text(secrets.token_urlsafe(32)+chr(10)); p.chmod(0o600)"
  echo "token da API gerado em $TOKEN"
fi
chmod 600 "$TOKEN" 2>/dev/null || true

if [ -z "${SENTINEL_EYE_URL:-}" ]; then
  if [ ! -f "$MODEL_DIR/deploy.prototxt" ] || [ ! -f "$MODEL_DIR/mobilenet_iter_73000.caffemodel" ]; then
    echo "baixando modelo de pessoa para $MODEL_DIR"
    base=https://raw.githubusercontent.com/chuanqi305/MobileNet-SSD/master
    curl -fsSL -o "$MODEL_DIR/deploy.prototxt" "$base/deploy.prototxt"
    curl -fsSL -o "$MODEL_DIR/mobilenet_iter_73000.caffemodel" "$base/mobilenet_iter_73000.caffemodel"
  fi
fi

exec sentinel-guard --config "$CONFIG" run
