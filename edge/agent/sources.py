"""Camera inputs: RTSP (IP cameras and DVR/NVR channels), USB/HDMI capture devices and video files.

Common RTSP URL patterns (put passwords in the edge .env and refer to them as ${VARS}):
  Hikvision camera     rtsp://${USER}:${PASS}@IP:554/Streaming/Channels/101      (102 = sub-stream)
  Hikvision DVR/NVR    rtsp://${USER}:${PASS}@IP:554/Streaming/Channels/<ch>01   (ch 1..N; <ch>02 = sub)
  Dahua camera/DVR     rtsp://${USER}:${PASS}@IP:554/cam/realmonitor?channel=<ch>&subtype=0
  Uniview              rtsp://${USER}:${PASS}@IP:554/unicast/c<ch>/s0/live
  Axis                 rtsp://${USER}:${PASS}@IP/axis-media/media.amp
  Generic ONVIF        use the stream URI shown by ONVIF Device Manager
  Analog CCTV without RTSP: HDMI/BNC capture card -> "usb:0"
"""
from __future__ import annotations

import logging
import os
import threading
import time

import cv2
import numpy as np

from .clips import FrameRing, encode_jpeg

log = logging.getLogger("examguard.sources")
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;5000000")

VIDEO_EXT = (".mp4", ".mkv", ".avi", ".mov", ".ts", ".m4v")


def parse_source(source: str) -> tuple[str, object]:
    s = source.strip()
    if s.startswith("usb:"):
        return "usb", int(s[4:] or 0)
    if s.startswith("file:"):
        return "file", s[5:]
    if s.lower().endswith(VIDEO_EXT) and "://" not in s:
        return "file", s
    return "stream", s


def redact(source: str) -> str:
    """Hide credentials in log lines."""
    if "://" in source and "@" in source:
        scheme, rest = source.split("://", 1)
        return f"{scheme}://***@{rest.split('@', 1)[1]}"
    return source


def _open(kind: str, target) -> cv2.VideoCapture:
    if kind == "usb":
        return cv2.VideoCapture(int(target))
    return cv2.VideoCapture(str(target), cv2.CAP_FFMPEG)


class LiveReader:
    """Grabs frames continuously in a thread (so RTSP never lags) and hands out the newest one."""

    def __init__(self, source: str, ring: FrameRing, clip_fps: float, clip_width: int, jpeg_quality: int,
                 max_backoff: float = 30.0, loop_file: bool = False) -> None:
        self.kind, self.target = parse_source(source)
        self.source = source
        self.ring, self.clip_dt = ring, 1.0 / clip_fps
        self.clip_width, self.quality = clip_width, jpeg_quality
        self.max_backoff = max_backoff
        self.loop_file = loop_file
        self.cond = threading.Condition()
        self.latest: tuple[np.ndarray, float] | None = None
        self.seq = 0
        self.read_seq = 0
        self.online = False
        self.offline_since: float | None = time.time()
        self.offline_total = 0.0
        self.width = 0
        self.last_error = ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name=f"reader-{redact(source)}")
        self._thread.start()

    def now(self) -> float:
        return time.time()

    def _set_online(self, online: bool) -> None:
        now = time.time()
        if online and not self.online:
            if self.offline_since is not None:
                self.offline_total += now - self.offline_since
            self.offline_since = None
        elif not online and self.online:
            self.offline_since = now
        self.online = online

    def offline_seconds(self) -> float:
        extra = time.time() - self.offline_since if self.offline_since is not None else 0.0
        return self.offline_total + extra

    def _loop(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            cap = _open(self.kind, self.target)
            if not cap.isOpened():
                self.last_error = f"cannot open {redact(self.source)}"
                log.warning("%s; retrying in %.0fs", self.last_error, backoff)
                self._set_online(False)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, self.max_backoff)
                continue
            file_fps = (cap.get(cv2.CAP_PROP_FPS) or 25) if self.kind == "file" else 0
            next_ring = 0.0
            fails = 0
            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    if self.kind == "file" and self.loop_file:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        continue
                    fails += 1
                    if fails >= 25:
                        break
                    time.sleep(0.04)
                    continue
                fails = 0
                backoff = 1.0
                t = time.time()
                self._set_online(True)
                self.width = frame.shape[1]
                if t >= next_ring:
                    self.ring.push(t, encode_jpeg(frame, self.clip_width, self.quality))
                    # Keep an even clip rate: step the schedule, resync only after a stall.
                    next_ring = t + self.clip_dt if t - next_ring > self.clip_dt else next_ring + self.clip_dt
                with self.cond:
                    self.latest = (frame, t)
                    self.seq += 1
                    self.cond.notify_all()
                if file_fps:
                    time.sleep(1.0 / file_fps)   # play files in real time when used as a test camera
            cap.release()
            if self._stop.is_set():
                break
            self.last_error = f"stream dropped: {redact(self.source)}"
            log.warning("%s; reconnecting", self.last_error)
            self._set_online(False)
            self._stop.wait(backoff)
            backoff = min(backoff * 2, self.max_backoff)

    def read(self, timeout: float = 2.0) -> tuple[bool, np.ndarray | None, float]:
        with self.cond:
            if not self.cond.wait_for(lambda: self.seq > self.read_seq, timeout=timeout):
                return False, None, time.time()
            self.read_seq = self.seq
            frame, t = self.latest
            return True, frame, t

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    @property
    def eof(self) -> bool:
        return False


