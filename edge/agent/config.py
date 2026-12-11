"""Edge agent configuration: YAML file + ${ENV} expansion + per-camera overrides from the cloud."""
from __future__ import annotations

import copy
import os
import re
from pathlib import Path
from typing import Any

import yaml

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

DEFAULTS: dict[str, Any] = {
    "cloud_url": "http://localhost:8000",
    "api_key": "${EDGE_API_KEY}",
    "data_dir": "./edge-data",
    "poll_interval_s": 30,
    "heartbeat_interval_s": 30,
    "models": {
        "pose": "yolo11s-pose.pt",      # person boxes + 17 body keypoints (head, shoulders, wrists ...)
        "objects": "yolo11s.pt",        # phones, laptops (COCO classes) or your own fine-tuned model
        "device": "auto",               # auto | cpu | cuda:0 | mps
        "imgsz": 1280,                  # larger finds small/far students and phones; costs more compute
        "person_conf": 0.35,
        "object_conf": 0.30,
        "tiles": [1, 1],                # e.g. [2, 2] runs the object model on 4 overlapping tiles for tiny phones
        "tracker": "bytetrack_exam.yaml",
    },
    "processing": {
        "fps": 3,                       # analysed frames per second per camera
        "reconnect_max_backoff_s": 30,
    },
    "clips": {
        "fps": 8,
        "width": 960,
        "jpeg_quality": 80,
        "pre_s": 6,                     # seconds of video kept before a flag starts
        "post_s": 4,
        "max_s": 60,                    # longest clip per flag (the flag itself may last longer)
        "crf": 26,
    },
    # Behaviour thresholds. Every key can be overridden per camera in the dashboard (camera "settings").
    "detection": {
        "object_classes": {             # model class name -> flag type
            "cell phone": "phone_use",
            "laptop": "device_visible",
        },
        "calibration_s": 180,           # seats are mapped during the first minutes of the exam
        "seat_settle_s": 45,            # a person still this long becomes a seat
        "rebind_s": 3,
        "late_seat_grace_min": 20,      # new seats after this many minutes are "unexpected_person"
        "quiet_end_min": 10,            # no left-seat flags in the last minutes (students handing in)
        "ignore_zones": [],             # [[ [x,y], ... ], ...] normalised 0-1 polygons: invigilator desk, aisles, doors

        "phone_window_s": 3.0,
        "phone_min_fraction": 0.4,
        "device_window_s": 6.0,
        "device_min_fraction": 0.6,

        "head_turn_threshold": 0.22,    # nose offset vs shoulders, relative to the student's own normal posture
        "head_turn_min_s": 4.0,
        "glance_min_s": 0.6,
        "glance_count": 4,
        "glance_window_s": 60,

        "lean_ratio": 0.55,             # head distance / normal head distance between neighbours
        "lean_min_s": 3.0,

        "reach_fraction": 0.7,          # wrist past 70 % of the way to the neighbour's seat centre
        "reach_min_s": 1.0,

        "left_seat_min_s": 10,
        "vacant_min_s": 60,
        "flag_permanent_departures": False,  # flag students who leave and do not return (e.g. finished early)

        "obstruction_min_s": 5,
        "feed_lost_min_s": 20,

        "event_gap_s": 3.0,             # a flag ends after this long without the behaviour
        "event_merge_s": 8.0,           # repeats closer than this are merged into one flag
    },
}


def expand_env(value: Any, missing: list[str] | None = None) -> Any:
    """Replace ${VAR} with environment values (recursively). Missing names are collected."""
    if isinstance(value, str):
        def repl(m: re.Match) -> str:
            name = m.group(1)
            if name not in os.environ:
                if missing is not None:
                    missing.append(name)
                return m.group(0)
            return os.environ[name]
        return _VAR.sub(repl, value)
    if isinstance(value, dict):
        return {k: expand_env(v, missing) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env(v, missing) for v in value]
    return value


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_env_file(path: str | Path) -> None:
    """Minimal .env loader (KEY=VALUE lines) so the agent also runs outside Docker."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_config(path: str | Path | None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    if path and Path(path).exists():
        cfg = deep_merge(cfg, yaml.safe_load(Path(path).read_text()) or {})
    for env_key, cfg_key in (("CLOUD_URL", "cloud_url"), ("EDGE_DATA_DIR", "data_dir")):
        if os.environ.get(env_key):
            cfg[cfg_key] = os.environ[env_key]
    cfg = expand_env(cfg)
    cfg["cloud_url"] = str(cfg["cloud_url"]).rstrip("/")
    Path(cfg["data_dir"]).mkdir(parents=True, exist_ok=True)
    return cfg


def camera_detection_config(cfg: dict, camera_settings: dict | None) -> dict:
    """Global detection settings with one camera's overrides applied."""
    return deep_merge(cfg["detection"], camera_settings or {})
