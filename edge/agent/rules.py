"""Behaviour rules: seat mapping and the malpractice cues computed from pose + object detections.

Everything here is pure Python/numpy on FrameResult objects, so it can be unit-tested and tuned on
recorded footage without a camera. Thresholds come from the `detection` section of the config.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field

import numpy as np

from .flags import Flag, FlagBook
from .types import Detection, FrameResult, Person


def _in_polygon(pt: np.ndarray, poly: np.ndarray) -> bool:
    x, y = float(pt[0]), float(pt[1])
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi:
            inside = not inside
        j = i
    return inside


@dataclass
class Seat:
    id: int
    center: np.ndarray
    size: float                     # typical box height of the seated student (pixels)
    width: float
    created_t: float
    late: bool = False
    label: str | None = None
    track_id: int | None = None
    vacant_since: float | None = None
    heights: deque = field(default_factory=lambda: deque(maxlen=300))
    head_offsets: deque = field(default_factory=lambda: deque(maxlen=900))
    head_points: deque = field(default_factory=lambda: deque(maxlen=300))
    turn_since: float | None = None
    turn_dir: int = 0
    turn_devs: list = field(default_factory=list)
    head_seen_t: float = -1e18     # last frame in which this seat's head direction was measured
    glances: deque = field(default_factory=deque)
    last_glance_flag: float = -1e9
    last_box: np.ndarray | None = None

    def head_base(self) -> float | None:
        return float(np.median(self.head_offsets)) if len(self.head_offsets) >= 30 else None

    def head_point_base(self) -> np.ndarray | None:
        return np.median(np.array(self.head_points), axis=0) if len(self.head_points) >= 15 else None

    def height_base(self) -> float:
        return float(np.median(self.heights)) if self.heights else self.size


@dataclass
class Track:
    tid: int
    person: Person
    last_t: float
    hist: deque = field(default_factory=deque)   # (t, anchor, height)
    seat_id: int | None = None
    away_since: float | None = None


@dataclass
class PairState:
    lean_since: float | None = None
    reach_since: dict = field(default_factory=dict)   # direction -> since
    seen_t: float = -1e18                             # last frame in which both neighbours were measured


class BehaviourEngine:
    def __init__(self, cfg: dict, view: str, exam_start: float, exam_end: float, start_t: float,
                 frame_size: tuple[int, int] | None = None, book: FlagBook | None = None) -> None:
        self.cfg = cfg
        self.view = view
        self.exam_start, self.exam_end = exam_start, exam_end
        self.book = book or FlagBook(cfg.get("event_gap_s", 3.0), cfg.get("event_merge_s", 8.0))
        settle = cfg["seat_settle_s"]
        # If the agent starts late (restart mid-exam), give it time to map seats first.
        self.calibration_end = max(exam_start + cfg["calibration_s"], start_t + settle + 30)
        self.late_after = exam_start + 60 * cfg["late_seat_grace_min"]
        self.frame_size = frame_size
        self.tracks: dict[int, Track] = {}
        self.seats: dict[int, Seat] = {}
        self.pairs: dict[tuple[int, int], PairState] = defaultdict(PairState)
        self.obj_obs: dict[tuple, deque] = defaultdict(deque)
        self.obj_meta: dict[tuple, dict] = {}
        self.proc_times: deque = deque()
        self.labels_done = False
        self.rows: list[tuple[float, int]] = []
        self.late_count = 0
        self._next_seat = 1
        self.last_blind_t = -1e18
        self._zones = [np.array(z, dtype=float) for z in cfg.get("ignore_zones") or [] if len(z) >= 3]

    # ------------------------------------------------------------------ helpers
    def _ignored(self, pt: np.ndarray) -> bool:
        if not self._zones or not self.frame_size:
            return False
        w, h = self.frame_size
        norm = np.array([pt[0] / w, pt[1] / h])
        return any(_in_polygon(norm, z) for z in self._zones)

    def _stationary(self, tr: Track, t: float, window: float) -> bool:
        pts = [(ts, a, h) for ts, a, h in tr.hist if ts >= t - window]
        if not pts or t - pts[0][0] < 0.8 * window or len(pts) < 3:
            return False
        times = [ts for ts, _, _ in pts]
        if max(b - a for a, b in zip(times, times[1:])) > max(2.0, 0.25 * window):
            return False  # not continuously seen (outage, occlusion)
        anchors = np.array([a for _, a, _ in pts])
        med = np.median(anchors, axis=0)
        r = 0.3 * float(np.median([h for _, _, h in pts]))
        return bool(np.all(np.linalg.norm(anchors - med, axis=1) <= r))

    def note_blind(self, t: float) -> None:
        """Called while the camera cannot see the room (covered, dark, feed lost)."""
        self.last_blind_t = t

    def in_exam(self, t: float) -> bool:
        return self.exam_start <= t <= self.exam_end

    def _stale_after(self) -> float:
        """A timed behaviour (head turned, leaning, reaching) only continues across gaps shorter than
        this. Otherwise one old frame plus one new frame would look like a long behaviour."""
        times = list(self.proc_times)
        step = float(np.median(np.diff(times))) if len(times) >= 3 else 0.5
        return max(2.0, 3.0 * step)

    def seat_label(self, seat_id: int | None) -> str:
        if seat_id is None or seat_id not in self.seats:
            return "unassigned"
        return self.seats[seat_id].label or f"seat#{seat_id}"

    def seat_person(self, seat_id: int) -> Person | None:
        s = self.seats.get(seat_id)
        if s and s.track_id is not None and s.track_id in self.tracks:
            return self.tracks[s.track_id].person
        return None

    # ------------------------------------------------------------------ main update
    def update(self, fr: FrameResult) -> None:
        t = fr.t
        if self.frame_size is None:
            self.frame_size = (fr.width, fr.height)
        self.proc_times.append(t)
        while self.proc_times and self.proc_times[0] < t - 30:
            self.proc_times.popleft()

        persons = [p for p in fr.persons if not self._ignored(p.anchor)]
        if not persons and len(self.seats) >= 3:
            self.note_blind(t)  # a room full of students does not empty in one frame
        keep = self.cfg["seat_settle_s"] + 10
        for p in persons:
            tr = self.tracks.get(p.track_id)
            if tr is None:
                tr = self.tracks[p.track_id] = Track(p.track_id, p, t)
            tr.person, tr.last_t = p, t
            tr.hist.append((t, p.anchor.copy(), p.height))
            while tr.hist and tr.hist[0][0] < t - keep:
                tr.hist.popleft()

        for tid, tr in list(self.tracks.items()):
            if t - tr.last_t > 2.5 and tr.seat_id is not None:
                seat = self.seats[tr.seat_id]
                if seat.track_id == tid:
                    seat.track_id, seat.vacant_since = None, tr.last_t
                tr.seat_id = None
            if t - tr.last_t > 20:
                del self.tracks[tid]

        for p in persons:
            self._bind(self.tracks[p.track_id], t)

        if not self.labels_done and t >= self.calibration_end:
            self.label_seats()

        self._update_baselines(t)
        if self.in_exam(t):
            self._rule_objects(fr.objects, persons, t)
            if self.view != "back":
                self._rule_head_turn(t)
            self._rule_pairs(t)
            if t >= self.calibration_end:
                self._rule_left_seat(t)
        self.book.sweep(t)

    # ------------------------------------------------------------------ seats
    def _bind(self, tr: Track, t: float) -> None:
        p = tr.person
        c = self.cfg
        if tr.seat_id is not None:
            seat = self.seats[tr.seat_id]
            d = float(np.linalg.norm(p.anchor - seat.center))
            standing = p.height > 1.4 * seat.height_base()
            if d > 0.8 * seat.size or standing:
                tr.away_since = tr.away_since or t
                # Settled somewhere else: the student changed seat.
                if self._stationary(tr, t, c["seat_settle_s"]) and d > 0.8 * seat.size:
                    seat.track_id, seat.vacant_since = None, t
                    tr.seat_id, tr.away_since = None, None
            else:
                tr.away_since = None
                seat.center = 0.98 * seat.center + 0.02 * p.anchor
            return

        free = [s for s in self.seats.values() if s.track_id is None]
        if free:
            near = min(free, key=lambda s: np.linalg.norm(p.anchor - s.center))
            if np.linalg.norm(p.anchor - near.center) < 0.5 * near.size:
                if self._stationary(tr, t, c["rebind_s"]):
                    self._attach(tr, near)
                return  # back at a known seat: rebind, never create a duplicate
        if not self._stationary(tr, t, c["seat_settle_s"]):
            return
        for s in self.seats.values():
            if s.track_id is not None and np.linalg.norm(p.anchor - s.center) < 0.4 * s.size:
                return  # duplicate detection of an occupied seat
        anchors = np.array([a for ts, a, _ in tr.hist if ts >= t - c["seat_settle_s"]])
        heights = [h for ts, _, h in tr.hist if ts >= t - c["seat_settle_s"]]
        seat = Seat(id=self._next_seat, center=np.median(anchors, axis=0), size=float(np.median(heights)),
                    width=p.width, created_t=t)
        self._next_seat += 1
        self.seats[seat.id] = seat
        self._attach(tr, seat)
        if self.labels_done:
            self._label_late(seat)
            if t >= self.late_after and self.in_exam(t):
                seat.late = True
                self.book.signal(("unexpected_person", seat.id), "unexpected_person", [seat.id], 0.5, t,
                                 start=t - c["seat_settle_s"],
                                 details={"note": "a person settled at a position that was not a seat earlier"})

    def _attach(self, tr: Track, seat: Seat) -> None:
        if seat.track_id is not None and seat.track_id in self.tracks:
            self.tracks[seat.track_id].seat_id = None
        seat.track_id, seat.vacant_since = tr.tid, None
        tr.seat_id, tr.away_since = seat.id, None

    def label_seats(self) -> None:
        """Number seats by row (row 1 = front of the room) and left-to-right in the image."""
        self.labels_done = True
        seats = [s for s in self.seats.values() if s.label is None]
        if not seats:
            return
        tol = 0.45 * float(np.median([s.size for s in seats]))
        rows: list[list[Seat]] = []
        for s in sorted(seats, key=lambda s: s.center[1]):
            if rows and abs(s.center[1] - np.mean([r.center[1] for r in rows[-1]])) < tol:
                rows[-1].append(s)
            else:
                rows.append([s])
        if self.view == "front":       # camera faces the students: the front row is at the bottom
            rows.reverse()
        for ri, row in enumerate(rows, start=1):
            for si, s in enumerate(sorted(row, key=lambda s: s.center[0]), start=1):
                s.label = f"R{ri}-S{si:02d}"
            self.rows.append((float(np.mean([s.center[1] for s in row])), ri))

    def _label_late(self, seat: Seat) -> None:
        self.late_count += 1
        row = min(self.rows, key=lambda r: abs(r[0] - seat.center[1]))[1] if self.rows else 0
        seat.label = f"R{row}-X{self.late_count}"

    def _update_baselines(self, t: float) -> None:
        for seat in self.seats.values():
            tr = self.tracks.get(seat.track_id) if seat.track_id is not None else None
            if not tr or tr.last_t != t or tr.away_since is not None:
                continue
            seat.heights.append(tr.person.height)
            seat.head_points.append(tr.person.head.copy())
            seat.last_box = tr.person.box.copy()

    # ------------------------------------------------------------------ devices
    def _owner(self, det: Detection, persons: list[Person]) -> Person | None:
        c = det.center
        best, best_d = None, 1e18
        for p in persons:
            x1, y1, x2, y2 = p.box
            w, h = x2 - x1, y2 - y1
            if not (x1 - 0.15 * w <= c[0] <= x2 + 0.15 * w and y1 - 0.1 * h <= c[1] <= y2 + 0.3 * h):
                continue
            wr = p.wrists()
            d = min(np.linalg.norm(c - w_) for w_ in wr) if wr else np.linalg.norm(c - p.anchor) * 1.5
            if d < best_d:
                best, best_d = p, d
        return best

    def _rule_objects(self, objects: list[Detection], persons: list[Person], t: float) -> None:
        classes = self.cfg.get("object_classes", {})
        for det in objects:
            ftype = classes.get(det.cls)
            if not ftype or self._ignored(det.center):
                continue
            owner = self._owner(det, persons)
            seat_id = self.tracks[owner.track_id].seat_id if owner and owner.track_id in self.tracks else None
            target = ("seat", seat_id) if seat_id is not None else (("track", owner.track_id) if owner else
                                                                      ("pos", int(det.center[0] // 80), int(det.center[1] // 80)))
            key = (ftype,) + target
            self.obj_obs[key].append((t, det.conf))
            self.obj_meta[key] = {"seat_id": seat_id, "box": det.box, "cls": det.cls,
                                  "track_id": owner.track_id if owner else None}

        for key, dq in list(self.obj_obs.items()):
            ftype = key[0]
            phone = ftype == "phone_use"
            window = self.cfg["phone_window_s"] if phone else self.cfg["device_window_s"]
            min_frac = self.cfg["phone_min_fraction"] if phone else self.cfg["device_min_fraction"]
            while dq and dq[0][0] < t - window:
                dq.popleft()
            if not dq:
                del self.obj_obs[key]
                continue
            frames = sum(1 for pt in self.proc_times if pt >= t - window)
            hits = len({round(ts, 3) for ts, _ in dq})
            if hits >= 2 and frames and hits / frames >= min_frac and dq[-1][0] == t:
                meta = self.obj_meta[key]
                seats = [meta["seat_id"]] if meta["seat_id"] is not None else []
                self.book.signal(key, ftype, seats, float(np.mean([cf for _, cf in dq])), t, start=dq[0][0],
                                 details={"object": meta["cls"], "track_id": meta["track_id"],
                                          "max_confidence": round(max(cf for _, cf in dq), 3)},
                                 object_box=meta["box"])

    # ------------------------------------------------------------------ head turns
    def _neighbour_toward(self, seat: Seat, direction: int) -> Seat | None:
        best, best_d = None, 1e18
        for s in self.seats.values():
            if s.id == seat.id:
                continue
            dx, dy = s.center[0] - seat.center[0], s.center[1] - seat.center[1]
            if np.sign(dx) != direction or abs(dy) > 1.2 * seat.size or abs(dx) > 3.5 * seat.width:
                continue
            d = abs(dx) + 0.5 * abs(dy)
            if d < best_d:
                best, best_d = s, d
        return best

    def _rule_head_turn(self, t: float) -> None:
        c = self.cfg
        thr = c["head_turn_threshold"]
        stale = self._stale_after()
        for seat in self.seats.values():
            tr = self.tracks.get(seat.track_id) if seat.track_id is not None else None
            if not tr or tr.last_t != t or tr.away_since is not None:
                continue
            h = tr.person.head_offset()
            if h is None:
                continue
            if seat.turn_since is not None and t - seat.head_seen_t > stale:
                seat.turn_since = None   # not observed for a while: an old turn does not continue
            seat.head_seen_t = t
            base = seat.head_base()
            seat.head_offsets.append(h)
            if base is None:
                continue
            dev = h - base
            direction = int(np.sign(dev))
            if abs(dev) > thr:
                if seat.turn_since is None or direction != seat.turn_dir:
                    seat.turn_since, seat.turn_dir, seat.turn_devs = t, direction, []
                seat.turn_devs.append(abs(dev))
                if t - seat.turn_since >= c["head_turn_min_s"]:
                    target = self._neighbour_toward(seat, direction)
                    self.book.signal(("looking_at_neighbour", seat.id), "looking_at_neighbour", [seat.id],
                                     float(np.mean(seat.turn_devs)) / (2.5 * thr), t, start=seat.turn_since,
                                     details={"direction": "image right" if direction > 0 else "image left",
                                              "toward_seat_id": target.id if target else None,
                                              "head_offset": round(dev, 3)})
            else:
                if seat.turn_since is not None:
                    dur = t - seat.turn_since
                    if c["glance_min_s"] <= dur < c["head_turn_min_s"]:
                        seat.glances.append((seat.turn_since, t, seat.turn_dir))
                    seat.turn_since = None
                while seat.glances and seat.glances[0][1] < t - c["glance_window_s"]:
                    seat.glances.popleft()
                if len(seat.glances) >= c["glance_count"] and t - seat.last_glance_flag > c["glance_window_s"]:
                    n = len(seat.glances)
                    dirs = [g[2] for g in seat.glances]
                    self.book.signal(("repeated_glancing", seat.id), "repeated_glancing", [seat.id],
                                     min(1.0, n / (2.0 * c["glance_count"]) + 0.3), t, start=seat.glances[0][0],
                                     details={"glances": n, "window_s": c["glance_window_s"],
                                              "right": dirs.count(1), "left": dirs.count(-1)})
                    seat.last_glance_flag = t
                    seat.glances.clear()

    # ------------------------------------------------------------------ neighbours
    def _same_row_pairs(self) -> list[tuple[Seat, Seat]]:
        seats = [s for s in self.seats.values() if s.track_id is not None]
        out = []
        for i, a in enumerate(seats):
            for b in seats[i + 1:]:
                size = max(a.size, b.size)
                dx, dy = abs(a.center[0] - b.center[0]), abs(a.center[1] - b.center[1])
                if dy < 0.6 * size and dx < 2.5 * max(a.width, b.width):
                    out.append((a, b) if a.center[0] < b.center[0] else (b, a))
        return out

    def _rule_pairs(self, t: float) -> None:
        c = self.cfg
        stale = self._stale_after()
        for left, right in self._same_row_pairs():
            pl, pr = self.seat_person(left.id), self.seat_person(right.id)
            tl, trr = self.tracks.get(left.track_id), self.tracks.get(right.track_id)
            if not pl or not pr or tl.last_t != t or trr.last_t != t:
                continue
            if tl.away_since is not None or trr.away_since is not None:
                continue
            st = self.pairs[(left.id, right.id)]
            if t - st.seen_t > stale:
                st.lean_since = None     # not observed for a while: old timers do not continue
                st.reach_since.clear()
            st.seen_t = t

            # Leaning together: heads much closer than their normal distance.
            bl, br = left.head_point_base(), right.head_point_base()
            if bl is not None and br is not None:
                base = float(np.linalg.norm(bl - br))
                ratio = float(np.linalg.norm(pl.head - pr.head)) / max(base, 1.0)
                if ratio < c["lean_ratio"]:
                    st.lean_since = st.lean_since or t
                    if t - st.lean_since >= c["lean_min_s"]:
                        move_l = float(np.linalg.norm(pl.head - bl))
                        move_r = float(np.linalg.norm(pr.head - br))
                        main, other = (left, right) if move_l >= move_r else (right, left)
                        self.book.signal(("leaning_together", left.id, right.id), "leaning_together",
                                         [main.id, other.id], (1 - ratio) / 0.7, t, start=st.lean_since,
                                         details={"distance_ratio": round(ratio, 2)})
                else:
                    st.lean_since = None

            # Reaching into the neighbour's space (possible passing of notes or objects).
            span = right.center[0] - left.center[0]
            if span <= 0:
                continue
            for actor, target, person, sign in ((left, right, pl, 1), (right, left, pr, -1)):
                reaching = False
                for w in person.wrists():
                    frac = sign * (w[0] - actor.center[0]) / span
                    if frac > c["reach_fraction"] and abs(w[1] - actor.center[1]) < 1.2 * actor.size:
                        reaching = True
                if reaching:
                    since = st.reach_since.setdefault(sign, t)
                    if t - since >= c["reach_min_s"]:
                        self.book.signal(("reaching_over", actor.id, target.id), "reaching_over",
                                         [actor.id, target.id], 0.4 + min(0.6, (t - since) / 10), t, start=since,
                                         details={"direction": "image right" if sign > 0 else "image left"})
                else:
                    st.reach_since.pop(sign, None)

    # ------------------------------------------------------------------ leaving the seat
    def _rule_left_seat(self, t: float) -> None:
        c = self.cfg
        if t > self.exam_end - 60 * c["quiet_end_min"]:
            return
        for seat in self.seats.values():
            if seat.label is None:
                continue
            onset, reason = None, ""
            if seat.track_id is not None:
                tr = self.tracks.get(seat.track_id)
                if tr and tr.away_since is not None:
                    since = max(tr.away_since, self.last_blind_t)
                    if t - since >= c["left_seat_min_s"]:
                        onset, reason = since, "stood up or moved away from seat"
            elif seat.vacant_since is not None:
                since = max(seat.vacant_since, self.last_blind_t)
                if t - since >= c["vacant_min_s"]:
                    onset, reason = since, "seat empty"
            if onset is not None:
                flag = self.book.signal(("left_seat", seat.id), "left_seat", [seat.id],
                                        min(1.0, (t - onset) / 300 + 0.3), t, start=onset, details={"reason": reason})
                if flag.snapshot_t is None:
                    flag.snapshot_t = flag.start + 2.0   # show the empty seat / the student leaving

    # ------------------------------------------------------------------ finishing flags
    def seat_occupied(self, seat_id: int) -> bool:
        s = self.seats.get(seat_id)
        if not s or s.track_id is None:
            return False
        tr = self.tracks.get(s.track_id)
        return bool(tr and tr.away_since is None)

    def finalize(self, flag: Flag) -> dict:
        """Resolve seat labels and decide whether the flag should be reported."""
        if flag.type == "left_seat":
            returned = self.seat_occupied(flag.seat_ids[0]) if flag.seat_ids else False
            flag.details["returned"] = returned
            if not returned and not self.cfg.get("flag_permanent_departures", False):
                flag.drop = True
        details = dict(flag.details)
        if "toward_seat_id" in details:
            sid = details.pop("toward_seat_id")
            details["toward_seat"] = self.seat_label(sid) if sid is not None else None
        details["duration_s"] = round(flag.duration, 1)
        labels = [self.seat_label(s) for s in flag.seat_ids]
        return {
            "id": flag.id, "type": flag.type, "severity": flag.severity, "score": flag.score,
            "seat_label": labels[0] if labels else "",
            "other_seats": labels[1:], "start": flag.start, "end": flag.last, "details": details,
            "drop": flag.drop,
        }
