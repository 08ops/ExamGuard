"""One camera during one exam: read frames, detect, apply rules, record clips, hand flags to a sink."""
from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Protocol

from .clips import ClipCapture, FrameRing, write_clip, write_snapshot
from .config import camera_detection_config, expand_env
from .flags import LABELS, Flag, FlagBook
from .integrity import IntegrityMonitor
from .rules import BehaviourEngine
from .sources import FileReplayReader, LiveReader, parse_source, redact

log = logging.getLogger("examguard.worker")
RED, ORANGE, YELLOW = (40, 40, 230), (0, 140, 255), (0, 215, 255)


def iso_utc(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class SeatTag:
    """A box caption naming a seat. The seat's final name (e.g. R2-S04) may only be known after
    calibration, so it is filled in when the clip is written, not when the frame is seen."""
    __slots__ = ("seat_id", "suffix")

    def __init__(self, seat_id: int, suffix: str = "") -> None:
        self.seat_id, self.suffix = seat_id, suffix


def resolve_seat_tags(cap: ClipCapture, seat_label: Callable[[int], str]) -> None:
    """Replace every SeatTag in a capture's annotations with the seat's current name."""
    cap.ann = [(t, [(box, seat_label(text.seat_id) + text.suffix if isinstance(text, SeatTag) else text, colour)
                    for box, text, colour in items])
               for t, items in cap.ann]


def ring_seconds(clips: dict, det: dict, cap_s: float = 180.0) -> float:
    """How much recent video to keep in memory.

    Some flags only open long after their start (an empty seat after vacant_min_s, a run of glances
    over glance_window_s, a new seat after seat_settle_s). Their clip starts pre_s before that start,
    so the buffer must reach back that far or the clip misses the moment the student left.
    """
    lookback = max(float(det.get(k, 0) or 0) for k in (
        "vacant_min_s", "left_seat_min_s", "seat_settle_s", "glance_window_s", "head_turn_min_s",
        "lean_min_s", "obstruction_min_s"))
    return min(cap_s, max(30.0, lookback + float(clips["pre_s"]))) + 10.0


class Sink(Protocol):
    def work_dir(self) -> Path: ...
    def emit(self, event: dict, files: dict) -> None: ...
    def complete(self, session_id: int, camera_id: int, stats: dict) -> None: ...


class OutboxSink:
    """Live mode: flags go to the durable outbox and are uploaded to the cloud."""

    def __init__(self, outbox) -> None:
        self.outbox = outbox

    def work_dir(self) -> Path:
        return self.outbox.dir

    def emit(self, event: dict, files: dict) -> None:
        self.outbox.add("event", event, files)

    def complete(self, session_id: int, camera_id: int, stats: dict) -> None:
        self.outbox.add("complete", {"session_id": session_id, "camera_id": camera_id, "stats": stats})


class FolderSink:
    """Replay mode: flags, clips and a summary are written to a local folder."""

    def __init__(self, out_dir: Path) -> None:
        self.out = out_dir
        (out_dir / "clips").mkdir(parents=True, exist_ok=True)
        self.events: list[dict] = []
        self.lock = threading.Lock()

    def work_dir(self) -> Path:
        return self.out / "clips"

    def emit(self, event: dict, files: dict) -> None:
        with self.lock:
            event = dict(event, files={k: Path(v).name for k, v in files.items()})
            self.events.append(event)
            with (self.out / "events.jsonl").open("a") as fh:
                fh.write(json.dumps(event) + "\n")

    def complete(self, session_id: int, camera_id: int, stats: dict) -> None:
        (self.out / "summary.json").write_text(json.dumps({"stats": stats, "flags": len(self.events)}, indent=2))


@dataclass
class WorkerStatus:
    camera_id: int
    session_id: int
    state: str = "starting"
    fps: float = 0.0
    frames_processed: int = 0
    seconds_analysed: float = 0.0
    seconds_offline: float = 0.0
    seats: int = 0
    error: str = ""


class CameraWorker(threading.Thread):
    def __init__(self, cfg: dict, camera: dict, session: dict, sink: Sink, replay: bool = False,
                 on_frame: Callable | None = None) -> None:
        super().__init__(daemon=True, name=f"cam{camera['id']}-s{session['id']}")
        self.cfg, self.camera, self.session = cfg, camera, dict(session)
        self.sink, self.replay, self.on_frame = sink, replay, on_frame
        self.status = WorkerStatus(camera_id=camera["id"], session_id=session["id"])
        self.stop_event = threading.Event()
        self.captures: dict[str, ClipCapture] = {}
        self.held: list[Flag] = []
        self.pending: list[tuple[Flag, dict]] = []
        self.engine: BehaviourEngine | None = None
        self.pool: ThreadPoolExecutor | None = None
        self.source_width = 1920
        self.finished_ok = False

    # ------------------------------------------------------------------ control
    def stop(self) -> None:
        self.stop_event.set()

    def update_session(self, session: dict) -> None:
        """The timetable changed while running (e.g. exam extended)."""
        self.session.update(session)
        if self.engine:
            self.engine.exam_end = session["ends_at"]

    def run(self) -> None:
        try:
            self._run()
            self.finished_ok = True
        except Exception as e:  # noqa: BLE001
            log.exception("Camera %s failed", self.camera.get("name"))
            self.status.state, self.status.error = "error", str(e)[:500]

    # ------------------------------------------------------------------ main loop
    def _run(self) -> None:
        cfg, cam, sess = self.cfg, self.camera, self.session
        clips, proc_fps = cfg["clips"], float(cfg["processing"]["fps"])
        det = camera_detection_config(cfg, cam.get("settings"))
        missing: list[str] = []
        source = expand_env(cam["source"], missing)
        if missing:
            raise RuntimeError(f"edge .env is missing {', '.join(sorted(set(missing)))} for camera {cam['name']}")

        self.ring = FrameRing(seconds=ring_seconds(clips, det))
        if self.replay:
            kind, target = parse_source(source)
            reader = FileReplayReader(str(target), self.ring, clips["fps"], clips["width"], clips["jpeg_quality"],
                                      proc_fps, t0=sess["active_from"])
        else:
            reader = LiveReader(source, self.ring, clips["fps"], clips["width"], clips["jpeg_quality"],
                                cfg["processing"].get("reconnect_max_backoff_s", 30),
                                loop_file=parse_source(source)[0] == "file")
        self.reader = reader
        try:
            self._analyse(reader, det, proc_fps, source)
        finally:
            # Always release the camera stream and finish clip writing, even after an error,
            # or each retry would leave another stream open.
            reader.close()
            if self.pool is not None:
                self.pool.shutdown(wait=True)

    def _analyse(self, reader, det: dict, proc_fps: float, source: str) -> None:
        cfg, cam, sess = self.cfg, self.camera, self.session

        from .vision import Detector  # heavy import, deferred so tests of other parts stay fast
        detector = Detector(cfg["models"], list(det.get("object_classes", {}).keys()))
        book = FlagBook(det["event_gap_s"], det["event_merge_s"], on_open=self._on_open)
        self.engine = engine = BehaviourEngine(det, cam.get("view", "front"), sess["starts_at"], sess["ends_at"],
                                               start_t=reader.now(), book=book)
        integrity = IntegrityMonitor()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clipwriter")
        self.det = det
        log.info("Exam mode ON: camera %s (%s) for %s", cam["name"], redact(source), sess.get("course_code", sess["id"]))
        self.status.state = "active"

        proc_dt = 1.0 / proc_fps
        last_proc, last_wall, bad_since = -1e18, time.time(), None
        offline_in_gap = False
        while not self.stop_event.is_set():
            now = reader.now()
            if now >= self.session["active_until"] or reader.eof:
                break
            ok, frame, t = reader.read(timeout=2.0)
            self.status.seconds_offline = round(reader.offline_seconds(), 1)
            if not ok:
                if reader.eof:
                    break
                offline_in_gap = True
                self.status.state, self.status.error = "reconnecting", reader.last_error
                engine.note_blind(now)
                off = getattr(reader, "offline_since", None)
                # Camera problems before or after the exam itself (during the buffers) are not flagged.
                if off is not None and now - off >= det["feed_lost_min_s"] and engine.in_exam(now):
                    book.signal(("feed_lost",), "feed_lost", [], 0.8, now, start=max(off, engine.exam_start),
                                details={"error": reader.last_error})
                book.sweep(now)
                self._service(now)
                continue
            if t - last_proc < proc_dt * 0.9:
                continue
            if self.status.state != "active":
                self.status.state, self.status.error = "active", ""
            gap = t - last_proc
            last_proc = t
            self.source_width = frame.shape[1]

            fr = detector.process(frame, t)
            engine.update(fr)
            bad, reason = integrity.check(frame, t)
            if bad:
                engine.note_blind(t)
                bad_since = bad_since or t
                if t - bad_since >= det["obstruction_min_s"] and engine.in_exam(t):
                    book.signal(("camera_obstructed",), "camera_obstructed", [], 1.0, t,
                                start=max(bad_since, engine.exam_start), details={"reason": reason})
            else:
                bad_since = None
            self._annotate(t)
            if self.on_frame:
                self.on_frame(frame, fr, engine)

            st = self.status
            st.frames_processed += 1
            # Time between two analysed frames counts as covered unless the feed dropped in between.
            # (A slow computer analyses fewer frames per second, but still watches the whole exam.)
            if engine.in_exam(t) and not offline_in_gap and gap < 30:
                st.seconds_analysed += gap
            offline_in_gap = False
            st.seats = len(engine.seats)
            wall = time.time()
            st.fps = round(0.9 * st.fps + 0.1 / max(wall - last_wall, 1e-3), 2) if st.fps else 1.0
            last_wall = wall
            self._service(t)

        # ---- shutdown: close everything, write remaining clips, report completion
        end_t = reader.now()
        if not engine.labels_done:
            engine.label_seats()
        book.close_all()
        for cap in self.captures.values():
            cap.finish_by(end_t)
        self._service(end_t, final=True)
        reader.close()
        self.pool.shutdown(wait=True)  # all flags are in the outbox before "complete" is queued
        self.status.state = "completed"
        self.sink.complete(sess["id"], cam["id"], {
            "frames_processed": self.status.frames_processed,
            "seconds_analysed": round(self.status.seconds_analysed, 1),
            "seconds_offline": self.status.seconds_offline, "seats": self.status.seats,
            "error": self.status.error if self.stop_event.is_set() else "",
        })
        log.info("Exam mode OFF: camera %s, %d frames, %d seats", cam["name"], self.status.frames_processed,
                 self.status.seats)

    # ------------------------------------------------------------------ clips and flags
    def _on_open(self, flag: Flag) -> None:
        if flag.type == "feed_lost":
            return
        clips = self.cfg["clips"]
        cap = ClipCapture(flag.id, flag.type, flag.start, clips["pre_s"], clips["max_s"])
        self.ring.start_capture(cap)
        self.captures[flag.id] = cap

    def _annotate(self, t: float) -> None:
        eng = self.engine
        for flag in eng.book.active():
            cap = self.captures.get(flag.id)
            if not cap or cap.done:
                continue
            items = []
            for i, sid in enumerate(flag.seat_ids):
                p = eng.seat_person(sid)
                seat = eng.seats.get(sid)
                if p is not None:
                    items.append((p.box.copy(), SeatTag(sid), RED if i == 0 else ORANGE))
                elif seat is not None and seat.last_box is not None:
                    items.append((seat.last_box.copy(), SeatTag(sid, " (empty)"), ORANGE))
            if flag.object_box is not None and t - flag.object_box_t < 1.5:
                items.append((flag.object_box.copy(), flag.details.get("object", ""), YELLOW))
            cap.annotate(t, items)

    def _service(self, t: float, final: bool = False) -> None:
        eng = self.engine
        self.held.extend(eng.book.pop_finished())
        if self.held and (eng.labels_done or final):
            for flag in self.held:
                payload = eng.finalize(flag)
                cap = self.captures.get(flag.id)
                if payload["drop"]:
                    if cap:
                        self.ring.release(cap)
                        self.captures.pop(flag.id, None)
                    continue
                if cap:
                    cap.finish_by(flag.last + self.cfg["clips"]["post_s"])
                self.pending.append((flag, payload))
            self.held = []
        still = []
        for flag, payload in self.pending:
            cap = self.captures.get(flag.id)
            if cap and not final and self.ring.last_t <= cap.end_limit and self.reader.now() <= cap.end_limit + 3:
                still.append((flag, payload))
                continue
            if cap:
                self.ring.release(cap)
                self.captures.pop(flag.id, None)
                resolve_seat_tags(cap, eng.seat_label)   # seats are named by now: use the same names as the report
            self.pool.submit(self._write_and_emit, flag, payload, cap)
        self.pending = still
        # Captures that hit their length limit stop taking frames (the flag itself may continue).
        for cap in list(self.captures.values()):
            if not cap.done and self.ring.last_t > cap.end_limit:
                self.ring.release(cap)

    def _write_and_emit(self, flag: Flag, payload: dict, cap: ClipCapture | None) -> None:
        try:
            cam, sess = self.camera, self.session
            files: dict[str, str] = {}
            if cap and cap.frames:
                out = self.sink.work_dir()
                banner = f"{LABELS.get(flag.type, flag.type)} | {payload['seat_label'] or cam['name']} | {sess.get('course_code', '')}"
                clip_p, snap_p = out / f"{flag.id}.mp4", out / f"{flag.id}.jpg"
                # A failed clip or picture must not lose the flag itself: it is still reported without it.
                try:
                    if write_clip(cap, clip_p, self.cfg["clips"]["fps"], self.cfg["clips"]["crf"], self.source_width, banner):
                        files["clip"] = str(clip_p)
                except Exception:  # noqa: BLE001
                    log.exception("Could not write the clip for flag %s; reporting it without video", flag.id)
                try:
                    if write_snapshot(cap, flag.snapshot_t or flag.peak_t, snap_p, self.source_width, banner):
                        files["snapshot"] = str(snap_p)
                except Exception:  # noqa: BLE001
                    log.exception("Could not write the snapshot for flag %s", flag.id)
            event = {
                "id": payload["id"], "session_id": sess["id"], "camera_id": cam["id"], "type": payload["type"],
                "severity": payload["severity"], "score": payload["score"], "seat_label": payload["seat_label"],
                "other_seats": payload["other_seats"], "started_at": iso_utc(payload["start"]),
                "ended_at": iso_utc(payload["end"]), "details": payload["details"],
            }
            self.sink.emit(event, files)
            log.info("Flag %s seat=%s score=%.2f (%s)", payload["type"], payload["seat_label"] or "-",
                     payload["score"], cam["name"])
        except Exception:  # noqa: BLE001
            log.exception("Could not write flag %s", flag.id)

    def status_dict(self) -> dict:
        return asdict(self.status)


def clean_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
