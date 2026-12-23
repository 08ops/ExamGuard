"""Short review clips: a rolling buffer of JPEG frames, per-flag captures and H.264 encoding."""
from __future__ import annotations

import logging
import shutil
import subprocess
import threading
from collections import deque
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger("examguard.clips")


def find_ffmpeg() -> str | None:
    """ffmpeg on the PATH, else the copy bundled with the imageio-ffmpeg package (installed on Windows
    and macOS by requirements.txt), so clips are H.264 and play in browsers without a separate install."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001 - not installed, or no binary for this platform
        return None


FFMPEG = find_ffmpeg()


def encode_jpeg(frame: np.ndarray, width: int, quality: int) -> bytes:
    h, w = frame.shape[:2]
    if w != width:
        nh = int(round(h * width / w / 2) * 2)
        frame = cv2.resize(frame, (width, nh), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else b""


class ClipCapture:
    """Collects the frames for one flag: pre-roll from the ring, then live frames until end_limit."""

    def __init__(self, flag_id: str, label: str, start_t: float, pre_s: float, max_s: float) -> None:
        self.flag_id, self.label = flag_id, label
        self.start_t = start_t
        self.first_t = start_t - pre_s
        self.end_limit = start_t + max_s
        self.frames: list[tuple[float, bytes]] = []
        self.ann: list[tuple[float, list]] = []   # (t, [(box_in_source_px, text, colour)])
        self.done = False

    def add(self, t: float, jpeg: bytes) -> None:
        if not self.done and self.first_t <= t <= self.end_limit:
            self.frames.append((t, jpeg))

    def annotate(self, t: float, items: list) -> None:
        if not self.done and t <= self.end_limit:
            self.ann.append((t, items))

    def finish_by(self, t: float) -> None:
        self.end_limit = min(self.end_limit, t)
        # Frames already collected past the new end (the flag closes a few seconds after it really ended).
        self.frames = [f for f in self.frames if f[0] <= self.end_limit]
        self.ann = [a for a in self.ann if a[0] <= self.end_limit]


class FrameRing:
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.frames: deque[tuple[float, bytes]] = deque()
        self.lock = threading.Lock()
        self.captures: list[ClipCapture] = []
        self.last_t = 0.0

    def push(self, t: float, jpeg: bytes) -> None:
        with self.lock:
            self.frames.append((t, jpeg))
            self.last_t = t
            while self.frames and self.frames[0][0] < t - self.seconds:
                self.frames.popleft()
            for cap in self.captures:
                cap.add(t, jpeg)

    def start_capture(self, cap: ClipCapture) -> None:
        with self.lock:
            for t, jpeg in self.frames:
                cap.add(t, jpeg)
            self.captures.append(cap)

    def release(self, cap: ClipCapture) -> None:
        with self.lock:
            cap.done = True
            if cap in self.captures:
                self.captures.remove(cap)


def _draw(img: np.ndarray, items: list, scale: float, banner: str, t: float, tz=None) -> np.ndarray:
    for box, text, colour in items:
        x1, y1, x2, y2 = (np.asarray(box, dtype=float) * scale).astype(int)
        cv2.rectangle(img, (x1, y1), (x2, y2), colour, 2, cv2.LINE_AA)
        if text:
            (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
            cv2.rectangle(img, (x1, max(0, y1 - th - 8)), (x1 + tw + 8, y1), colour, -1)
            cv2.putText(img, text, (x1 + 4, y1 - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    stamp = datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d %H:%M:%S")
    bar = f"{banner}   {stamp}"
    cv2.rectangle(img, (0, 0), (img.shape[1], 28), (20, 20, 20), -1)
    cv2.putText(img, bar, (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    return img


def _ann_at(ann: list, t: float) -> list:
    best = []
    for at, items in ann:
        if at <= t + 0.2:
            best = items if t - at < 2.0 else []
        else:
            break
    return best


def render_frames(cap: ClipCapture, source_width: int, banner: str, tz=None):
    for t, jpeg in cap.frames:
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        scale = img.shape[1] / max(source_width, 1)
        yield t, _draw(img, _ann_at(cap.ann, t), scale, banner, t, tz)


def write_clip(cap: ClipCapture, path: Path, fps: float, crf: int, source_width: int, banner: str, tz=None) -> bool:
    if len(cap.frames) >= 2:
        span = cap.frames[-1][0] - cap.frames[0][0]
        if span > 0:  # play back at the rate frames were really captured, so clips run in real time
            fps = round(min(30.0, max(1.0, (len(cap.frames) - 1) / span)), 3)
    frames = render_frames(cap, source_width, banner, tz)
    first = next(frames, None)
    if first is None:
        return False
    h, w = first[1].shape[:2]
    if FFMPEG:
        # H.264 in yuv420p needs even width and height; drop an odd last row/column.
        h2, w2 = h - h % 2, w - w % 2
        cmd = [FFMPEG, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w2}x{h2}",
               "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        try:
            proc.stdin.write(first[1][:h2, :w2].tobytes())
            for _, img in frames:
                if img.shape[:2] != (h, w):
                    img = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)
                proc.stdin.write(img[:h2, :w2].tobytes())
            proc.stdin.close()
            proc.wait(timeout=120)
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            # ffmpeg exited early (broken pipe), the disk is full, or encoding hung: never leave it running.
            log.warning("ffmpeg could not write %s: %r", path.name, e)
            proc.kill()
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            path.unlink(missing_ok=True)
            return False
        return proc.returncode == 0 and path.exists()
    log.warning("ffmpeg not found: writing mp4v clip (may not play in browsers)")
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    vw.write(first[1])
    for _, img in frames:
        vw.write(img)
    vw.release()
    return path.exists()


def write_snapshot(cap: ClipCapture, peak_t: float, path: Path, source_width: int, banner: str, tz=None) -> bool:
    if not cap.frames:
        return False
    t, jpeg = min(cap.frames, key=lambda f: abs(f[0] - peak_t))
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return False
    img = _draw(img, _ann_at(cap.ann, t), img.shape[1] / max(source_width, 1), banner, t, tz)
    return bool(cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 85]))
