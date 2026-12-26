"""API HTTP (JSON) para controle remoto. Desligada por padrão; autenticação por token Bearer.

GET  /                     página web (no notebook, sem token; de fora, Bearer)
GET  /v1/status            GET  /v1/cameras
POST /v1/arm               POST /v1/disarm
POST /v1/test-notification
GET/PUT /v1/settings        ajustes (sensibilidade, avisos, retenção)
GET/PUT /v1/schedule        agenda: {"enabled":true,"windows":[{"days":[0,1],"start":"11:30","end":"05:00"}]}
GET  /v1/events?limit=&since=&notified=1
GET  /v1/snapshot?id=N&kind=peak|start   (JPEG)
GET  /v1/preview?id=N                    (JPEG do stream, um frame)
POST /v1/cameras                         cadastra câmera (canal do DVR ou URL RTSP)
PUT  /v1/cameras/{id}                    nome, URLs, ativa, behavior_only
DELETE /v1/cameras/{id}                  remove do Guard (overlay)
PUT  /v1/cameras/{id}/geometry           zonas de scan, ignore, tripwire, loiter
"""
import hmac
import json
import logging
import socket
import threading
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
import re

log = logging.getLogger("sentinel_guard.api")
WEB_PAGE = Path(__file__).with_name("web.html")

ROUTES = {
    ("GET", "/v1/status"): "status",
    ("GET", "/v1/cameras"): "list_cameras",
    ("POST", "/v1/arm"): "arm",
    ("POST", "/v1/disarm"): "disarm",
    ("POST", "/v1/test-notification"): "test_notification",
}
GEOM_RE = re.compile(r"^/v1/cameras/(\d+)/geometry$")
CAM_RE = re.compile(r"^/v1/cameras/(\d+)$")


MAX_FAILS = 5
LOCKOUT_SECONDS = 300


