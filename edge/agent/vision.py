"""YOLO pose (+tracking) and object detection wrapper. One Detector per camera (it holds tracker state)."""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from .types import Detection, FrameResult, Person

log = logging.getLogger("examguard.vision")
_HERE = Path(__file__).parent


def pick_device(device: str) -> str:
    if device != "auto":
        return device
    try:
        import torch
        if torch.cuda.is_available():
            return "cuda:0"
        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            return "mps"
    except Exception:  # noqa: BLE001
        pass
    return "cpu"


def _nms(boxes: np.ndarray, scores: np.ndarray, iou: float = 0.5) -> list[int]:
    order = scores.argsort()[::-1]
    keep = []
    while order.size:
        i = order[0]
        keep.append(int(i))
        xx1 = np.maximum(boxes[i, 0], boxes[order[1:], 0])
        yy1 = np.maximum(boxes[i, 1], boxes[order[1:], 1])
        xx2 = np.minimum(boxes[i, 2], boxes[order[1:], 2])
        yy2 = np.minimum(boxes[i, 3], boxes[order[1:], 3])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        area = lambda b: (b[..., 2] - b[..., 0]) * (b[..., 3] - b[..., 1])  # noqa: E731
        ovr = inter / (area(boxes[i]) + area(boxes[order[1:]]) - inter + 1e-9)
        order = order[1:][ovr <= iou]
    return keep


class Detector:
    def __init__(self, models_cfg: dict, wanted_classes: list[str]) -> None:
        from ultralytics import YOLO

        self.cfg = models_cfg
        self.device = pick_device(models_cfg.get("device", "auto"))
        self.pose = YOLO(models_cfg["pose"])
        self.obj = YOLO(models_cfg["objects"]) if models_cfg.get("objects") else None
        tracker = models_cfg.get("tracker", "bytetrack_exam.yaml")
        self.tracker = str(_HERE / tracker) if (_HERE / tracker).exists() else tracker
        self.obj_ids: list[int] = []
        if self.obj is not None:
            names = self.obj.names
            self.obj_ids = [i for i, n in names.items() if n in wanted_classes]
            missing = set(wanted_classes) - {names[i] for i in self.obj_ids}
            if missing:
                log.warning("Object model has no classes named %s", sorted(missing))
        log.info("Detector ready on %s (pose=%s, objects=%s)", self.device, models_cfg["pose"], models_cfg.get("objects"))

    def process(self, frame: np.ndarray, t: float) -> FrameResult:
        h, w = frame.shape[:2]
        c = self.cfg
        r = self.pose.track(frame, persist=True, tracker=self.tracker, conf=c.get("person_conf", 0.35),
                            imgsz=c.get("imgsz", 1280), device=self.device, verbose=False, classes=[0])[0]
        persons: list[Person] = []
        if r.boxes is not None and r.boxes.id is not None and len(r.boxes):
            ids = r.boxes.id.int().cpu().tolist()
            xyxy = r.boxes.xyxy.cpu().numpy()
            conf = r.boxes.conf.cpu().numpy()
            kp = r.keypoints.data.cpu().numpy() if r.keypoints is not None else np.zeros((len(ids), 17, 3))
            for i, tid in enumerate(ids):
                persons.append(Person(int(tid), xyxy[i], float(conf[i]), kp[i]))
        objects = self._objects(frame) if self.obj_ids else []
        return FrameResult(t=t, width=w, height=h, persons=persons, objects=objects)

    def _objects(self, frame: np.ndarray) -> list[Detection]:
        c = self.cfg
        nx, ny = (c.get("tiles") or [1, 1])[:2]
        h, w = frame.shape[:2]
        crops, offsets = [], []
        if nx * ny <= 1:
            crops, offsets = [frame], [(0, 0)]
        else:
            # 20 % overlap so objects on tile edges are kept. An axis with a single tile uses the whole
            # length (a tile longer than the frame would give a negative offset, which numpy reads
            # as "from the end").
            tw = w if nx <= 1 else min(w, int(w / nx * 1.2))
            th = h if ny <= 1 else min(h, int(h / ny * 1.2))
            for iy in range(max(1, ny)):
                for ix in range(max(1, nx)):
                    x0 = max(0, min(int(ix * w / nx - 0.1 * w / nx), w - tw))
                    y0 = max(0, min(int(iy * h / ny - 0.1 * h / ny), h - th))
                    crops.append(frame[y0:y0 + th, x0:x0 + tw])
                    offsets.append((x0, y0))
        imgsz = c.get("imgsz", 1280) if len(crops) == 1 else max(640, c.get("imgsz", 1280) // max(nx, ny))
        results = self.obj.predict(crops, conf=c.get("object_conf", 0.3), imgsz=imgsz, device=self.device,
                                   classes=self.obj_ids, verbose=False)
        boxes, scores, classes = [], [], []
        for res, (ox, oy) in zip(results, offsets):
            if res.boxes is None or not len(res.boxes):
                continue
            b = res.boxes.xyxy.cpu().numpy() + np.array([ox, oy, ox, oy])
            boxes.append(b)
            scores.append(res.boxes.conf.cpu().numpy())
            classes.append(res.boxes.cls.int().cpu().numpy())
        if not boxes:
            return []
        boxes_a, scores_a, cls_a = np.concatenate(boxes), np.concatenate(scores), np.concatenate(classes)
        out = []
        for cls in np.unique(cls_a):
            idx = np.where(cls_a == cls)[0]
            for k in _nms(boxes_a[idx], scores_a[idx]):
                j = idx[k]
                out.append(Detection(self.obj.names[int(cls)], boxes_a[j], float(scores_a[j])))
        return out
