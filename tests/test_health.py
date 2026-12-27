import urllib.error
from types import SimpleNamespace

from sentinel_guard.config import DetectionConfig, Rules
from sentinel_guard.health import HealthMonitor, internet_ok


class Cam:
    def __init__(self, id, name):
        self.id = id
        self.name = name


class Worker:
    def __init__(self, id, name, state="online", person_model="ok"):
        self.camera = Cam(id, name)
        self.state = state
        self.person_model = person_model


def make(workers, *, notify=True, eye_url="", model_dir=None, eye_ok=True, person_filter=None):
    t = [0.0]
    sent = []
    if person_filter is None:
        person_filter = bool(eye_url or model_dir)
    cfg = SimpleNamespace(
        rules=Rules(notify=notify),
        detection=DetectionConfig(
            person_filter=person_filter, person_eye_url=eye_url, person_model_dir=model_dir),
    )
    daemon = SimpleNamespace(
        cfg=cfg,
        workers=workers,
        _notifier_list=[lambda notice: sent.append(notice)],
    )
    mon = HealthMonitor(
        daemon, clock=lambda: t[0], startup_grace=10, camera_down_after=20,
        eye_down_after=15, eye_check=lambda url: eye_ok)
    return mon, t, sent, daemon


def wait_threads():
    import threading
    for th in threading.enumerate():
        if th is not threading.current_thread() and th.name == "health-notify":
            th.join(2)


def test_startup_grace_nao_avisa_camera_conectando():
    w = Worker(1, "Varanda", state="connecting")
    mon, t, sent, _ = make([w])
    t[0] = 5
    assert mon.check() == []
    wait_threads()
    assert sent == []


def test_camera_offline_avisa_depois_da_espera_e_avisa_quando_volta():
    w = Worker(2, "Varanda", state="online")
    mon, t, sent, _ = make([w])
    t[0] = 11
    assert mon.check() == []
    w.state = "offline"
    t[0] = 12
    mon.check()
    t[0] = 33
    notices = mon.check()
    wait_threads()
    assert [n.body for n in notices] == ["Câmera fora do ar: Varanda"]
    assert sent[0].kind == "health" and sent[0].camera_id == 2
    w.state = "online"
    t[0] = 40
    notices = mon.check()
    wait_threads()
    assert notices == []


def test_queda_curta_nao_avisa():
    w = Worker(1, "Camera 1", state="online")
    mon, t, sent, _ = make([w])
    t[0] = 11
    mon.check()
    w.state = "offline"
    t[0] = 12
    mon.check()
    w.state = "online"
    t[0] = 20
    assert mon.check() == []
    wait_threads()
    assert sent == []


def test_olho_fora_avisa_e_volta():
    w = Worker(1, "Camera 1")
    ok = {"v": True}
    mon, t, sent, daemon = make([w], eye_url="http://127.0.0.1:8770")
    mon._eye_check = lambda url: ok["v"]
    t[0] = 11
    mon.check()
    ok["v"] = False
    t[0] = 12
    mon.check()
    t[0] = 28
    notices = mon.check()
    wait_threads()
    assert notices[0].body.startswith("Olho de pessoa fora do ar")
    ok["v"] = True
    t[0] = 40
    notices = mon.check()
    wait_threads()
    assert notices == []


def test_internet_ok_usa_cache(monkeypatch):
    calls = {"n": 0}

    class Resp:
        status = 204
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def fake_open(url, timeout=3):
        calls["n"] += 1
        return Resp()

    monkeypatch.setattr("sentinel_guard.health.urllib.request.urlopen", fake_open)
    monkeypatch.setattr("sentinel_guard.health._internet_cache", {"at": 0.0, "ok": None})
    t = [100.0]
    assert internet_ok(now=lambda: t[0]) is True
    assert internet_ok(now=lambda: t[0]) is True
    assert calls["n"] == 1
    t[0] = 130.0
    assert internet_ok(now=lambda: t[0]) is True
    assert calls["n"] == 2


def test_internet_ok_http_4xx_ainda_e_internet(monkeypatch):
    def fake_open(url, timeout=3):
        raise urllib.error.HTTPError(url, 404, "no", hdrs=None, fp=None)

    monkeypatch.setattr("sentinel_guard.health.urllib.request.urlopen", fake_open)
    monkeypatch.setattr("sentinel_guard.health._internet_cache", {"at": 0.0, "ok": None})
    assert internet_ok(now=lambda: 1.0) is True


def test_camera_conectando_nao_avisa():
    w = Worker(1, "Varanda 2", state="connecting")
    mon, t, sent, _ = make([w])
    t[0] = 11
    mon.check()
    t[0] = 40
    assert mon.check() == []
    wait_threads()
    assert sent == []


def test_camera_nao_repete_aviso_na_mesma_hora():
    w = Worker(2, "Varanda", state="online")
    mon, t, sent, _ = make([w])
    t[0] = 11
    mon.check()
    w.state = "offline"
    t[0] = 12
    mon.check()
    t[0] = 33
    assert [n.body for n in mon.check()] == ["Câmera fora do ar: Varanda"]
    w.state = "online"
    t[0] = 40
    mon.check()
    w.state = "offline"
    t[0] = 41
    mon.check()
    t[0] = 70
    assert mon.check() == []
    wait_threads()
    assert [n.body for n in sent] == ["Câmera fora do ar: Varanda"]


def test_notify_false_nao_envia():
    w = Worker(1, "Varanda", state="offline")
    mon, t, sent, _ = make([w], notify=False)
    t[0] = 40
    assert mon.check() == []
    wait_threads()
    assert sent == []
