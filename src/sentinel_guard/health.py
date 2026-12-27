"""Avisa o celular quando a vigia falha: câmera muda, olho fora, modelo ausente."""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request

from .fcm import Notice
from .person import model_available

log = logging.getLogger("sentinel_guard.health")

STARTUP_GRACE = 120.0
CAMERA_DOWN_AFTER = 90.0
EYE_DOWN_AFTER = 60.0
CHECK_EVERY = 15.0


INTERNET_URLS = (
    "https://connectivitycheck.gstatic.com/generate_204",
    "https://fcm.googleapis.com/",
)
_internet_cache = {"at": 0.0, "ok": None}


def internet_ok(timeout: float = 3.0, cache_seconds: float = 20.0, now=time.monotonic) -> bool:
    """True se o notebook alcança a internet. Resultado fica em cache curto."""
    t = now()
    cached = _internet_cache["ok"]
    if cached is not None and t - _internet_cache["at"] < cache_seconds:
        return bool(cached)
    ok = False
    for url in INTERNET_URLS:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                if 200 <= getattr(r, "status", 200) < 500:
                    ok = True
                    break
        except urllib.error.HTTPError as e:
            # 4xx ainda prova que a internet respondeu.
            if 400 <= e.code < 500:
                ok = True
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            continue
    _internet_cache["at"] = t
    _internet_cache["ok"] = ok
    return ok


def eye_healthy(url: str, timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=timeout) as r:
            data = json.loads(r.read().decode())
        return bool(data.get("ok"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
        return False


class HealthMonitor:
    """Observa câmeras e o filtro de pessoa. Não gasta o teto de avisos de movimento."""

    def __init__(
        self,
        daemon,
        clock=time.monotonic,
        startup_grace: float = STARTUP_GRACE,
        camera_down_after: float = CAMERA_DOWN_AFTER,
        eye_down_after: float = EYE_DOWN_AFTER,
        check_every: float = CHECK_EVERY,
        eye_check=eye_healthy,
    ):
        self.daemon = daemon
        self._clock = clock
        self.startup_grace = startup_grace
        self.camera_down_after = camera_down_after
        self.eye_down_after = eye_down_after
        self.check_every = check_every
        self._eye_check = eye_check
        self._started = clock()
        self._bad_since: dict[str, float] = {}
        self._alerted: set[str] = set()
        self._lock = threading.Lock()

    def loop(self, stop: threading.Event) -> None:
        while not stop.wait(self.check_every):
            try:
                self.check()
            except Exception:
                log.exception("checagem de saúde falhou")

    def check(self) -> list[Notice]:
        now = self._clock()
        if now - self._started < self.startup_grace:
            return []
        cfg = self.daemon.cfg
        if cfg is None or not cfg.rules.notify:
            self._reset_all()
            return []
        notices: list[Notice] = []
        seen: set[str] = set()
        for worker in list(self.daemon.workers):
            key = f"cam:{worker.camera.id}"
            seen.add(key)
            down = worker.state in ("offline", "connecting")
            notices.extend(self._observe(
                key, down, now, self.camera_down_after,
                down_body=f"Câmera fora do ar: {worker.camera.name}",
                up_body=f"Câmera voltou: {worker.camera.name}",
                camera_id=worker.camera.id,
                camera_name=worker.camera.name,
            ))
        if cfg.detection.person_filter:
            seen.add("eye")
            notices.extend(self._observe(
                "eye", not self._person_ok(), now, self.eye_down_after,
                down_body="Olho de pessoa fora do ar. Sem confirmação, o Guard não envia aviso de pessoa.",
                up_body="Olho de pessoa voltou.",
            ))
        with self._lock:
            stale = [k for k in list(self._bad_since) + list(self._alerted) if k not in seen]
        for key in stale:
            self._clear(key)
        for notice in notices:
            self._send(notice)
        return notices

    def _person_ok(self) -> bool:
        det = self.daemon.cfg.detection
        url = (det.person_eye_url or "").strip()
        if url:
            return self._eye_check(url)
        if any(getattr(w, "person_model", "") == "error" for w in self.daemon.workers):
            return False
        return model_available(det.person_model_dir)

    def _observe(
        self, key: str, bad: bool, now: float, wait: float, *,
        down_body: str, up_body: str,
        camera_id: int | None = None, camera_name: str = "",
    ) -> list[Notice]:
        out: list[Notice] = []
        with self._lock:
            if bad:
                self._bad_since.setdefault(key, now)
                if key not in self._alerted and now - self._bad_since[key] >= wait:
                    self._alerted.add(key)
                    out.append(Notice(
                        body=down_body, kind="health",
                        camera_id=camera_id, camera_name=camera_name))
            else:
                was_alerted = key in self._alerted
                self._bad_since.pop(key, None)
                self._alerted.discard(key)
                if was_alerted:
                    out.append(Notice(
                        body=up_body, kind="health",
                        camera_id=camera_id, camera_name=camera_name))
        return out

    def _clear(self, key: str) -> None:
        with self._lock:
            self._bad_since.pop(key, None)
            self._alerted.discard(key)

    def _reset_all(self) -> None:
        with self._lock:
            self._bad_since.clear()
            self._alerted.clear()

    def _send(self, notice: Notice) -> None:
        notifiers = getattr(self.daemon, "_notifier_list", None) or []
        if not notifiers:
            log.warning("saúde: %s (sem canal de aviso)", notice.body)
            return

        def run():
            for n in notifiers:
                try:
                    n(notice)
                except Exception as e:
                    log.error("aviso de saúde falhou: %s", e)

        threading.Thread(target=run, daemon=True, name="health-notify").start()
        log.warning("saúde: %s", notice.body)
