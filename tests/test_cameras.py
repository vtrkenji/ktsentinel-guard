import json

import pytest

from sentinel_guard.camera import dvr_channel, redact_url, retarget_dvr_url
from sentinel_guard.config import ConfigError, load_config
from sentinel_guard.daemon import Daemon

TOPIC = "sentinel_" + "a" * 32
DVR = "rtsp://192.168.0.10:554/user=admin&password=secret&channel=1&stream=0.sdp"
DVR2 = "rtsp://192.168.0.10:554/user=admin&password=secret&channel=1&stream=1.sdp"


def write_cfg(tmp_path, extra=""):
    p = tmp_path / "config.toml"
    p.write_text(
        f'[general]\ndata_dir = "{tmp_path.as_posix()}/data"\n'
        "[detection]\nperson_filter = true\n"
        f'[fcm]\nproject_id = "p"\nservice_account_file = "~/x.json"\ntopic = "{TOPIC}"\n'
        "[[cameras]]\nid = 1\nname = \"Quintal\"\n"
        f'rtsp_url = "{DVR}"\nrtsp_url_secondary = "{DVR2}"\n'
        + extra
    )
    p.chmod(0o600)
    (tmp_path / "data").mkdir()
    return p


def test_retarget_keeps_credentials_and_changes_channel():
    assert dvr_channel(DVR) == 1
    out = retarget_dvr_url(DVR, 2)
    assert "channel=2" in out and "password=secret" in out and "stream=0" in out
    assert "secret" not in redact_url(out)
    with pytest.raises(ValueError, match="channel"):
        retarget_dvr_url("rtsp://h/x", 2)


def test_overlay_adds_camera_without_exposing_password(tmp_path):
    p = write_cfg(tmp_path)
    overlay = tmp_path / "data" / "cameras.json"
    overlay.write_text(json.dumps({"cameras": [{
        "id": 2, "name": "Varanda",
        "rtsp_url": DVR.replace("channel=1", "channel=2"),
        "rtsp_url_secondary": DVR2.replace("channel=1", "channel=2"),
        "is_active": True, "behavior_only": False,
    }]}))
    overlay.chmod(0o600)
    cfg = load_config(p)
    assert [c.name for c in cfg.cameras] == ["Quintal", "Varanda"]
    assert cfg.cameras[1].behavior_only is False
    assert "secret" not in str(cfg.cameras[1].to_json())
    assert cfg.cameras[1].to_json()["dvrChannel"] == 2


def test_add_camera_by_dvr_channel_and_draw_ready(tmp_path):
    p = write_cfg(tmp_path)
    d = Daemon(p)
    d.cfg = load_config(p)
    d.workers, d.alerts = [], None
    out = d.cmd_add_camera(name="Varanda", channel=2, copyFrom=1)
    assert out["id"] == 2 and out["name"] == "Varanda" and out["dvrChannel"] == 2
    assert out["behaviorOnly"] is False
    assert "secret" not in str(out)
    saved = json.loads((tmp_path / "data" / "cameras.json").read_text())
    assert "channel=2" in saved["cameras"][0]["rtsp_url"]
    assert "password=secret" in saved["cameras"][0]["rtsp_url"]
    geo = d.cmd_set_geometry(2, {"include_zones": [[[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]]})
    assert geo["includeZones"]
    again = load_config(p)
    assert any(c.id == 2 and c.name == "Varanda" for c in again.cameras)


def test_add_camera_full_url_and_reject_bad(tmp_path):
    p = write_cfg(tmp_path)
    d = Daemon(p)
    d.cfg = load_config(p)
    d.workers, d.alerts = [], None
    out = d.cmd_add_camera(name="Garagem", rtspUrl="rtsp://cam/live")
    assert out["id"] == 2 and out["dvrChannel"] is None
    with pytest.raises(ValueError, match="RTSP"):
        d.cmd_add_camera(name="X", rtspUrl="http://nope")
    with pytest.raises(ValueError, match="nome"):
        d.cmd_add_camera(name="", channel=3)


def test_update_and_delete_camera(tmp_path):
    p = write_cfg(tmp_path)
    d = Daemon(p)
    d.cfg = load_config(p)
    d.workers, d.alerts = [], None
    d.cmd_add_camera(name="Varanda", channel=2)
    upd = d.cmd_update_camera(2, name="Varanda sul", channel=3)
    assert upd["name"] == "Varanda sul" and upd["dvrChannel"] == 3
    d.cmd_delete_camera(1)
    names = [c.name for c in load_config(p).cameras]
    assert names == ["Varanda sul"]
    with pytest.raises(ConfigError):
        load_config(tmp_path / "missing.toml")
