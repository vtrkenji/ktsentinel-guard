import numpy as np

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eye"))
from detector import decode


def test_yolo26_end2end_keeps_person_and_drops_car():
    # letterbox identity: scale=1, pad=0, frame 640x640
    out = np.zeros((1, 3, 6), np.float32)
    out[0, 0] = [100, 80, 180, 300, 0.9, 0]   # person
    out[0, 1] = [10, 10, 200, 80, 0.95, 2]    # car
    out[0, 2] = [0, 0, 0, 0, 0.0, 0]
    persons = decode(out, 0.35, 1.0, 0, 0, 640, 640)
    assert len(persons) == 1
    assert persons[0]["h"] > persons[0]["w"]


def test_classic_yolo_picks_person_class():
    # (1, 84, 2): two anchors, person score high on first
    out = np.zeros((1, 84, 2), np.float32)
    out[0, 0, 0] = 320  # cx
    out[0, 1, 0] = 320
    out[0, 2, 0] = 80
    out[0, 3, 0] = 200
    out[0, 4 + 0, 0] = 0.88  # person
    out[0, 0, 1] = 100
    out[0, 1, 1] = 100
    out[0, 2, 1] = 40
    out[0, 3, 1] = 40
    out[0, 4 + 2, 1] = 0.99  # car
    persons = decode(out, 0.35, 1.0, 0, 0, 640, 640)
    assert len(persons) == 1
    assert persons[0]["score"] > 0.8
