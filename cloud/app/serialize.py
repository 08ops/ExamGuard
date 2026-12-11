from __future__ import annotations

from .catalog import EVENT_TYPES
from .models import Camera, Event, ExamSession, Room, SessionCamera, Site, User
from .timeutil import iso, utcnow


def user_out(u: User) -> dict:
    return {
        "id": u.id, "username": u.username, "full_name": u.full_name, "email": u.email,
        "role": u.role, "is_active": u.is_active, "created_at": iso(u.created_at),
    }


def site_out(s: Site) -> dict:
    online = bool(s.last_seen_at and (utcnow() - s.last_seen_at).total_seconds() < 180)
    return {
        "id": s.id, "name": s.name, "notes": s.notes, "key_prefix": s.api_key_prefix,
        "last_seen_at": iso(s.last_seen_at), "online": online, "agent_version": s.agent_version,
        "status": s.status or {}, "room_ids": [r.id for r in s.rooms],
    }


def room_out(r: Room) -> dict:
    return {
        "id": r.id, "name": r.name, "building": r.building, "capacity": r.capacity,
        "site_id": r.site_id, "site_name": r.site.name if r.site else None,
        "camera_count": len(r.cameras),
    }


def camera_out(c: Camera) -> dict:
    return {
        "id": c.id, "room_id": c.room_id, "room_name": c.room.name if c.room else None,
        "name": c.name, "source": c.source, "view": c.view, "enabled": c.enabled,
        "settings": c.settings or {},
    }


def session_out(s: ExamSession, counts: dict | None = None) -> dict:
    out = {
        "id": s.id, "course_code": s.course_code, "title": s.title,
        "room_id": s.room_id, "room_name": s.room.name if s.room else None,
        "starts_at": iso(s.starts_at), "ends_at": iso(s.ends_at),
        "pre_buffer_min": s.pre_buffer_min, "post_buffer_min": s.post_buffer_min,
        "active_from": iso(s.active_from), "active_until": iso(s.active_until),
        "expected_candidates": s.expected_candidates, "invigilators": s.invigilators,
        "notes": s.notes, "status": s.status(), "report_ready_at": iso(s.report_ready_at),
    }
    if counts is not None:
        out.update(counts)
    return out


def coverage_out(sc: SessionCamera) -> dict:
    return {
        "camera_id": sc.camera_id, "camera_name": sc.camera.name if sc.camera else None,
        "state": sc.state, "started_at": iso(sc.started_at), "ended_at": iso(sc.ended_at),
        "frames_processed": sc.frames_processed, "seconds_analysed": round(sc.seconds_analysed, 1),
        "seconds_offline": round(sc.seconds_offline, 1), "seats_detected": sc.seats_detected,
        "last_error": sc.last_error, "updated_at": iso(sc.updated_at),
    }


CAMERA_WIDE = {"camera_obstructed", "feed_lost"}


def seat_key(e: Event) -> str:
    """Seat label, or a group name for flags that are not about one seat."""
    if e.seat_label:
        return e.seat_label
    return "whole camera" if e.type in CAMERA_WIDE else "seat not mapped"


def event_out(e: Event) -> dict:
    meta = EVENT_TYPES.get(e.type, {})
    base = f"/api/media/{e.session_id}/"
    return {
        "id": e.id, "session_id": e.session_id, "camera_id": e.camera_id,
        "camera_name": e.camera.name if e.camera else None,
        "type": e.type, "type_label": meta.get("label", e.type), "group": meta.get("group", "Other"),
        "severity": e.severity, "score": round(e.score, 3),
        "seat_label": e.seat_label, "other_seats": e.other_seats or [], "seat_key": seat_key(e),
        "started_at": iso(e.started_at), "ended_at": iso(e.ended_at),
        "duration_s": round((e.ended_at - e.started_at).total_seconds(), 1),
        "details": e.details or {},
        "clip_url": base + e.clip_path.split("/")[-1] if e.clip_path else None,
        "snapshot_url": base + e.snapshot_path.split("/")[-1] if e.snapshot_path else None,
        "media_deleted": e.media_deleted_at is not None,
        "review_status": e.review_status, "review_note": e.review_note,
        "reviewed_by": e.reviewed_by, "reviewed_at": iso(e.reviewed_at),
    }
