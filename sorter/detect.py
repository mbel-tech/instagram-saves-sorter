"""Find a named thing in a picture with YOLO-World, an open-vocabulary detector that runs on this PC (free).

You give it words ("fountain pen", "silk scarf") and pictures; it gives back boxes around what matches. Used to cut
each shopping product out of its carousel slide or video frame, so the product has a clear picture of its own.

Optional: needs the "products" extra (`py -m pip install -e ".[products]"`, which brings ultralytics, torch and
OpenAI's CLIP text encoder). Without it, nothing here runs and products get the whole slide as their picture. The
model (yolov8s-worldv2.pt, about 25 MB) downloads once from GitHub, the first time it is needed, into the
sorter's data folder.
"""
from __future__ import annotations

import importlib.util
import threading
from dataclasses import dataclass
from pathlib import Path

MODEL_FILE = "yolov8s-worldv2.pt"
MIN_SCORE = 0.05  # YOLO-World scores open-vocabulary words low; the best box per word is still usually right
_model = {}
_lock = threading.Lock()  # one picture at a time: the model is not safe to share between threads


@dataclass(frozen=True)
class Hit:
    image: int  # index into the pictures given
    box: tuple[float, float, float, float]  # x1, y1, x2, y2 in pixels
    score: float


def available() -> bool:
    return all(importlib.util.find_spec(m) is not None for m in ("ultralytics", "clip"))


def _load(model_dir: Path):
    if "m" not in _model:
        from ultralytics import YOLOWorld
        model_dir.mkdir(parents=True, exist_ok=True)
        _model["m"] = YOLOWorld(str(model_dir / MODEL_FILE))  # a full path: downloads there, not into the cwd
        _model["classes"] = None
    return _model["m"]


def find(images: list, words: list[str], model_dir: Path) -> dict[str, list[Hit]]:
    """For each word, its best box in each picture (PIL images) where it was found, best first.
    Words found nowhere are left out."""
    words = [w for w in dict.fromkeys(w.strip() for w in words) if w]
    if not images or not words:
        return {}
    best: dict[tuple[str, int], Hit] = {}
    with _lock:
        m = _load(model_dir)
        if _model.get("classes") != words:
            m.set_classes(words)
            _model["classes"] = list(words)
        for i, im in enumerate(images):
            res = m.predict(im.convert("RGB"), conf=MIN_SCORE, verbose=False)
            if not res:
                continue
            boxes = res[0].boxes
            for xyxy, conf, cls in zip(boxes.xyxy.tolist(), boxes.conf.tolist(), boxes.cls.tolist()):
                key = (words[int(cls)], i)
                if key not in best or conf > best[key].score:
                    best[key] = Hit(i, tuple(float(v) for v in xyxy), float(conf))
    out: dict[str, list[Hit]] = {}
    for (w, _i), hit in best.items():
        out.setdefault(w, []).append(hit)
    return {w: sorted(hits, key=lambda h: -h.score) for w, hits in out.items()}
