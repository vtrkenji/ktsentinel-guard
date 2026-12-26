#!/bin/sh
set -eu
MODEL="${SENTINEL_EYE_MODEL:-/models/yolo26n.onnx}"
mkdir -p "$(dirname "$MODEL")"
if [ ! -f "$MODEL" ]; then
  echo "baixando YOLO26n para $MODEL"
  curl -fL --retry 3 -o "$MODEL" \
    https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo26n.onnx
fi
exec python /eye/server.py
