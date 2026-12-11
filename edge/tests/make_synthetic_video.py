"""Builds a small synthetic 'exam room' video from the sample photos bundled with Ultralytics.

It is only a smoke test of the plumbing (detection -> tracking -> seats -> flags -> clips -> upload):
six people sit still, one leaves for 20 s and comes back, and the camera is covered for 8 s.

    python tests/make_synthetic_video.py out.mp4
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np


def person_crops() -> list[np.ndarray]:
    import ultralytics
    from ultralytics import YOLO
    assets = Path(ultralytics.__file__).parent / "assets"
    model = YOLO("yolo11n.pt")
    crops = []
    for name in ("bus.jpg", "zidane.jpg"):
        img = cv2.imread(str(assets / name))
        res = model.predict(img, classes=[0], conf=0.5, verbose=False)[0]
        for x1, y1, x2, y2 in res.boxes.xyxy.cpu().numpy().astype(int):
            crop = img[y1:y2, x1:x2]
            if crop.shape[0] > 150:
                crops.append(crop)
    return crops


def main(out: str, seconds: int = 140, fps: int = 10) -> None:
    W, H = 1280, 720
    crops = person_crops()[:6]
    if len(crops) < 6:
        crops = (crops * 6)[:6]
    bg = np.full((H, W, 3), (95, 105, 110), np.uint8)
    cv2.rectangle(bg, (0, 560), (W, H), (60, 75, 90), -1)
    slots = [(260, 80), (560, 80), (860, 80), (260, 360), (560, 360), (860, 360)]
    placed = []
    for crop, (x, y) in zip(crops, slots):
        h = 260
        w = int(crop.shape[1] * h / crop.shape[0])
        img = cv2.resize(crop, (w, h))
        if w > 240:                            # keep wide crops inside their slot
            img = img[:, (w - 240) // 2:(w - 240) // 2 + 240]
        placed.append((img, x, y))

    if shutil.which("ffmpeg"):
        proc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                                 "-s", f"{W}x{H}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
                                 "-pix_fmt", "yuv420p", out], stdin=subprocess.PIPE)
        write, finish = (lambda f: proc.stdin.write(f.tobytes())), (lambda: (proc.stdin.close(), proc.wait()))
    else:  # no ffmpeg (e.g. a Windows laptop): OpenCV's own encoder is enough for a test camera
        vw = cv2.VideoWriter(out, cv2.VideoWriter_fourcc(*"mp4v"), fps, (W, H))
        write, finish = vw.write, vw.release
    for i in range(seconds * fps):
        t = i / fps
        frame = bg.copy()
        for k, (img, x, y) in enumerate(placed):
            if k == 5 and 60 <= t < 80:      # one student steps out and returns
                continue
            frame[y:y + img.shape[0], x:x + img.shape[1]] = img
        if 100 <= t < 108:                    # camera covered
            frame[:] = 5
        write(frame)
    finish()
    print(out, os.path.getsize(out), "bytes")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "synthetic_exam.mp4")
