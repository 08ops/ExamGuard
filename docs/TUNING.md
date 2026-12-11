# Tuning detection

Every hall is different (camera height, lens, how tightly students sit), so plan one tuning session
per camera before real exams. The goal is a report that a person can review in 10–15 minutes per
exam: all the moments worth looking at, and not too many that are not.

## 1. Record and replay

Record 20–30 minutes from each camera during a mock exam (ask a few volunteers to act out phone use,
looking across, leaning together and passing a note). Then on the edge box:

```bash
docker compose run --rm -v $PWD/mock:/mock edge replay /mock/LT1_front.mp4 \
    --view front --debug-video --out /mock/LT1_front_out
```

- `debug.mp4`: every analysed frame with persons, seat labels, keypoints, phones and the live
  head-turn value next to each seat label (e.g. `R2-S04 +0.31`).
- `events.jsonl` + `clips/`: the flags that would have been raised.
- Try settings without editing anything: `--settings '{"head_turn_threshold": 0.3, "lean_ratio": 0.5}'`.

When the flags look right, paste the same JSON into the camera's **Detection overrides** in the
dashboard.

## 2. Settings reference

All of these live under `detection:` in `config.yaml` (defaults for every camera) and can be
overridden per camera in the dashboard.

| Setting | Default | Raise it to… | Lower it to… |
|---|---|---|---|
| `calibration_s` | 180 | wait longer before numbering seats (late arrivals) | number seats sooner |
| `seat_settle_s` | 45 | ignore people who only stop briefly | map seats faster |
| `ignore_zones` | `[]` | — | list of polygons (0–1 image coordinates) to ignore: invigilator desk, doors, aisles |
| `phone_window_s` / `phone_min_fraction` | 3.0 / 0.4 | need a phone seen more consistently (fewer false alarms, e.g. calculators) | catch quicker glances at a phone |
| `object_conf` (under `models`) | 0.30 | fewer false phones | find more, smaller phones |
| `head_turn_threshold` | 0.22 | only flag strong head turns | flag milder turns |
| `head_turn_min_s` | 4.0 | only long looks | shorter looks |
| `glance_count` / `glance_window_s` | 4 / 60 | fewer "repeated glancing" flags | more |
| `lean_ratio` | 0.55 | flag smaller lean-ins (closer to 1.0 = any) | only heads almost touching |
| `lean_min_s` | 3.0 | only longer lean-ins | shorter |
| `reach_fraction` | 0.7 | only deep reaches into the next seat | shallower reaches |
| `left_seat_min_s` / `vacant_min_s` | 10 / 60 | ignore short stand-ups | flag shorter absences |
| `flag_permanent_departures` | false | — | `true` also flags students who leave and do not return |
| `quiet_end_min` | 10 | no left-seat flags while scripts are collected | — |

Example ignore zone (the bottom-left quarter of the picture, where the invigilators sit):

```json
{"ignore_zones": [[[0, 0.75], [0.3, 0.75], [0.3, 1.0], [0, 1.0]]]}
```

## 3. Model size and resolution

| Situation | Suggested `models` settings |
|---|---|
| Small room, CPU box | `yolo11s-pose.pt`, `yolo11s.pt`, `imgsz: 960` |
| Large hall, GPU | `yolo11m-pose.pt`, `yolo11m.pt`, `imgsz: 1280` |
| Phones missed at the back | add `tiles: [2, 2]` (object model runs on 4 tiles; ~4× its cost) |
| Box can't keep up (fps in the Edge boxes page well below `processing.fps`) | lower `imgsz`, use `n`/`s` models, or `processing.fps: 2` |

## 4. Custom objects

The default object model knows everyday objects (phone, laptop, book…). To flag calculators
separately, earpieces, smartwatches, crib notes or answer sheets being passed, train a YOLO model on
a few hundred labelled frames from your own halls (Ultralytics docs: *Train*), then map its class
names:

```yaml
models:
  objects: /models/exam-objects.pt
detection:
  object_classes:
    phone: phone_use
    smartwatch: device_visible
    earpiece: device_visible
    calculator: ""          # recognised but never flagged
```

## 5. Check it is working

- **Edge boxes** page: each camera in an exam shows `active` and its analysed fps.
- **Report → Camera coverage**: % of the exam each camera actually analysed and how many seats it
  mapped. Investigate anything below ~95 % or a seat count far from the number of candidates.
