import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import numpy as np

from sentinel_guard.alerts import AlertManager
from sentinel_guard.api import ApiServer, machine_ips
from sentinel_guard.camera import Camera
from sentinel_guard.config import ApiConfig, Rules

TOKEN = "t" * 40
CAM = Camera(id=1, name="Quintal", rtsp_url="rtsp://h/x")


class FakeDaemon:
    def __init__(self, alerts):
        self.alerts = alerts
        self.armed = True

    def cmd_status(self):
        return {"armed": self.armed}

    def cmd_arm(self):
        self.armed = True
        return {"armed": True}

    def cmd_disarm(self):
        self.armed = False
        return {"armed": False}

    def cmd_list_cameras(self):
        return []

    def cmd_list_events(self, limit=50, since=None, only_notified=False):
        return self.alerts.list_events(limit, since)

    def cmd_test_notification(self):
        return {"sent": 1}

    def cmd_preview(self, camera_id):
        return b"\xff\xd8\xffpreview"

    def cmd_set_geometry(self, camera_id, values):
        self.geometry = (int(camera_id), values)
        return {"id": int(camera_id), "ok": True}

    def cmd_add_camera(self, **values):
        self.added = values
        return {"id": 2, "name": values.get("name")}

    def cmd_update_camera(self, camera_id, **values):
        self.updated = (int(camera_id), values)
        return {"id": int(camera_id), **values}

    def cmd_delete_camera(self, camera_id):
        self.deleted = int(camera_id)
        return {"id": int(camera_id), "removed": True}


def call(base, path, method="GET", token=TOKEN, forwarded=None):
    req = urllib.request.Request(base + path, method=method, data=b"" if method == "POST" else None)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if forwarded:
        req.add_header("X-Forwarded-For", forwarded)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.headers["Content-Type"], r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers["Content-Type"], e.read()


