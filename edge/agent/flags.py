"""Turns per-frame behaviour signals into flags with a start, an end and a peak moment."""
from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

SEVERITY = {
    "phone_use": "high",
    "device_visible": "medium",
    "looking_at_neighbour": "medium",
    "repeated_glancing": "medium",
    "leaning_together": "medium",
    "reaching_over": "medium",
    "left_seat": "low",
    "unexpected_person": "low",
    "camera_obstructed": "high",
    "feed_lost": "medium",
}


@dataclass
class Flag:
    key: tuple
    type: str
    seat_ids: list[int]
    start: float
    last: float
    peak_t: float
    peak: float
    severity: str = "medium"
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    scores: list[float] = field(default_factory=list)
    details: dict = field(default_factory=dict)
    object_box: np.ndarray | None = None   # e.g. the phone, for drawing on the clip
    object_box_t: float = 0.0
    snapshot_t: float | None = None         # moment to show in the still image (default: peak)
    closed: bool = False
    drop: bool = False                     # set when the flag should not be reported after all

    @property
    def score(self) -> float:
        mean = float(np.mean(self.scores)) if self.scores else self.peak
        return round(min(1.0, 0.6 * self.peak + 0.4 * mean), 3)

    @property
    def duration(self) -> float:
        return self.last - self.start


class FlagBook:
    def __init__(self, gap_s: float = 3.0, merge_s: float = 8.0,
                 on_open: Callable[[Flag], None] | None = None) -> None:
        self.gap_s, self.merge_s = gap_s, merge_s
        self.on_open = on_open
        self.open: dict[tuple, Flag] = {}
        self.closing: dict[tuple, Flag] = {}
        self.finished: list[Flag] = []

    def signal(self, key: tuple, ftype: str, seat_ids: list[int], score: float, t: float,
               start: float | None = None, details: dict | None = None,
               object_box: np.ndarray | None = None) -> Flag:
        score = float(np.clip(score, 0.0, 1.0))
        flag = self.open.get(key)
        if flag is None and key in self.closing and t - self.closing[key].last <= self.merge_s:
            flag = self.closing.pop(key)
            flag.closed = False
            self.open[key] = flag
        if flag is None:
            begin = min(start, t) if start is not None else t
            flag = Flag(key=key, type=ftype, seat_ids=list(seat_ids), start=begin, last=t, peak_t=t, peak=score,
                        severity=SEVERITY.get(ftype, "medium"))
            self.open[key] = flag
            if self.on_open:
                self.on_open(flag)
        flag.last = t
        flag.scores.append(score)
        if score > flag.peak:
            flag.peak, flag.peak_t = score, t
        for s in seat_ids:
            if s not in flag.seat_ids:
                flag.seat_ids.append(s)
        if details:
            flag.details.update(details)
        if object_box is not None:
            flag.object_box, flag.object_box_t = np.asarray(object_box, dtype=float), t
        return flag

    def sweep(self, t: float) -> None:
        for key in [k for k, f in self.open.items() if t - f.last > self.gap_s]:
            f = self.open.pop(key)
            f.closed = True
            self.closing[key] = f
        for key in [k for k, f in self.closing.items() if t - f.last > self.merge_s]:
            self.finished.append(self.closing.pop(key))

    def close_all(self) -> None:
        for d in (self.open, self.closing):
            for f in d.values():
                f.closed = True
                self.finished.append(f)
            d.clear()

    def pop_finished(self) -> list[Flag]:
        out, self.finished = self.finished, []
        return out

    def active(self) -> list[Flag]:
        return list(self.open.values()) + list(self.closing.values())


LABELS = {
    "phone_use": "Phone in hand / in use",
    "device_visible": "Other electronic device",
    "looking_at_neighbour": "Sustained look toward neighbour",
    "repeated_glancing": "Repeated glances sideways",
    "leaning_together": "Heads close together",
    "reaching_over": "Hand into neighbour's space",
    "left_seat": "Stood up / left seat",
    "unexpected_person": "Person at unregistered position",
    "camera_obstructed": "Camera blocked or moved",
    "feed_lost": "Camera feed lost",
}
