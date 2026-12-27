import json
import logging
import signal
import time
from datetime import datetime
import threading

from .alerts import AlertManager
from .camera import MAX_CAMERAS, validate_camera_name
from .config import (
    apply_geometry_overlay, apply_settings, current_settings, next_camera_id,
    parse_geometry, parse_window, read_cameras_overlay, resolve_camera_urls,
    validate_settings, write_cameras_overlay,
)
from .capture import CameraWorker
from .config import Config, ConfigError, load_config
from .fcm import FcmSender, Notice, NtfySender, with_retries
from .health import HealthMonitor, eye_healthy, internet_ok
from .paths import socket_path
from .person import model_available
from .server import SocketServer

log = logging.getLogger("sentinel_guard.daemon")


class Daemon:
    def __init__(self, config_path):
        self.config_path = config_path
        self.cfg: Config | None = None
        self.workers: list[CameraWorker] = []
        self.alerts: AlertManager | None = None
        self.armed = True
        self.schedule = []
        self.schedule_enabled = True
        # True = ligado na hora; False = desligado na hora; None = a agenda manda.
        self.override: bool | None = None
        self._window_open: bool | None = None
        self._in_window = False
        self._clock = datetime.now
        self._lock = threading.RLock()
        self._stop = threading.Event()

    def is_armed(self) -> bool:
        """Ligado se o manual forçou, ou se a agenda (quando ativa) está na janela."""
        with self._lock:
            return self._watching(self._clock())

    def _watching(self, now: datetime) -> bool:
        """Quem chama precisa já estar com self._lock. Atualiza armed nas bordas da agenda."""
        windows = self.schedule if self.schedule_enabled else []
        in_window = bool(windows) and any(w.active(now) for w in windows)
        self._in_window = in_window
        if windows:
            prev = self._window_open
            self._window_open = in_window
            if prev is not None and prev != in_window:
                if self.override is not None:
                    log.info("agenda %s; comando manual liberado", "entrou" if in_window else "saiu")
                self.override = None
                self.armed = in_window
                self._save_armed()
            elif self.override is None and self.armed != in_window:
                self.armed = in_window
                self._save_armed()
        if self.override is True:
            return True
        if self.override is False:
            return False
        if windows:
            return in_window
        return self.armed

    def _settings_file(self):
        return self.cfg.data_dir / "settings.json"

    def _schedule_file(self):
        return self.cfg.data_dir / "schedule.json"

    def _geometry_file(self):
        return self.cfg.data_dir / "geometry.json"

    def _person_model_ok(self) -> bool:
        url = (self.cfg.detection.person_eye_url or "").strip()
        if url:
            # O olho remoto é o modelo. Saúde ao vivo entra no /v1/status.
            return True
        return model_available(self.cfg.detection.person_model_dir)

    def _enforce_fail_closed(self) -> None:
        """Sem modelo, não há como confirmar pessoa: nenhum push de movimento/analytics."""
        if self.cfg.detection.person_filter and not self._person_model_ok():
            self.cfg.rules.require_person = True
            log.error("modelo de pessoa ausente em %s; fail-closed (rode scripts/download_models.sh)",
                      self.cfg.detection.person_model_dir)

    def _load_schedule(self):
        """Agenda salva pelo app (schedule.json) tem prioridade sobre [[schedule]] do config."""
        try:
            data = json.loads(self._schedule_file().read_text())
        except Exception:
            self.schedule_enabled = bool(self.cfg.schedule)
            return list(self.cfg.schedule)
        self.schedule_enabled = bool(data.get("enabled", True))
        return [parse_window(w) for w in data.get("windows", [])]


    # --- ciclo de vida ---
    def _state_file(self):
        return self.cfg.data_dir / "state.json"

    def _load_armed(self) -> None:
        try:
            data = json.loads(self._state_file().read_text())
            self.armed = bool(data["armed"])
            if "override" in data and data["override"] is not None:
                self.override = bool(data["override"])
            else:
                self.override = None
        except Exception:
            self.armed = self.cfg.armed
            self.override = True if self.armed else False

    def _save_armed(self) -> None:
        self._state_file().write_text(json.dumps({"armed": self.armed, "override": self.override}))

    def _notifiers(self):
        out = []
        if self.cfg.fcm.enabled:
            sender = FcmSender(self.cfg.fcm)
            out.append(lambda notice, sender=sender: with_retries(lambda: sender.send(notice)))
        if self.cfg.ntfy.enabled:
            ntfy = NtfySender(self.cfg.ntfy.url)
            title = self.cfg.fcm.title
            out.append(lambda notice, ntfy=ntfy, title=title: with_retries(
                lambda: ntfy.send(notice.body, title)))
        if not out:
            log.warning("nenhum canal de notificação configurado")
        return out

    def start_workers(self) -> None:
        with self._lock:
            self.cfg = load_config(self.config_path)
            self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
            try:
                apply_settings(self.cfg, validate_settings(json.loads(self._settings_file().read_text())))
            except FileNotFoundError:
                pass
            except Exception as e:
                log.error("settings.json ignorado: %s", e)
            try:
                apply_geometry_overlay(self.cfg)
            except Exception as e:
                log.error("geometry.json ignorado: %s", e)
            self._enforce_fail_closed()
            self._load_armed()
            self._window_open = None
            self.schedule = self._load_schedule()
            watching = self._watching(self._clock())
            self._notifier_list = self._notifiers()
            self.alerts = AlertManager(self.cfg.data_dir, self.cfg.rules, self._notifier_list)
            self.workers = [
                CameraWorker(c, self.cfg.detection, self.alerts, self.is_armed)
                for c in self.cfg.cameras if c.is_active]
            for i, w in enumerate(self.workers):
                if i:
                    time.sleep(2.0)
                w.start()
            log.info("%d câmera(s) ativa(s); armado=%s vigiando=%s", len(self.workers), self.armed, watching)

    def stop_workers(self) -> None:
        with self._lock:
            for w in self.workers:
                w.stop()
            for w in self.workers:
                w.join(timeout=10)
            self.workers = []
            if self.alerts:
                self.alerts.close_all()

    def run(self) -> int:
        self.start_workers()
        server = SocketServer(socket_path(), self)
        server.start()
        api = None
        if self.cfg.api.enabled:
            from .api import ApiServer
            api = ApiServer(self.cfg.api, self)
            api.start()
        health = HealthMonitor(self)
        threading.Thread(target=health.loop, args=(self._stop,), daemon=True, name="health").start()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: self._stop.set())
        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, lambda *_: self._safe_reload())
        log.info("daemon pronto em %s", server.path)
        self._stop.wait()
        server.close()
        if api:
            api.close()
        self.stop_workers()
        return 0

    def _safe_reload(self):
        try:
            self.cmd_reload_config()
        except Exception as e:
            log.error("reload falhou: %s", e)

    # --- comandos do socket ---
    def cmd_status(self):
        with self._lock:
            r, d = self.cfg.rules, self.cfg.detection
            cams = self._camera_statuses()
            person_filter = d.person_filter
            eye_url = (d.person_eye_url or "").strip()
            model_dir = d.person_model_dir
            behavior_only = r.behavior_only
            notify = r.notify
            fcm_on = self.cfg.fcm.enabled
            ntfy_on = self.cfg.ntfy.enabled
            cameras_cfg = list(self.cfg.cameras)
            watching = self.is_armed()
            armed = self.armed
            override = self.override
            in_window = self._in_window
            require_person = r.require_person
        if person_filter:
            if eye_url:
                person_model = "ok" if eye_healthy(eye_url) else "error"
            else:
                person_model = "ok" if model_available(model_dir) else "missing"
            if any(c.get("personModel") == "error" for c in cams):
                person_model = "error"
        else:
            person_model = "off"
        warnings = []
        if person_model == "missing":
            warnings.append("O modelo de pessoa não está instalado. Os avisos de pessoa ficam pausados.")
        elif person_model == "error":
            warnings.append("O olho de pessoa está fora do ar. A confirmação de pessoa falhou.")
        if behavior_only and not any(c.analytics for c in cameras_cfg if c.is_active):
            warnings.append("Só permanência e entrada está ligado, mas nenhuma câmera tem linha ou tempo de permanência.")
        if watching and not any(c.get("state") == "online" for c in cams):
            warnings.append("A vigia está armada, mas nenhuma câmera está no ar.")
        if notify and not fcm_on and not ntfy_on:
            warnings.append("Os avisos estão ligados, mas o envio para o celular não está configurado.")
        online_net = internet_ok()
        if not online_net:
            warnings.append("O notebook está sem internet. Os avisos não saem de casa.")
        return {
            "armed": armed, "scheduleActive": watching,
            "manualOverride": override, "inWindow": in_window,
            "notify": notify, "requirePerson": require_person, "behaviorOnly": behavior_only,
            "personFilter": person_filter, "personModel": person_model,
            "cameras": cams, "warnings": warnings,
            "fcmConfigured": fcm_on, "ntfyConfigured": ntfy_on,
            "internet": online_net,
            "eye": "ok" if person_model == "ok" else person_model,
            "eyeRemote": bool(eye_url),
        }

    def _camera_statuses(self):
        by_id = {w.camera.id: w.status() for w in self.workers}
        out = []
        for c in self.cfg.cameras:
            if c.id in by_id:
                out.append(by_id[c.id])
            else:
                out.append({**c.to_json(),
                            "state": "inactive" if not c.is_active else "offline",
                            "lastFrameAgeSeconds": None,
                            "lastError": None if not c.is_active else "câmera ainda não iniciou",
                            "reconnects": 0, "motionEvents": 0,
                            "usingSecondary": bool(c.rtsp_url_secondary),
                            "personModel": "off", "analytics": c.analytics})
        return out

    def cmd_get_schedule(self):
        with self._lock:
            return {"enabled": self.schedule_enabled,
                    "windows": [{"days": list(w.days), "start": w.start.strftime("%H:%M"),
                                 "end": w.end.strftime("%H:%M")} for w in self.schedule]}

    def cmd_set_schedule(self, windows, enabled=True):
        """windows: [{"days":[0..6],"start":"HH:MM","end":"HH:MM"}]; 0=segunda."""
        if not isinstance(windows, list) or len(windows) > 20:
            raise ValueError("windows deve ser uma lista com até 20 itens")
        parsed = [parse_window(w) for w in windows]
        with self._lock:
            data = [{"days": list(w.days), "start": w.start.strftime("%H:%M"), "end": w.end.strftime("%H:%M")}
                    for w in parsed]
            turned = bool(enabled)
            if turned != self.schedule_enabled:
                self.override = None
            self._schedule_file().write_text(json.dumps({"enabled": turned, "windows": data}))
            self.schedule_enabled = turned
            self.schedule = parsed
            self._window_open = None
            if turned and self.override is None and parsed:
                self.armed = any(w.active(self._clock()) for w in parsed)
            self._save_armed()
            log.info("agenda %s (%d janela(s))", "ligada" if turned else "desligada", len(parsed))
        return self.cmd_get_schedule()

    def cmd_get_settings(self):
        with self._lock:
            return current_settings(self.cfg)

    def cmd_set_settings(self, values):
        """Salva ajustes do app em settings.json (sobrepõem o config.toml)."""
        if not isinstance(values, dict):
            raise ValueError("values deve ser um objeto")
        new = validate_settings(values)
        with self._lock:
            before = current_settings(self.cfg)
            try:
                saved = json.loads(self._settings_file().read_text())
            except Exception:
                saved = {}
            saved.update(new)
            self._settings_file().write_text(json.dumps(saved))
            apply_settings(self.cfg, new)
            self._enforce_fail_closed()
            # Rules é compartilhado com o AlertManager; só detecção exige reiniciar as câmeras.
            if self.alerts:
                self.alerts.rules = self.cfg.rules
            changed_detection = any(before[k] != current_settings(self.cfg)[k]
                                    for k in new if k in ("sensitivity", "personMinHits"))
        if changed_detection:
            self.cmd_reload_config()
        return self.cmd_get_settings()

    def cmd_arm(self):
        with self._lock:
            self.override = True
            self.armed = True
            self._save_armed()
            log.info("armado manualmente; vigia agora, a agenda não segura")
            return {"armed": True, "scheduleActive": True}

    def cmd_disarm(self):
        with self._lock:
            self.override = False
            self.armed = False
            self._save_armed()
            log.info("desarmado manualmente; parado até o próximo horário da agenda ou um novo armar")
            return {"armed": False, "scheduleActive": False}

    def cmd_list_cameras(self):
        return [c.to_json() for c in self.cfg.cameras]

    def _reload_cameras(self) -> None:
        if self.workers or self.alerts is not None:
            self.cmd_reload_config()
            return
        self.cfg = load_config(self.config_path)
        try:
            apply_geometry_overlay(self.cfg)
        except Exception as e:
            log.error("geometry.json ignorado: %s", e)

    def _overlay_entry(self, cam) -> dict:
        entry = {"id": cam.id, "name": cam.name, "rtsp_url": cam.rtsp_url,
                 "rtsp_url_secondary": cam.rtsp_url_secondary, "is_active": cam.is_active}
        if cam.behavior_only is not None:
            entry["behavior_only"] = cam.behavior_only
        return entry

    def cmd_add_camera(self, **values):
        """Cadastra câmera em cameras.json. Canal do DVR copia usuário/senha da câmera modelo."""
        try:
            name = validate_camera_name(values.get("name"))
        except ValueError as e:
            raise ValueError(str(e)) from e
        with self._lock:
            if len(self.cfg.cameras) >= MAX_CAMERAS:
                raise ValueError(f"no máximo {MAX_CAMERAS} câmeras")
            try:
                url, url2 = resolve_camera_urls(self.cfg, values)
            except ConfigError as e:
                raise ValueError(str(e)) from e
            cid = next_camera_id(self.cfg)
            active = bool(values.get("is_active", values.get("isActive", True)))
            bo = values.get("behavior_only", values.get("behaviorOnly", False))
            if bo is not None and not isinstance(bo, bool):
                raise ValueError("behavior_only deve ser true/false")
            overlay = read_cameras_overlay(self.cfg)
            overlay["deleted"] = [i for i in overlay["deleted"] if i != cid]
            overlay["cameras"] = [c for c in overlay["cameras"] if int(c.get("id", -1)) != cid]
            entry = {"id": cid, "name": name, "rtsp_url": url, "rtsp_url_secondary": url2,
                     "is_active": active}
            if bo is not None:
                entry["behavior_only"] = bo
            overlay["cameras"].append(entry)
            write_cameras_overlay(self.cfg, overlay)
            log.info("câmera %d (%s) adicionada", cid, name)
        self._reload_cameras()
        cam = next(c for c in self.cfg.cameras if c.id == cid)
        return cam.to_json()

    def cmd_update_camera(self, camera_id, **values):
        cid = int(camera_id)
        with self._lock:
            cam = next((c for c in self.cfg.cameras if c.id == cid), None)
            if cam is None:
                raise ValueError(f"câmera {cid} desconhecida")
            overlay = read_cameras_overlay(self.cfg)
            try:
                if "name" in values and values["name"] is not None:
                    cam.name = validate_camera_name(values["name"])
                if any(k in values for k in ("rtsp_url", "rtspUrl", "rtsp_url_secondary", "rtspUrlSecondary",
                                             "channel", "dvrChannel", "copy_from", "copyFrom")):
                    cam.rtsp_url, cam.rtsp_url_secondary = resolve_camera_urls(self.cfg, values, existing=cam)
            except (ConfigError, ValueError) as e:
                raise ValueError(str(e)) from e
            if "is_active" in values or "isActive" in values:
                cam.is_active = bool(values.get("is_active", values.get("isActive")))
            if "behavior_only" in values or "behaviorOnly" in values:
                bo = values.get("behavior_only", values.get("behaviorOnly"))
                if bo is not None and not isinstance(bo, bool):
                    raise ValueError("behavior_only deve ser true/false")
                cam.behavior_only = bo
            overlay["deleted"] = [i for i in overlay["deleted"] if i != cid]
            overlay["cameras"] = [c for c in overlay["cameras"] if int(c.get("id", -1)) != cid]
            overlay["cameras"].append(self._overlay_entry(cam))
            write_cameras_overlay(self.cfg, overlay)
            log.info("câmera %d (%s) atualizada", cid, cam.name)
        self._reload_cameras()
        cam = next(c for c in self.cfg.cameras if c.id == cid)
        return cam.to_json()

    def cmd_delete_camera(self, camera_id):
        cid = int(camera_id)
        with self._lock:
            cam = next((c for c in self.cfg.cameras if c.id == cid), None)
            if cam is None:
                raise ValueError(f"câmera {cid} desconhecida")
            overlay = read_cameras_overlay(self.cfg)
            overlay["cameras"] = [c for c in overlay["cameras"] if int(c.get("id", -1)) != cid]
            if cid not in overlay["deleted"]:
                overlay["deleted"].append(cid)
            write_cameras_overlay(self.cfg, overlay)
            geo_path = self._geometry_file()
            try:
                geo = json.loads(geo_path.read_text())
                if str(cid) in geo:
                    geo.pop(str(cid), None)
                    geo_path.write_text(json.dumps(geo))
            except Exception:
                pass
            log.info("câmera %d (%s) removida", cid, cam.name)
        self._reload_cameras()
        return {"id": cid, "removed": True}

    def cmd_preview(self, camera_id):
        cid = int(camera_id)
        with self._lock:
            w = next((x for x in self.workers if x.camera.id == cid), None)
        if w is None:
            raise ValueError(f"câmera {cid} não está ativa")
        jpeg = w.preview_jpeg()
        if not jpeg:
            raise RuntimeError("sem frame; câmera offline ou ainda conectando")
        return jpeg

    def cmd_set_geometry(self, camera_id, values):
        cid = int(camera_id)
        geo = parse_geometry(values, cid)
        with self._lock:
            cam = next((c for c in self.cfg.cameras if c.id == cid), None)
            if cam is None:
                raise ValueError(f"câmera {cid} desconhecida")
            if (geo["tripwires"] or geo["loiter_seconds"]) and not self.cfg.detection.person_filter:
                raise ValueError("tripwire/loiter exigem [detection].person_filter = true")
            try:
                saved = json.loads(self._geometry_file().read_text())
            except Exception:
                saved = {}
            saved[str(cid)] = {
                "ignore_zones": geo["ignore_zones"], "include_zones": geo["include_zones"],
                "tripwires": geo["tripwires"], "loiter_seconds": geo["loiter_seconds"],
                "loiter_zone": geo["loiter_zone"],
            }
            if "behavior_only" in geo:
                if geo["behavior_only"] is None:
                    saved[str(cid)].pop("behavior_only", None)
                else:
                    saved[str(cid)]["behavior_only"] = geo["behavior_only"]
            path = self._geometry_file()
            path.write_text(json.dumps(saved))
            path.chmod(0o600)
            cam.apply_geometry(geo)
        self._restart_worker(cid)
        return cam.to_json()

    def _restart_worker(self, cam_id: int) -> None:
        """Reinicia só a câmera que já estava rodando; sem worker, o próximo start_workers lê geometry.json."""
        with self._lock:
            old = [w for w in self.workers if w.camera.id == cam_id]
            if not old:
                return
            self.workers = [w for w in self.workers if w.camera.id != cam_id]
            cam = next(c for c in self.cfg.cameras if c.id == cam_id)
        for w in old:
            w.stop()
        for w in old:
            w.join(timeout=10)
        if not cam.is_active or self.alerts is None:
            return
        w = CameraWorker(cam, self.cfg.detection, self.alerts, self.is_armed)
        w.start()
        with self._lock:
            self.workers.append(w)

    def cmd_list_events(self, limit=50, since=None, only_notified=False):
        return self.alerts.list_events(int(limit), since, bool(only_notified))

    cmd_list_alerts = cmd_list_events

    def cmd_test_notification(self):
        if not self._notifier_list:
            raise RuntimeError("nenhum canal de notificação configurado")
        notice = Notice(body="Teste do kTsentinel Guard", kind="test", camera_name="teste")
        for n in self._notifier_list:
            n(notice)
        return {"sent": len(self._notifier_list)}

    def cmd_reload_config(self):
        self.stop_workers()
        self.start_workers()
        return {"cameras": len(self.workers)}
