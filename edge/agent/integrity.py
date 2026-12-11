"""Detects a camera being covered, turned away, defocused or left in the dark."""
from __future__ import annotations

from collections import deque

import cv2
import numpy as np


class IntegrityMonitor:
    def __init__(self, refresh_s: float = 300.0) -> None:
        self.ref: np.ndarray | None = None
        self.ref_sharp: float | None = None
        self.samples: deque = deque(maxlen=12)
        self.last_sample_t = -1e9
        self.ref_t = -1e9
        self.refresh_s = refresh_s

    def check(self, frame: np.ndarray, t: float) -> tuple[bool, str]:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(gray, (96, 54), interpolation=cv2.INTER_AREA)
        sharp = float(cv2.Laplacian(cv2.resize(gray, (480, 270), interpolation=cv2.INTER_AREA), cv2.CV_64F).var())
        reasons = []
        if small.mean() < 12:
            reasons.append("image is dark")
        elif small.std() < 6:
            reasons.append("image is covered or uniform")
        if self.ref is not None:
            changed = float((cv2.absdiff(small, self.ref) > 40).mean())
            if changed > 0.6:
                reasons.append("view changed (camera moved or blocked)")
            if self.ref_sharp and sharp < 0.2 * self.ref_sharp:
                reasons.append("image blurred")
        bad = bool(reasons)
        if not bad and t - self.last_sample_t >= 2.0:
            self.samples.append((small, sharp))
            self.last_sample_t = t
            # The reference adapts slowly (daylight changes) but only from normal-looking frames.
            if len(self.samples) >= 5 and (self.ref is None or t - self.ref_t >= self.refresh_s):
                self.ref = np.median(np.stack([s for s, _ in self.samples]), axis=0).astype(np.uint8)
                self.ref_sharp = float(np.median([v for _, v in self.samples]))
                self.ref_t = t
        return bad, ", ".join(reasons)
