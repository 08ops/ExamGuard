"""Builds the post-exam review report for one exam session."""
from __future__ import annotations

from collections import Counter, defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from .catalog import EVENT_TYPES, SEVERITY_WEIGHT
from .models import Camera, Event, ExamSession, SessionCamera
from .serialize import coverage_out, event_out, seat_key, session_out


def event_points(e: Event) -> float:
    """How much one flag adds to a seat's review priority. Dismissed flags add nothing."""
    if e.review_status == "dismissed":
        return 0.0
    weight = EVENT_TYPES.get(e.type, {}).get("weight", 1.0)
    return weight * SEVERITY_WEIGHT.get(e.severity, 1.0) * max(e.score, 0.05)


def build_report(db: Session, s: ExamSession) -> dict:
    events = list(db.scalars(select(Event).where(Event.session_id == s.id).order_by(Event.started_at)))
    cameras = list(db.scalars(select(Camera).where(Camera.room_id == s.room_id).order_by(Camera.name)))
    coverage_rows = {sc.camera_id: sc for sc in db.scalars(
        select(SessionCamera).where(SessionCamera.session_id == s.id))}

    exam_seconds = max((s.ends_at - s.starts_at).total_seconds(), 1)
    coverage = []
    for cam in cameras:
        sc = coverage_rows.get(cam.id)
        if sc:
            row = coverage_out(sc)
            row["coverage_pct"] = round(min(100.0, 100.0 * sc.seconds_analysed / exam_seconds), 1)
        else:
            row = {"camera_id": cam.id, "camera_name": cam.name, "state": "no_data" if cam.enabled else "disabled",
                   "coverage_pct": 0.0, "seconds_analysed": 0, "seconds_offline": 0, "seats_detected": 0,
                   "frames_processed": 0, "last_error": ""}
        coverage.append(row)

    seats: dict[tuple, dict] = defaultdict(lambda: {"points": 0.0, "events": 0, "pending": 0,
                                                     "confirmed": 0, "types": Counter()})
    for e in events:
        involved = [seat_key(e)] + [x for x in (e.other_seats or []) if x]
        for i, label in enumerate(involved):
            key = (e.camera_id, label)
            row = seats[key]
            # Shared events (two seats) count fully for the main seat and half for the other.
            row["points"] += event_points(e) * (1.0 if i == 0 else 0.5)
            row["events"] += 1
            row["pending"] += e.review_status == "pending"
            row["confirmed"] += e.review_status == "confirmed"
            row["types"][e.type] += 1

    cam_names = {c.id: c.name for c in cameras}
    seat_rows = sorted(
        ({"camera_id": cid, "camera_name": cam_names.get(cid, str(cid)), "seat_label": label,
          "priority": round(v["points"], 2), "events": v["events"], "pending": v["pending"],
          "confirmed": v["confirmed"],
          "types": [{"type": t, "label": EVENT_TYPES.get(t, {}).get("label", t), "count": n}
                    for t, n in v["types"].most_common()]}
         for (cid, label), v in seats.items()),
        key=lambda r: (-r["priority"], r["camera_name"], r["seat_label"]))

    by_type = Counter(e.type for e in events)
    by_status = Counter(e.review_status for e in events)
    by_sev = Counter(e.severity for e in events)
    return {
        "session": session_out(s),
        "coverage": coverage,
        "summary": {
            "events_total": len(events),
            "by_type": [{"type": t, "label": EVENT_TYPES.get(t, {}).get("label", t), "count": n}
                        for t, n in by_type.most_common()],
            "by_severity": dict(by_sev),
            "by_review_status": {k: by_status.get(k, 0) for k in ("pending", "confirmed", "dismissed")},
            "seats_flagged": len({k for k in seats if k[1] not in ("whole camera", "seat not mapped")}),
        },
        "seats": seat_rows,
        "events": [event_out(e) for e in events],
        "disclaimer": ("Flags are automatic prompts for human review based on posture and object "
                       "detection. They are not evidence of misconduct on their own; every flag must be "
                       "checked against the clip and the invigilators' own observations."),
    }
