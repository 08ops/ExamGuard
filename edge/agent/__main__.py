"""ExamGuard edge agent.

  python -m agent run                     follow the cloud timetable (default)
  python -m agent probe SOURCE            test a camera URL and save one frame
  python -m agent replay VIDEO            analyse a recorded exam video offline (for tuning)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import cv2

from .config import load_config, load_env_file


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("ultralytics").setLevel(logging.WARNING)


def cmd_run(args, cfg) -> None:
    from .runner import Agent
    Agent(cfg).run_forever()


def cmd_probe(args, cfg) -> None:
    from .config import expand_env
    from .sources import probe
    missing: list[str] = []
    source = expand_env(args.source, missing)
    if missing:
        sys.exit(f"Set these in .env first: {', '.join(missing)}")
    print(json.dumps(probe(source, args.out), indent=2))


class DebugVideo:
    """Writes every analysed frame with all detections, seat labels and head-turn values (for tuning)."""

    def __init__(self, path: Path, fps: float) -> None:
        self.path, self.fps, self.proc = path, fps, None

    def __call__(self, frame, fr, engine) -> None:
        img = frame.copy()
        scale = 1280 / img.shape[1]
        img = cv2.resize(img, (1280, int(round(img.shape[0] * scale / 2) * 2)))
        track_seat = {s.track_id: s for s in engine.seats.values() if s.track_id is not None}
        for p in fr.persons:
            x1, y1, x2, y2 = (p.box * scale).astype(int)
            seat = track_seat.get(p.track_id)
            colour = (80, 200, 80) if seat else (180, 180, 180)
            cv2.rectangle(img, (x1, y1), (x2, y2), colour, 1)
            text = f"{seat.label or '#' + str(seat.id)}" if seat else f"t{p.track_id}"
            h = p.head_offset()
            if seat and h is not None and seat.head_base() is not None:
                text += f" {h - seat.head_base():+.2f}"
            cv2.putText(img, text, (x1, max(12, y1 - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.4, colour, 1, cv2.LINE_AA)
            for x, y, c in p.kpts[:11]:
                if c > 0.5:
                    cv2.circle(img, (int(x * scale), int(y * scale)), 2, (255, 200, 0), -1)
        for d in fr.objects:
            x1, y1, x2, y2 = (d.box * scale).astype(int)
            cv2.rectangle(img, (x1, y1), (x2, y2), (0, 215, 255), 2)
            cv2.putText(img, f"{d.cls} {d.conf:.2f}", (x1, y1 - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 215, 255), 1)
        active = ", ".join(sorted({f.type for f in engine.book.active()}))
        cv2.putText(img, f"t={fr.t - engine.exam_start:7.1f}s seats={len(engine.seats)} {active}", (8, 20),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        if self.proc is None:
            h, w = img.shape[:2]
            self.proc = subprocess.Popen(
                ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}",
                 "-r", str(self.fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                 "-pix_fmt", "yuv420p", str(self.path)], stdin=subprocess.PIPE)
        self.proc.stdin.write(img.tobytes())

    def close(self) -> None:
        if self.proc:
            self.proc.stdin.close()
            self.proc.wait()


def cmd_replay(args, cfg) -> None:
    from .config import deep_merge
    from .sources import FileReplayReader
    from .worker import CameraWorker, FolderSink

    out = Path(args.out)
    if out.exists() and any(out.iterdir()) and not args.force:
        sys.exit(f"{out} is not empty (use --force)")
    out.mkdir(parents=True, exist_ok=True)
    for f in ("events.jsonl", "summary.json", "debug.mp4"):
        (out / f).unlink(missing_ok=True)
    if (out / "clips").exists():
        for f in (out / "clips").iterdir():
            f.unlink()
    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        sys.exit(f"cannot open {args.video}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    duration = (cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) / fps
    cap.release()

    overrides = json.loads(args.settings) if args.settings else {}
    if args.calibration_s is not None:
        overrides["calibration_s"] = args.calibration_s
    overrides.setdefault("quiet_end_min", 0)
    cfg["detection"] = deep_merge(cfg["detection"], overrides)
    for k in ("pose", "objects", "device"):
        if getattr(args, k):
            cfg["models"][k] = getattr(args, k)
    if args.imgsz:
        cfg["models"]["imgsz"] = args.imgsz
    if args.fps:
        cfg["processing"]["fps"] = args.fps

    t0 = time.time()
    session = {"id": 0, "course_code": Path(args.video).stem, "active_from": t0,
               "starts_at": t0 + args.exam_starts_after, "ends_at": t0 + duration + 1, "active_until": t0 + duration + 1}
    camera = {"id": 0, "name": args.camera_name, "source": f"file:{args.video}", "view": args.view, "settings": {}}
    dbg = DebugVideo(out / "debug.mp4", cfg["processing"]["fps"]) if args.debug_video else None
    sink = FolderSink(out)
    w = CameraWorker(cfg, camera, session, sink, replay=True, on_frame=dbg)
    started = time.time()
    w.run()
    if dbg:
        dbg.close()
    took = time.time() - started
    print(json.dumps({"video_seconds": round(duration, 1), "processing_seconds": round(took, 1),
                      "frames_analysed": w.status.frames_processed, "seats": w.status.seats,
                      "flags": len(sink.events), "error": w.status.error or None,
                      "by_type": {t: sum(1 for e in sink.events if e["type"] == t)
                                  for t in sorted({e["type"] for e in sink.events})},
                      "output": str(out)}, indent=2))
    _ = FileReplayReader  # imported for clarity of what replay uses


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m agent", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=os.environ.get("EDGE_CONFIG", "config.yaml"))
    ap.add_argument("--env-file", default=".env")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("run", help="follow the timetable from the cloud")
    p = sub.add_parser("probe", help="test a camera source")
    p.add_argument("source")
    p.add_argument("--out", default="probe.jpg")
    r = sub.add_parser("replay", help="analyse a recorded video offline")
    r.add_argument("video")
    r.add_argument("--out", default="replay-out")
    r.add_argument("--view", default="front", choices=["front", "back", "side"])
    r.add_argument("--camera-name", default="replay")
    r.add_argument("--exam-starts-after", type=float, default=0.0, help="seconds into the video")
    r.add_argument("--calibration-s", type=float, default=None)
    r.add_argument("--settings", help='JSON detection overrides, e.g. \'{"head_turn_threshold":0.3}\'')
    r.add_argument("--pose")
    r.add_argument("--objects")
    r.add_argument("--device")
    r.add_argument("--imgsz", type=int)
    r.add_argument("--fps", type=float)
    r.add_argument("--debug-video", action="store_true", help="also write debug.mp4 with every detection drawn")
    r.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)

    load_env_file(args.env_file)
    _setup_logging(args.verbose)
    cfg = load_config(args.config)
    {"probe": cmd_probe, "replay": cmd_replay}.get(args.cmd or "run", cmd_run)(args, cfg)


if __name__ == "__main__":
    main()