def machine_ips(*extra: str) -> frozenset[str]:
    """IPs desta máquina: notebook abre a UI sem colar o token; acesso via proxy (DuckDNS) continua exigindo Bearer."""
    ips = {"127.0.0.1", "::1", "localhost"}
    for x in extra:
        if x:
            ips.add(x)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    # No container o hostname não é o do notebook; pega o IP da rota local.
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("1.1.1.1", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return frozenset(ips)


def make_handler(daemon, token: str, trusted_proxies=frozenset({"127.0.0.1"}), local_ips=None):
    fails: dict[str, list] = {}  # ip -> [contagem, bloqueado_até]
    fails_lock = threading.Lock()
    local_ips = frozenset(local_ips) if local_ips is not None else machine_ips(*trusted_proxies)

    class Handler(BaseHTTPRequestHandler):
        server_version = "sentinel-guard"

        def log_message(self, fmt, *args):
            log.info("%s %s", self.address_string(), fmt % args)

        def _send(self, code, body: bytes, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode())

        def _authorized(self) -> bool:
            got = self.headers.get("Authorization", "")
            return got.startswith("Bearer ") and hmac.compare_digest(got[7:].strip(), token)

        def _client(self) -> tuple[str, bool]:
            peer = self.client_address[0]
            xff = self.headers.get("X-Forwarded-For")
            if peer in trusted_proxies and xff:
                return xff.split(",")[-1].strip(), True
            return peer, False

        def _route(self, method):
            if method == "GET" and urlparse(self.path).path in ("/", "/index.html"):
                return self._send(200, WEB_PAGE.read_bytes(), "text/html; charset=utf-8")  # sem dados; o token vai no JS
            ip, via_proxy = self._client()
            with fails_lock:
                rec = fails.get(ip)
                if rec and rec[1] > time.monotonic():
                    return self._json(429, {"ok": False, "error": "muitas tentativas; aguarde"})
            local = (not via_proxy) and ip in local_ips
            if not local and not self._authorized():
                with fails_lock:
                    rec = fails.setdefault(ip, [0, 0.0])
                    rec[0] += 1
                    if rec[0] >= MAX_FAILS:
                        rec[:] = [0, time.monotonic() + LOCKOUT_SECONDS]
                return self._json(401, {"ok": False, "error": "não autorizado"})
            with fails_lock:
                fails.pop(ip, None)
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 65536:
                    return self._json(413, {"ok": False, "error": "corpo grande demais"})
                raw_body = self.rfile.read(n) if n else b"{}"
                if method == "GET" and url.path == "/v1/events":
                    since = q.get("since")
                    res = daemon.cmd_list_events(limit=min(int(q.get("limit", 50)), 500), since=since,
                                              only_notified=q.get("notified") == "1")
                elif method == "GET" and url.path == "/v1/snapshot":
                    kind = "start" if q.get("kind") == "start" else "peak"
                    path = daemon.alerts.snapshot_path(int(q["id"]), kind)
                    if path is None:
                        return self._json(404, {"ok": False, "error": "snapshot não encontrado"})
                    return self._send(200, path.read_bytes(), "image/jpeg")
                elif method == "GET" and url.path == "/v1/preview":
                    jpeg = daemon.cmd_preview(q["id"])
                    return self._send(200, jpeg, "image/jpeg")
                elif method == "PUT" and (m := GEOM_RE.match(url.path)):
                    res = daemon.cmd_set_geometry(m.group(1), json.loads(raw_body or b"{}"))
                elif method == "POST" and url.path == "/v1/cameras":
                    res = daemon.cmd_add_camera(**json.loads(raw_body or b"{}"))
                elif method == "PUT" and (m := CAM_RE.match(url.path)):
                    res = daemon.cmd_update_camera(m.group(1), **json.loads(raw_body or b"{}"))
                elif method == "DELETE" and (m := CAM_RE.match(url.path)):
                    res = daemon.cmd_delete_camera(m.group(1))
                elif method == "GET" and url.path == "/v1/schedule":
                    res = daemon.cmd_get_schedule()
                elif method == "GET" and url.path == "/v1/settings":
                    res = daemon.cmd_get_settings()
                elif method == "PUT" and url.path == "/v1/settings":
                    res = daemon.cmd_set_settings(json.loads(raw_body or b"{}"))
                elif method == "PUT" and url.path == "/v1/schedule":
                    body = json.loads(raw_body or b"{}")
                    res = daemon.cmd_set_schedule(body["windows"], body.get("enabled", True))
                elif (method, url.path) in ROUTES:
                    res = getattr(daemon, f"cmd_{ROUTES[(method, url.path)]}")()
                else:
                    return self._json(404, {"ok": False, "error": "rota desconhecida"})
            except (KeyError, ValueError, TypeError) as e:
                return self._json(400, {"ok": False, "error": f"parâmetro inválido: {e}"})
            except Exception as e:
                log.exception("erro na API")
                return self._json(500, {"ok": False, "error": str(e)})
            self._json(200, {"ok": True, "result": res})

        def do_GET(self):
            self._route("GET")

        def do_PUT(self):
            self._route("PUT")

        def do_POST(self):
            self._route("POST")

        def do_DELETE(self):
            self._route("DELETE")

    return Handler


class ApiServer:
    def __init__(self, cfg, daemon):
        path = cfg.token_file
        if not path or not path.exists():
            raise RuntimeError(f"token da API não encontrado: rode 'sentinel-guard gen-token' ({path})")
        from .config import check_private
        check_private(path)
        token = path.read_text().strip()
        if len(token) < 20:
            raise RuntimeError("token da API muito curto")
        proxies = frozenset({"127.0.0.1", "::1", cfg.bind})
        self._httpd = ThreadingHTTPServer(
            (cfg.bind, cfg.port), make_handler(daemon, token, proxies, machine_ips(cfg.bind)))
        self._httpd.daemon_threads = True
        self.address = self._httpd.server_address

    def start(self) -> None:
        threading.Thread(target=self._httpd.serve_forever, name="api", daemon=True).start()
        log.info("API HTTP em %s:%s", *self.address)

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
