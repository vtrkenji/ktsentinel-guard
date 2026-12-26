"""Gera config.container.toml com caminhos da imagem (/config, /data)."""
import os
import sys
from pathlib import Path

import tomllib
import tomli_w

CONFIG_DIR = Path(os.environ.get("SENTINEL_CONFIG_DIR", "/config"))
DATA_DIR = Path(os.environ.get("SENTINEL_DATA_DIR", "/data"))
SRC = CONFIG_DIR / "config.toml"
DST = Path(os.environ.get("SENTINEL_GUARD_CONFIG", str(CONFIG_DIR / "config.container.toml")))

if not SRC.exists():
    print(f"config ausente: {SRC}", file=sys.stderr)
    sys.exit(2)

data = tomllib.loads(SRC.read_text(encoding="utf-8"))
g = data.setdefault("general", {})
g["data_dir"] = str(DATA_DIR)

api = data.setdefault("api", {})
# Host network no notebook mantém o bind do config (IP da LAN). Bridge usa SENTINEL_API_BIND=0.0.0.0.
bind = os.environ.get("SENTINEL_API_BIND", "").strip()
if bind:
    api["bind"] = bind
elif not api.get("bind"):
    api["bind"] = "0.0.0.0"
api["token_file"] = str(CONFIG_DIR / "api-token")

fcm = data.get("fcm")
if isinstance(fcm, dict) and fcm.get("service_account_file"):
    fcm["service_account_file"] = str(CONFIG_DIR / "fcm-service-account.json")

det = data.setdefault("detection", {})
if det.get("person_filter", True):
    det["person_model_dir"] = str(DATA_DIR / "models")
eye = os.environ.get("SENTINEL_EYE_URL", "").strip()
if eye:
    det["person_eye_url"] = eye

DST.write_text(tomli_w.dumps(data), encoding="utf-8")
DST.chmod(0o600)