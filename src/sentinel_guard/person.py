"""Filtro de pessoa. MobileNet-SSD local, ou o container do olho (YOLO) via HTTP."""
import json
import logging
import os
import urllib.error
import urllib.request
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger("sentinel_guard.person")

PERSON_CLASS = 15  # VOC: 15 = person
# Ônibus, carro, moto e trem. Bicicleta fica de fora: pode ser uma pessoa em cima.
VEHICLE_CLASSES = frozenset({6, 7, 14, 19})
# Pássaro, gato e cachorro. Na varanda isso não é presença.
ANIMAL_CLASSES = frozenset({3, 8, 12})
MODEL_FILES = ("deploy.prototxt", "mobilenet_iter_73000.caffemodel")
# Pessoa em pé é mais alta do que larga. Carro passando é o contrário.
MIN_PERSON_ASPECT = 1.2
MIN_PERSON_HEIGHT = 0.05
# Na varanda a pessoa ocupa um pedaço claro do quadro. Pássaro e sombra ficam menores.
PRESENCE_MIN_HEIGHT = 0.16
PRESENCE_CONFIDENCE = 0.6


def _iou(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1, y1 = max(ax, bx), max(ay, by)
    x2, y2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    if inter <= 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def person_boxes(detections, confidence: float) -> list:
    """Filtra detecções VOC (classe, score, x1, y1, x2, y2) e devolve caixas de pessoa.

    O MobileNet-SSD marca carro como pessoa com frequência. Uma caixa larga, ou
    uma pessoa em cima de um veículo com score parecido, não conta.
    """
    persons, vehicles, animals = [], [], []
    vehicle_floor = confidence * 0.7
    animal_floor = confidence * 0.45
    for cls, score, x1, y1, x2, y2 in detections:
        w, h = x2 - x1, y2 - y1
        if w <= 0 or h <= 0:
            continue
        box = (x1, y1, w, h)
        if cls in VEHICLE_CLASSES and score >= vehicle_floor:
            vehicles.append((score, box))
        elif cls in ANIMAL_CLASSES and score >= animal_floor:
            animals.append((score, box))
        elif cls == PERSON_CLASS and score >= confidence:
            persons.append((score, box))
    kept = []
    for score, box in persons:
        _, _, w, h = box
        if h < MIN_PERSON_HEIGHT or h < w * MIN_PERSON_ASPECT:
            continue
        if any(vscore >= score and _iou(box, vbox) >= 0.2 for vscore, vbox in vehicles):
            continue
        if any(ascore >= score * 0.55 and _iou(box, abox) >= 0.15 for ascore, abox in animals):
            continue
        kept.append((score, box))
    kept.sort(key=lambda item: item[0], reverse=True)
    return [box for _, box in kept]


def presence_person(box, motion_box) -> bool:
    """Presença na varanda: pessoa grande, em pé, em cima do movimento.

    Sombra e pássaro geram caixa pequena ou fora do bloco que se mexeu.
    """
    x, y, w, h = box
    if h < PRESENCE_MIN_HEIGHT or h < w * MIN_PERSON_ASPECT:
        return False
    if motion_box is None:
        return True
    cx, cy = x + w / 2, y + h / 2
    mx, my, mw, mh = motion_box
    inside = mx <= cx <= mx + mw and my <= cy <= my + mh
    return inside or _iou(box, motion_box) >= 0.1


def model_available(model_dir: Path) -> bool:
    return bool(model_dir) and all((Path(model_dir) / f).is_file() for f in MODEL_FILES)


def load_person_detector(model_dir: Path | None, confidence: float = 0.5, eye_url: str = ""):
    """Carrega o modelo. Devolve (detector, 'ok') ou (None, 'missing'|'error')."""
    url = (eye_url or os.environ.get("SENTINEL_EYE_URL", "")).strip()
    if url:
        try:
            det = RemotePersonDetector(url, confidence)
            det.ping()
            return det, "ok"
        except Exception as e:
            log.error("olho remoto indisponível em %s: %s", url, e)
            return None, "error"
    if not model_available(model_dir):
        return None, "missing"
    try:
        return PersonDetector(model_dir, confidence), "ok"
    except Exception as e:
        log.error("falha ao carregar modelo de pessoa: %s", e)
        return None, "error"


class RemotePersonDetector:
    """Mesma interface do PersonDetector; a inferência roda no container do olho."""

    def __init__(self, url: str, confidence: float = 0.5):
        self.url = url.rstrip("/")
        self.confidence = confidence

    def ping(self) -> None:
        with urllib.request.urlopen(self.url + "/health", timeout=3) as r:
            data = json.loads(r.read().decode())
        if not data.get("ok"):
            raise RuntimeError("olho sem modelo")

    def _persons(self, frame: np.ndarray, confidence: float) -> list:
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        if not ok:
            return []
        req = urllib.request.Request(
            f"{self.url}/detect?conf={confidence:.3f}",
            data=buf.tobytes(), method="POST",
            headers={"Content-Type": "image/jpeg"},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                data = json.loads(r.read().decode())
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            log.warning("olho remoto falhou: %s", e)
            return []
        boxes = []
        for p in data.get("persons") or []:
            boxes.append((float(p["x"]), float(p["y"]), float(p["w"]), float(p["h"])))
        return boxes

    def detect_all(self, frame: np.ndarray) -> list:
        return self._persons(frame, self.confidence)

    def detect(self, frame: np.ndarray, confidence: float | None = None):
        boxes = self._persons(frame, self.confidence if confidence is None else confidence)
        return boxes[0] if boxes else None


class PersonDetector:
    def __init__(self, model_dir: Path, confidence: float = 0.5):
        d = Path(model_dir)
        self.confidence = confidence
        self._net = cv2.dnn.readNetFromCaffe(str(d / MODEL_FILES[0]), str(d / MODEL_FILES[1]))

    def _detections(self, frame: np.ndarray):
        blob = cv2.dnn.blobFromImage(cv2.resize(frame, (300, 300)), 0.007843, (300, 300), 127.5)
        self._net.setInput(blob)
        found = []
        for det in self._net.forward()[0, 0]:
            x1, y1, x2, y2 = (float(np.clip(v, 0, 1)) for v in det[3:7])
            found.append((int(det[1]), float(det[2]), x1, y1, x2, y2))
        return found

    def detect_all(self, frame: np.ndarray) -> list:
        """Todas as pessoas acima da confiança, como (x, y, w, h) normalizados."""
        return person_boxes(self._detections(frame), self.confidence)

    def detect(self, frame: np.ndarray, confidence: float | None = None):
        """Devolve (x, y, w, h) normalizado da pessoa mais confiável, ou None."""
        boxes = person_boxes(self._detections(frame), self.confidence if confidence is None else confidence)
        return boxes[0] if boxes else None
