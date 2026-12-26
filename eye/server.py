"""Olho HTTP: POST /detect com JPEG, GET /health. Só na rede interna."""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

from detector import YoloEye

MODEL = Path(os.environ.get("SENTINEL_EYE_MODEL", "/models/yolo26n.onnx"))
BIND = os.environ.get("SENTINEL_EYE_BIND", "0.0.0.0")
PORT = int(os.environ.get("SENTINEL_EYE_PORT", "8770"))
CONF = float(os.environ.get("SENTINEL_EYE_CONF", "0.25"))

eye: YoloEye | None = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if urlparse(self.path).path == "/health":
            ok = eye is not None and MODEL.is_file()
            return self._send(200 if ok else 503, {"ok": ok, "model": MODEL.name})
        self._send(404, {"ok": False, "error": "não encontrado"})

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path != "/detect":
            return self._send(404, {"ok": False, "error": "não encontrado"})
        if eye is None:
            return self._send(503, {"ok": False, "error": "modelo ausente"})
        n = int(self.headers.get("Content-Length", "0"))
        if n <= 0 or n > 8_000_000:
            return self._send(400, {"ok": False, "error": "jpeg inválido"})
        raw = self.rfile.read(n)
        frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return self._send(400, {"ok": False, "error": "jpeg inválido"})
        q = parse_qs(parsed.query)
        conf = float(q["conf"][0]) if q.get("conf") else None
        persons = eye.detect_bgr(frame, conf)
        self._send(200, {"ok": True, "persons": persons})


def main():
    global eye
    if not MODEL.is_file():
        raise SystemExit(f"modelo ausente: {MODEL}")
    eye = YoloEye(str(MODEL), CONF)
    print(f"olho YOLO em {BIND}:{PORT} modelo={MODEL.name}", flush=True)
    ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
