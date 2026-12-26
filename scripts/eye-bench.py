#!/usr/bin/env python3
"""Compara MobileNet-SSD e o olho YOLO nas fotos. Não treina nada."""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from sentinel_guard.person import PersonDetector, model_available  # noqa: E402


def yolo_detect(url: str, jpeg: bytes, conf: float) -> list:
    req = urllib.request.Request(
        f"{url.rstrip('/')}/detect?conf={conf:.3f}",
        data=jpeg, method="POST",
        headers={"Content-Type": "image/jpeg"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode()).get("persons") or []


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--snaps", required=True)
    p.add_argument("--mobilenet", required=True)
    p.add_argument("--eye", default="http://127.0.0.1:8770")
    p.add_argument("--conf", type=float, default=0.35)
    args = p.parse_args()
    snaps = sorted(Path(args.snaps).glob("*.jpg"))
    if not snaps:
        raise SystemExit("nenhum jpg em " + args.snaps)
    mb = None
    if model_available(Path(args.mobilenet)):
        try:
            mb = PersonDetector(Path(args.mobilenet), 0.5)
        except Exception as e:
            print("MobileNet indisponível neste OpenCV:", e)
    print(f"{'foto':<42} {'mb':>4} {'yolo':>4} {'ms':>6}  yolo_score")
    mb_hits = yolo_hits = 0
    for path in snaps:
        frame = cv2.imread(str(path))
        if frame is None:
            continue
        ok, buf = cv2.imencode(".jpg", frame)
        t0 = time.perf_counter()
        persons = yolo_detect(args.eye, buf.tobytes(), args.conf)
        ms = (time.perf_counter() - t0) * 1000
        mb_n = len(mb.detect_all(frame)) if mb else -1
        y_n = len(persons)
        mb_hits += mb_n > 0
        yolo_hits += y_n > 0
        score = f"{persons[0]['score']:.2f}" if persons else "-"
        print(f"{path.name:<42} {mb_n:4d} {y_n:4d} {ms:6.0f}  {score}")
    print(f"fotos={len(snaps)}  mobilenet_com_pessoa={mb_hits}  yolo_com_pessoa={yolo_hits}")


if __name__ == "__main__":
    main()
