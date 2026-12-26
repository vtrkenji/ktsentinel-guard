"""YOLO nano em ONNX. Aceita saída clássica (1, 84, 8400) ou YOLO26 ponta a ponta (1, N, 6)."""
from __future__ import annotations

import numpy as np

PERSON_CLASS = 0  # COCO
INPUT_SIZE = 640


def letterbox(bgr: np.ndarray, size: int = INPUT_SIZE):
    import cv2

    h, w = bgr.shape[:2]
    scale = min(size / h, size / w)
    nh, nw = int(round(h * scale)), int(round(w * scale))
    resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((size, size, 3), 114, np.uint8)
    top, left = (size - nh) // 2, (size - nw) // 2
    canvas[top:top + nh, left:left + nw] = resized
    rgb = canvas[:, :, ::-1].astype(np.float32) / 255.0
    blob = np.transpose(rgb, (2, 0, 1))[None]
    return blob, scale, left, top


def _xyxy_to_norm(x1, y1, x2, y2, scale, pad_x, pad_y, width, height):
    x1 = (x1 - pad_x) / scale
    y1 = (y1 - pad_y) / scale
    x2 = (x2 - pad_x) / scale
    y2 = (y2 - pad_y) / scale
    x1, x2 = np.clip([x1, x2], 0, width - 1)
    y1, y2 = np.clip([y1, y2], 0, height - 1)
    w, h = max(0.0, x2 - x1), max(0.0, y2 - y1)
    if w <= 1 or h <= 1:
        return None
    return (float(x1 / width), float(y1 / height), float(w / width), float(h / height))


def _nms(boxes, scores, iou_thr=0.45):
    if len(boxes) == 0:
        return []
    order = np.argsort(scores)[::-1]
    keep = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(boxes[i][0], boxes[rest, 0])
        yy1 = np.maximum(boxes[i][1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i][2], boxes[rest, 2])
        yy2 = np.minimum(boxes[i][3], boxes[rest, 3])
        inter = np.maximum(0, xx2 - xx1) * np.maximum(0, yy2 - yy1)
        area_i = (boxes[i][2] - boxes[i][0]) * (boxes[i][3] - boxes[i][1])
        area_r = (boxes[rest, 2] - boxes[rest, 0]) * (boxes[rest, 3] - boxes[rest, 1])
        iou = inter / np.maximum(area_i + area_r - inter, 1e-6)
        order = rest[iou < iou_thr]
    return keep


def decode(output: np.ndarray, conf: float, scale, pad_x, pad_y, width, height) -> list[dict]:
    """Devolve pessoas: {x,y,w,h,score} normalizados 0..1."""
    arr = np.asarray(output)
    if arr.ndim == 3:
        arr = arr[0]
    persons = []
    if arr.ndim == 2 and arr.shape[-1] == 6:
        for x1, y1, x2, y2, score, cls in arr:
            if float(score) < conf or int(cls) != PERSON_CLASS:
                continue
            box = _xyxy_to_norm(x1, y1, x2, y2, scale, pad_x, pad_y, width, height)
            if box:
                persons.append({"x": box[0], "y": box[1], "w": box[2], "h": box[3], "score": float(score)})
        persons.sort(key=lambda p: p["score"], reverse=True)
        return persons

    # Clássico: (84, 8400) ou (8400, 84) — xywh + 80 classes COCO.
    if arr.shape[0] == 84:
        arr = arr.T
    boxes, scores = [], []
    for row in arr:
        cls_scores = row[4:]
        cls = int(np.argmax(cls_scores))
        score = float(cls_scores[cls])
        if cls != PERSON_CLASS or score < conf:
            continue
        cx, cy, w, h = (float(v) for v in row[:4])
        boxes.append([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2])
        scores.append(score)
    if not boxes:
        return []
    boxes_a = np.asarray(boxes, np.float32)
    scores_a = np.asarray(scores, np.float32)
    for i in _nms(boxes_a, scores_a):
        x1, y1, x2, y2 = boxes_a[i]
        box = _xyxy_to_norm(x1, y1, x2, y2, scale, pad_x, pad_y, width, height)
        if box:
            persons.append({"x": box[0], "y": box[1], "w": box[2], "h": box[3], "score": float(scores_a[i])})
    persons.sort(key=lambda p: p["score"], reverse=True)
    return persons


class YoloEye:
    def __init__(self, model_path: str, confidence: float = 0.25):
        import onnxruntime as ort

        self.confidence = confidence
        self._sess = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
        self._input = self._sess.get_inputs()[0].name

    def detect_bgr(self, frame: np.ndarray, confidence: float | None = None) -> list[dict]:
        h, w = frame.shape[:2]
        blob, scale, pad_x, pad_y = letterbox(frame)
        out = self._sess.run(None, {self._input: blob})[0]
        return decode(out, self.confidence if confidence is None else confidence,
                      scale, pad_x, pad_y, w, h)
