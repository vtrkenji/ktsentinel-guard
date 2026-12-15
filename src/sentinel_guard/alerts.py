import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import cv2

from .config import Rules
from .fcm import Notice

log = logging.getLogger("sentinel_guard.alerts")

DVR_PADDING = timedelta(seconds=15)


_KIND_LABEL = {"tripwire": "TRIPWIRE", "loiter": "LOITER", "motion": "MOVIMENTO"}


def _annotate(frame, bbox, kind: str | None = None):
    img = frame.copy()
    h, w = img.shape[:2]
    if bbox:
        x, y, bw, bh = bbox
        cv2.rectangle(img, (int(x * w), int(y * h)), (int((x + bw) * w), int((y + bh) * h)), (0, 180, 255), 2)
    if kind:
        text = _KIND_LABEL.get(kind, kind.upper())
        cv2.putText(img, text, (8, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 180, 255), 2, cv2.LINE_AA)
    return img


class AlertManager:
    """Segmenta movimento em eventos, aplica regras de notificação e guarda histórico.

    Cada evento guarda início/fim no relógio local (mesmo relógio exibido pelo DVR) para
    localizar o trecho na gravação do DVR.
    """

    def __init__(self, data_dir: Path, rules: Rules, notifiers, clock=time.monotonic, now=None):
        self.data_dir = Path(data_dir)
        (self.data_dir / "snapshots").mkdir(parents=True, exist_ok=True)
        self.rules = rules
        self.notifiers = notifiers  # callables (Notice) -> None
        self._clock = clock
        self._now = now or (lambda: datetime.now().astimezone())
        self._open: dict[int, dict] = {}
        self._last_notified: dict[int, float] = {}
        self._sent_times: list[float] = []
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.data_dir / "events.db", check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "camera_id INTEGER, camera_name TEXT, start_ts TEXT NOT NULL, end_ts TEXT, "
            "peak_area_pct REAL, snapshot TEXT, peak_snapshot TEXT, "
            "notified INTEGER DEFAULT 0, reason TEXT, error TEXT, person INTEGER DEFAULT 0)")
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(events)")}
        if "person" not in cols:
            self._db.execute("ALTER TABLE events ADD COLUMN person INTEGER DEFAULT 0")
        if "kind" not in cols:
            self._db.execute("ALTER TABLE events ADD COLUMN kind TEXT DEFAULT 'motion'")
        self._db.commit()

    # --- ciclo do evento ---
    def motion(self, camera, frame, area_pct: float, bbox, person: bool = False) -> None:
        """Chamado a cada frame com movimento sustentado."""
        now = self._clock()
        with self._lock:
            ev = self._open.get(camera.id)
            # Com require_person, lixo de compressão/carro/sombra não entra no histórico.
            if ev is None and self.rules.require_person and not person:
                return
            if ev is None:
                ts = self._now()
                snap = self.data_dir / "snapshots" / f"cam{camera.id}_{ts:%Y%m%d_%H%M%S}.jpg"
                cv2.imwrite(str(snap), _annotate(frame, bbox, "motion"), [cv2.IMWRITE_JPEG_QUALITY, 85])
                cur = self._db.execute(
                    "INSERT INTO events (camera_id, camera_name, start_ts, snapshot, peak_area_pct) "
                    "VALUES (?,?,?,?,?)",
                    (camera.id, camera.name, ts.isoformat(timespec="seconds"), str(snap), area_pct))
                self._db.commit()
                ev = self._open[camera.id] = {
                    "id": cur.lastrowid, "start": now, "last": now, "peak": area_pct, "decided": False,
                    "peak_frame": frame, "peak_bbox": bbox, "person": False, "camera": camera, "start_ts": ts}
            ev["last"] = now
            if person and not ev["person"]:
                ev.update(person=True, peak_frame=frame, peak_bbox=bbox)  # frame com a pessoa vira o pico
            elif area_pct > ev["peak"] and not ev["person"]:
                ev.update(peak=area_pct, peak_frame=frame, peak_bbox=bbox)
            ev["peak"] = max(ev["peak"], area_pct)
            # Presença (varanda) avisa no frame em que a pessoa confirma.
            # Movimento sem pessoa continua esperando min_event_seconds.
            presence = not camera.uses_behavior_only(self.rules.behavior_only)
            person_ready = ev["person"] or not self.rules.require_person
            long_enough = now - ev["start"] >= self.rules.min_event_seconds
            if not ev["decided"] and presence and person_ready and (ev["person"] or long_enough):
                ev["decided"] = True
                self._decide(ev, now)

    def rule_event(self, camera, frame, bbox, kind: str, label: str) -> None:
        """Evento instantâneo de regra de análise (kind: 'tripwire' ou 'loiter'); mesmas regras de notificação."""
        now = self._clock()
        with self._lock:
            ts = self._now()
            snap = self.data_dir / "snapshots" / f"cam{camera.id}_{ts:%Y%m%d_%H%M%S}_{kind}.jpg"
            cv2.imwrite(str(snap), _annotate(frame, bbox, kind), [cv2.IMWRITE_JPEG_QUALITY, 85])
            cur = self._db.execute(
                "INSERT INTO events (camera_id, camera_name, start_ts, end_ts, snapshot, peak_snapshot, person, kind) "
                "VALUES (?,?,?,?,?,?,1,?)",
                (camera.id, camera.name, ts.isoformat(timespec="seconds"), ts.isoformat(timespec="seconds"),
                 str(snap), str(snap), kind))
            self._db.commit()
            self._decide({"id": cur.lastrowid, "camera": camera, "person": True, "start_ts": ts,
                          "kind": kind, "label": label}, now)

    def prune(self) -> int:
        """Rotação estilo DVR: remove fotos/eventos além de keep_days e do teto de MB."""
        removed = 0
        root = self.data_dir / "snapshots"
        with self._lock:
            if self.rules.keep_days > 0:
                cutoff = (self._now() - timedelta(days=self.rules.keep_days)).isoformat()
                self._db.execute("DELETE FROM events WHERE start_ts < ?", (cutoff,))
                self._db.commit()
                limit = time.time() - self.rules.keep_days * 86400
                for f in root.glob("*.jpg"):
                    if f.stat().st_mtime < limit:
                        f.unlink(missing_ok=True)
                        removed += 1
            if self.rules.max_snapshots_mb > 0:
                files = sorted(root.glob("*.jpg"), key=lambda f: f.stat().st_mtime)
                total = sum(f.stat().st_size for f in files)
                cap = self.rules.max_snapshots_mb * 1024 * 1024
                for f in files:
                    if total <= cap:
                        break
                    total -= f.stat().st_size
                    f.unlink(missing_ok=True)
                    removed += 1
        if removed:
            log.info("limpeza: %d fotos antigas removidas", removed)
        return removed

    def tick(self) -> None:
        """Fecha eventos sem movimento há event_gap_seconds e faz a limpeza a cada hora."""
        now = self._clock()
        if now - getattr(self, "_last_prune", -3600) >= 3600:
            self._last_prune = now
            self.prune()
        with self._lock:
            for cid in [c for c, e in self._open.items() if now - e["last"] >= self.rules.event_gap_seconds]:
                self._close(cid)

    def close_all(self) -> None:
        with self._lock:
            for cid in list(self._open):
                self._close(cid)

    def _close(self, cid: int) -> None:
        ev = self._open.pop(cid)
        end_ts = ev["start_ts"] + timedelta(seconds=max(0.0, ev["last"] - ev["start"]))
        peak_snap = self.data_dir / "snapshots" / f"cam{cid}_{ev['start_ts']:%Y%m%d_%H%M%S}_peak.jpg"
        cv2.imwrite(str(peak_snap), _annotate(ev["peak_frame"], ev["peak_bbox"], ev.get("kind", "motion")),
                    [cv2.IMWRITE_JPEG_QUALITY, 85])
        sets = "end_ts=?, peak_area_pct=?, peak_snapshot=?, person=?"
        vals = [end_ts.isoformat(timespec="seconds"), ev["peak"], str(peak_snap), int(ev["person"])]
        if not ev["decided"]:
            long_enough = ev["last"] - ev["start"] >= self.rules.min_event_seconds
            sets += ", reason=?"
            if ev["camera"].uses_behavior_only(self.rules.behavior_only) and ev["person"] and long_enough:
                reason = "so_registro"
            else:
                reason = "sem_pessoa" if self.rules.require_person and not ev["person"] and long_enough else "curto"
            vals.append(reason)
        self._db.execute(f"UPDATE events SET {sets} WHERE id=?", (*vals, ev["id"]))
        self._db.commit()

    # --- regras ---
    def _decide(self, ev: dict, now: float) -> None:
        cam = ev["camera"]
        reason = None
        key = (cam.id, ev.get("kind", "motion"))
        last = self._last_notified.get(key)
        self._sent_times = [t for t in self._sent_times if now - t < 3600]
        if not self.rules.notify:
            reason = "somente_registro"
        elif last is not None and now - last < self.rules.cooldown_seconds:
            reason = "cooldown"
        elif len(self._sent_times) >= self.rules.max_notifications_per_hour:
            reason = "limite_hora"
        if reason:
            self._db.execute("UPDATE events SET reason=? WHERE id=?", (reason, ev["id"]))
            self._db.commit()
            return
        self._last_notified[key] = now
        self._sent_times.append(now)
        what = ev.get("label") or ("Pessoa detectada" if ev["person"] else "Movimento detectado")
        kind = ev.get("kind") or ("presence" if ev["person"] else "motion")
        notice = Notice(
            body=f"{what}: {cam.name} às {ev['start_ts']:%H:%M:%S}",
            kind=kind, camera_id=cam.id, camera_name=cam.name, event_id=ev["id"])
        threading.Thread(target=self._notify, args=(notice,), daemon=True).start()

    def _notify(self, notice: Notice) -> None:
        errors, ok = [], 0
        for n in self.notifiers:
            try:
                n(notice)
                ok += 1
            except Exception as e:
                log.error("notificação falhou: %s", e)
                errors.append(str(e)[:200])
        with self._lock:
            self._db.execute("UPDATE events SET notified=?, error=? WHERE id=?",
                             (1 if ok else 0, "; ".join(errors) or None, notice.event_id))
            self._db.commit()

    # --- consulta ---
    def list_events(self, limit: int = 50, since: str | None = None, only_notified: bool = False) -> list[dict]:
        q = ("SELECT id, camera_id, camera_name, start_ts, end_ts, peak_area_pct, snapshot, "
             "peak_snapshot, notified, reason, error, person, kind FROM events")
        args: list = []
        conds = []
        if since:
            conds.append("start_ts >= ?")
            args.append(since)
        if only_notified:
            conds.append("notified = 1")
        if conds:
            q += " WHERE " + " AND ".join(conds)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(q, args).fetchall()
        keys = ("id", "cameraId", "cameraName", "start", "end", "peakAreaPct", "snapshot",
                "peakSnapshot", "notified", "reason", "error", "person", "kind")
        out = []
        for r in rows:
            e = dict(zip(keys, r))
            e["person"] = bool(e["person"])
            e["dvrWindow"] = self._dvr_window(e["start"], e["end"])
            out.append(e)
        return out

    def snapshot_path(self, event_id: int, kind: str = "peak") -> Path | None:
        """Caminho do snapshot de um evento; só devolve arquivos dentro de data_dir/snapshots."""
        col = "peak_snapshot" if kind == "peak" else "snapshot"
        with self._lock:
            row = self._db.execute(f"SELECT {col} FROM events WHERE id=?", (event_id,)).fetchone()
        if not row or not row[0]:
            return None
        p = Path(row[0]).resolve()
        root = (self.data_dir / "snapshots").resolve()
        return p if p.is_file() and root in p.parents else None

    @staticmethod
    def _dvr_window(start: str, end: str | None):
        s = datetime.fromisoformat(start)
        e = datetime.fromisoformat(end) if end else s
        return [(s - DVR_PADDING).strftime("%H:%M:%S"), (e + DVR_PADDING).strftime("%H:%M:%S")]