class FileReplayReader:
    """Reads a recorded video as fast as possible with simulated timestamps (for tuning and tests)."""

    def __init__(self, path: str, ring: FrameRing, clip_fps: float, clip_width: int, jpeg_quality: int,
                 proc_fps: float, t0: float) -> None:
        self.cap = cv2.VideoCapture(path)
        if not self.cap.isOpened():
            raise RuntimeError(f"cannot open video {path}")
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 25.0
        self.frames_total = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        self.ring, self.clip_dt, self.proc_dt = ring, 1.0 / clip_fps, 1.0 / proc_fps
        self.clip_width, self.quality = clip_width, jpeg_quality
        self.t0, self.idx, self.t = t0, -1, t0
        self.next_clip = self.next_proc = t0
        self.eof = False
        self.width = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        self.last_error = ""
        self.online = True

    @property
    def duration(self) -> float:
        return self.frames_total / self.fps if self.frames_total else 0.0

    def now(self) -> float:
        return self.t

    def offline_seconds(self) -> float:
        return 0.0

    def read(self, timeout: float = 0) -> tuple[bool, np.ndarray | None, float]:
        while True:
            if not self.cap.grab():
                self.eof = True
                return False, None, self.t
            self.idx += 1
            self.t = self.t0 + self.idx / self.fps
            need_clip, need_proc = self.t >= self.next_clip - 1e-6, self.t >= self.next_proc - 1e-6
            if not (need_clip or need_proc):
                continue
            ok, frame = self.cap.retrieve()
            if not ok:
                continue
            if need_clip:
                self.ring.push(self.t, encode_jpeg(frame, self.clip_width, self.quality))
                self.next_clip += self.clip_dt
            if need_proc:
                self.next_proc += self.proc_dt
                return True, frame, self.t

    def close(self) -> None:
        self.cap.release()


def probe(source: str, out_path: str | None = None, timeout: float = 15.0) -> dict:
    """Open a source once and report what it delivers (used by `python -m agent probe`)."""
    kind, target = parse_source(source)
    started = time.time()
    cap = _open(kind, target)
    if not cap.isOpened():
        return {"ok": False, "error": f"cannot open {redact(source)}"}
    frame = None
    while time.time() - started < timeout:
        ok, frame = cap.read()
        if ok and frame is not None:
            break
    info = {"ok": frame is not None, "source": redact(source),
            "fps": cap.get(cv2.CAP_PROP_FPS) or None,
            "width": int(frame.shape[1]) if frame is not None else None,
            "height": int(frame.shape[0]) if frame is not None else None,
            "seconds_to_first_frame": round(time.time() - started, 2)}
    if frame is not None and out_path:
        cv2.imwrite(out_path, frame)
        info["snapshot"] = out_path
    cap.release()
    return info