def test_api(tmp_path):
    tf = tmp_path / "token"
    tf.write_text(TOKEN)
    tf.chmod(0o600)
    t = [0.0]
    am = AlertManager(tmp_path / "d", Rules(notify=False), [], clock=lambda: t[0],
                      now=lambda: datetime(2026, 10, 13, 9, 0, 0).astimezone() + timedelta(seconds=t[0]))
    for s in range(4):
        t[0] = s
        am.motion(CAM, np.zeros((48, 64, 3), np.uint8), 3.0, (0.1, 0.1, 0.2, 0.2))
    t[0] = 20
    am.tick()
    d = FakeDaemon(am)
    api = ApiServer(ApiConfig(enabled=True, port=0, token_file=tf), d)
    api.start()
    base = f"http://127.0.0.1:{api.address[1]}"
    try:
        assert call(base, "/v1/status", token=None)[0] == 200  # neste PC não pede token
        assert call(base, "/v1/status", token=None, forwarded="203.0.113.9")[0] == 401
        assert call(base, "/v1/status", token="x" * 40, forwarded="203.0.113.9")[0] == 401
        code, _, body = call(base, "/v1/status")
        assert code == 200 and json.loads(body)["result"] == {"armed": True}
        assert json.loads(call(base, "/v1/disarm", "POST")[2])["result"] == {"armed": False} and not d.armed
        assert call(base, "/v1/disarm")[0] == 404  # método errado
        ev = json.loads(call(base, "/v1/events")[2])["result"]
        assert len(ev) == 1 and ev[0]["dvrWindow"]
        code, ctype, img = call(base, f"/v1/snapshot?id={ev[0]['id']}")
        assert code == 200 and ctype == "image/jpeg" and img[:2] == b"\xff\xd8"
        assert call(base, "/v1/snapshot?id=999")[0] == 404
        assert call(base, "/v1/events?limit=abc")[0] == 400
        code, ctype, img = call(base, "/v1/preview?id=1")
        assert code == 200 and ctype == "image/jpeg" and img.startswith(b"\xff\xd8")
        req = urllib.request.Request(
            base + "/v1/cameras/1/geometry", method="PUT",
            data=json.dumps({"tripwires": [{"name": "p", "line": [[0.5, 0], [0.5, 1]]}]}).encode(),
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert json.loads(r.read())["ok"] is True
        assert d.geometry[0] == 1
        req = urllib.request.Request(
            base + "/v1/cameras", method="POST",
            data=json.dumps({"name": "Varanda", "channel": 2}).encode(),
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert json.loads(r.read())["result"]["name"] == "Varanda"
        assert d.added["channel"] == 2
        req = urllib.request.Request(
            base + "/v1/cameras/2", method="PUT",
            data=json.dumps({"name": "Varanda norte"}).encode(),
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert json.loads(r.read())["ok"] is True
        assert d.updated[0] == 2
        req = urllib.request.Request(
            base + "/v1/cameras/2", method="DELETE",
            headers={"Authorization": f"Bearer {TOKEN}"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert json.loads(r.read())["result"]["removed"] is True
        assert d.deleted == 2
        assert json.loads(call(base, "/v1/test-notification", "POST")[2])["result"]["sent"] == 1
    finally:
        api.close()


def test_snapshot_path_rejects_outside_dir(tmp_path):
    am = AlertManager(tmp_path, Rules(), [])
    outside = tmp_path / "secret.jpg"
    outside.write_bytes(b"x")
    am._db.execute("INSERT INTO events (camera_id, camera_name, start_ts, peak_snapshot) VALUES (1,'c','2026-01-01T00:00:00',?)",
                   (str(outside),))
    am._db.commit()
    assert am.snapshot_path(1) is None


def test_web_page_is_public(tmp_path):
    tf = tmp_path / "token"
    tf.write_text(TOKEN)
    tf.chmod(0o600)
    am = AlertManager(tmp_path / "d", Rules(notify=False), [])
    api = ApiServer(ApiConfig(enabled=True, port=0, token_file=tf), FakeDaemon(am))
    api.start()
    try:
        code, ctype, body = call(f"http://127.0.0.1:{api.address[1]}", "/", token=None)
        assert code == 200 and ctype.startswith("text/html") and b"kTsentinel Guard" in body
        assert b"Zonas" in body and b"C\xc3\xa2meras" in body and b"Agenda" in body and TOKEN.encode() not in body
    finally:
        api.close()


def test_lockout_after_failures(tmp_path):
    tf = tmp_path / "token"
    tf.write_text(TOKEN)
    tf.chmod(0o600)
    am = AlertManager(tmp_path / "d", Rules(notify=False), [])
    api = ApiServer(ApiConfig(enabled=True, port=0, token_file=tf), FakeDaemon(am))
    api.start()
    base = f"http://127.0.0.1:{api.address[1]}"
    try:
        ext = "203.0.113.9"
        codes = [call(base, "/v1/status", token="x" * 40, forwarded=ext)[0] for _ in range(5)]
        assert codes == [401] * 5
        assert call(base, "/v1/status", token="x" * 40, forwarded=ext)[0] == 429
        assert call(base, "/v1/status", forwarded=ext)[0] == 429  # bloqueado mesmo com token certo
    finally:
        api.close()


def test_lockout_uses_forwarded_ip_from_local_proxy(tmp_path):
    tf = tmp_path / "token"
    tf.write_text(TOKEN)
    tf.chmod(0o600)
    am = AlertManager(tmp_path / "d", Rules(notify=False), [])
    api = ApiServer(ApiConfig(enabled=True, port=0, token_file=tf), FakeDaemon(am))
    api.start()
    base = f"http://127.0.0.1:{api.address[1]}"

    def hit(ip, token):
        req = urllib.request.Request(base + "/v1/status", headers={"Authorization": f"Bearer {token}", "X-Forwarded-For": ip})
        try:
            return urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code
    try:
        for _ in range(5):
            assert hit("203.0.113.9", "x" * 40) == 401
        assert hit("203.0.113.9", TOKEN) == 429
        assert hit("198.51.100.1", TOKEN) == 200  # outro IP externo não é afetado
    finally:
        api.close()


def test_machine_ips_includes_loopback_and_bind():
    ips = machine_ips("192.168.15.200")
    assert "127.0.0.1" in ips
    assert "192.168.15.200" in ips
