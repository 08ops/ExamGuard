from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

# COCO-17 keypoint indices used by YOLO pose models
NOSE, L_EYE, R_EYE, L_EAR, R_EAR = 0, 1, 2, 3, 4
L_SHOULDER, R_SHOULDER, L_ELBOW, R_ELBOW, L_WRIST, R_WRIST = 5, 6, 7, 8, 9, 10
KP_CONF = 0.5


@dataclass
class Person:
    track_id: int
    box: np.ndarray          # x1, y1, x2, y2 (pixels)
    conf: float
    kpts: np.ndarray         # (17, 3): x, y, confidence

    @property
    def height(self) -> float:
        return float(self.box[3] - self.box[1])

    @property
    def width(self) -> float:
        return float(self.box[2] - self.box[0])

    def kp(self, i: int, min_conf: float = KP_CONF) -> np.ndarray | None:
        if self.kpts is None or self.kpts.shape[0] <= i or self.kpts[i, 2] < min_conf:
            return None
        return self.kpts[i, :2]

    @property
    def anchor(self) -> np.ndarray:
        """Stable body point: shoulder midpoint when visible, else upper-middle of the box."""
        ls, rs = self.kp(L_SHOULDER), self.kp(R_SHOULDER)
        if ls is not None and rs is not None:
            return (ls + rs) / 2
        x1, y1, x2, y2 = self.box
        return np.array([(x1 + x2) / 2, y1 + 0.35 * (y2 - y1)])

    @property
    def head(self) -> np.ndarray:
        nose = self.kp(NOSE, 0.4)
        if nose is not None:
            return nose
        pts = [p for p in (self.kp(i, 0.4) for i in (L_EYE, R_EYE, L_EAR, R_EAR)) if p is not None]
        if pts:
            return np.mean(pts, axis=0)
        x1, y1, x2, y2 = self.box
        return np.array([(x1 + x2) / 2, y1 + 0.12 * (y2 - y1)])

    def wrists(self) -> list[np.ndarray]:
        return [w for w in (self.kp(L_WRIST), self.kp(R_WRIST)) if w is not None]

    def head_offset(self) -> float | None:
        """Horizontal nose offset from the shoulder midpoint, in shoulder widths (a head-yaw proxy)."""
        nose, ls, rs = self.kp(NOSE), self.kp(L_SHOULDER), self.kp(R_SHOULDER)
        if nose is None or ls is None or rs is None:
            return None
        sw = abs(ls[0] - rs[0])
        if sw < 0.15 * max(self.width, 1):
            return None
        return float((nose[0] - (ls[0] + rs[0]) / 2) / sw)


@dataclass
class Detection:
    cls: str
    box: np.ndarray
    conf: float

    @property
    def center(self) -> np.ndarray:
        return np.array([(self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2])


@dataclass
class FrameResult:
    t: float
    width: int
    height: int
    persons: list[Person] = field(default_factory=list)
    objects: list[Detection] = field(default_factory=list)
