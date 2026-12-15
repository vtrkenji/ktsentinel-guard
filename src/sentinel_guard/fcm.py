import logging
import threading
import time
from dataclasses import dataclass

import requests

from .config import FcmConfig

log = logging.getLogger("sentinel_guard.fcm")
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
ENDPOINT = "https://fcm.googleapis.com/v1/projects/{project}/messages:send"


class FcmError(Exception):
    pass


# Mesmo canal que o app cria com som e prioridade máxima. Sem isso o Android
# usa um canal genérico, o aviso chega sem som e some na bandeja.
ALERT_CHANNEL_ID = "campainha_alertas"


@dataclass(frozen=True)
class Notice:
    """Um aviso. O app usa source/kind/event_id para abrir a tela certa.

    Sem source, o app trata como campainha (o firmware antigo não manda esses campos).
    """

    body: str
    kind: str = "motion"
    camera_id: int | None = None
    camera_name: str = ""
    event_id: int | None = None
    source: str = "guard"

    def fcm_data(self, title: str) -> dict[str, str]:
        fields = {"source": self.source, "kind": self.kind, "title": title, "body": self.body}
        if self.camera_id is not None:
            fields["cameraId"] = str(self.camera_id)
        if self.camera_name:
            fields["cameraName"] = self.camera_name
        if self.event_id is not None:
            fields["eventId"] = str(self.event_id)
        return fields


def build_message(topic: str, title: str, body: str, data: dict | None = None) -> dict:
    fields = {"source": "guard", "kind": "test", "title": title, "body": body}
    if data:
        fields.update(data)
    fields["title"] = title
    fields["body"] = body
    return {"message": {
        "topic": topic,
        "notification": {"title": title, "body": body},
        "data": {k: str(v) for k, v in fields.items() if v is not None and str(v) != ""},
        "android": {
            "priority": "HIGH",
            "ttl": "300s",
            "notification": {
                "channel_id": ALERT_CHANNEL_ID,
                "sound": "default",
                "default_sound": True,
                "default_vibrate_timings": True,
                "notification_priority": "PRIORITY_MAX",
                "visibility": "PUBLIC",
            },
        },
    }}


class FcmSender:
    def __init__(self, cfg: FcmConfig, session=None):
        self.cfg = cfg
        self._session = session or requests.Session()
        self._creds = None
        self._lock = threading.Lock()

    def _token(self) -> str:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
        with self._lock:
            if self._creds is None:
                self._creds = service_account.Credentials.from_service_account_file(
                    str(self.cfg.service_account_file), scopes=[SCOPE])
            if not self._creds.valid:
                self._creds.refresh(Request())
            return self._creds.token

    def send(self, body: str | Notice, validate_only: bool = False, title: str | None = None) -> dict:
        shown = title or self.cfg.title
        if isinstance(body, Notice):
            text, data = body.body, body.fcm_data(shown)
        else:
            text, data = body, None
        payload = build_message(self.cfg.topic, shown, text, data)
        if validate_only:
            payload["validate_only"] = True
        try:
            r = self._session.post(
                ENDPOINT.format(project=self.cfg.project_id), json=payload, timeout=15,
                headers={"Authorization": f"Bearer {self._token()}"})
        except Exception as e:  # rede ou credencial
            raise FcmError(f"falha ao chamar FCM: {e}") from e
        if r.status_code != 200:
            raise FcmError(f"FCM HTTP {r.status_code}: {r.text[:300]}")
        return r.json()


class NtfySender:
    def __init__(self, url: str, session=None):
        self.url = url
        self._session = session or requests.Session()

    def send(self, body: str, title: str = "kTsentinel - Casa") -> None:
        r = self._session.post(self.url, data=body.encode("utf-8"),
                               headers={"Title": title}, timeout=15)
        if r.status_code >= 300:
            raise FcmError(f"ntfy HTTP {r.status_code}")


def with_retries(fn, attempts=3, delay=2.0):
    for i in range(attempts):
        try:
            return fn()
        except Exception as e:
            log.warning("envio falhou (%d/%d): %s", i + 1, attempts, e)
            if i == attempts - 1:
                raise
            time.sleep(delay * (i + 1))
