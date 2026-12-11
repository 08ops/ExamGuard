"""Endpoints used by the on-campus edge agents (authenticated with a per-site API key)."""
from __future__ import annotations

import re
import shutil
from datetime import timedelta

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..catalog import EVENT_TYPES
from ..config import settings
from ..db import get_db
from ..models import Camera, Event, ExamSession, Room, SessionCamera, Site
from ..security import current_site
from ..serialize import camera_out
from ..timeutil import iso, parse_dt, utcnow

router = APIRouter(prefix="/api/edge", tags=["edge"])
_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,40}$")


def _site_cameras(db: Session, site: Site) -> list[Camera]:
    return list(db.scalars(
        select(Camera).join(Room).where(Room.site_id == site.id).order_by(Camera.id)))


@router.get("/schedule")
def schedule(horizon_hours: int = 24, site: Site = Depends(current_site), db: Session = Depends(get_db)):
    """Cameras this site must watch and the exams (in their rooms) in the coming hours."""
    now = utcnow()
    cameras = _site_cameras(db, site)
    room_ids = {c.room_id for c in cameras}
    sessions = []
    if room_ids:
        q = select(ExamSession).where(
            ExamSession.room_id.in_(room_ids),
            ExamSession.ends_at >= now - timedelta(hours=2),
            ExamSession.starts_at <= now + timedelta(hours=horizon_hours),
        ).order_by(ExamSession.starts_at)
        for s in db.scalars(q):
            sessions.append({
                "id": s.id, "course_code": s.course_code, "title": s.title, "room_id": s.room_id,
                "starts_at": iso(s.starts_at), "ends_at": iso(s.ends_at),
                "active_from": iso(s.active_from), "active_until": iso(s.active_until),
                "expected_candidates": s.expected_candidates,
            })
    site.last_seen_at = now
    db.commit()
    return {"server_time": iso(now), "site": {"id": site.id, "name": site.name},
            "cameras": [camera_out(c) for c in cameras], "sessions": sessions}


class CameraStatus(BaseModel):
    camera_id: int
    session_id: int | None = None
    # Shown in the dashboard, so only known words are accepted.
    state: str = Field("idle", pattern="^(idle|starting|active|reconnecting|error|completed)$")
    fps: float = 0
    frames_processed: int = 0
    seconds_analysed: float = 0
    seconds_offline: float = 0
    seats: int = 0
    error: str = ""


class HeartbeatIn(BaseModel):
    agent_version: str = ""
    hostname: str = ""
    cameras: list[CameraStatus] = Field(default_factory=list)
    queue_depth: int = 0


def _coverage(db: Session, session_id: int, camera_id: int) -> SessionCamera:
    sc = db.scalar(select(SessionCamera).where(
        SessionCamera.session_id == session_id, SessionCamera.camera_id == camera_id))
    if not sc:
        sc = SessionCamera(session_id=session_id, camera_id=camera_id, state="waiting", frames_processed=0,
                           seconds_analysed=0.0, seconds_offline=0.0, seats_detected=0, last_error="")
        db.add(sc)
    return sc


def _check_camera_session(db: Session, site: Site, camera_id: int, session_id: int) -> tuple[Camera, ExamSession]:
    cam = db.get(Camera, camera_id)
    if not cam or not cam.room or cam.room.site_id != site.id:
        raise HTTPException(403, "Camera does not belong to this site")
    sess = db.get(ExamSession, session_id)
    if not sess or sess.room_id != cam.room_id:
        raise HTTPException(400, "Camera is not in this exam's room")
    return cam, sess


@router.post("/heartbeat")
def heartbeat(body: HeartbeatIn, site: Site = Depends(current_site), db: Session = Depends(get_db)):
    now = utcnow()
    site.last_seen_at = now
    site.agent_version = body.agent_version[:40]
    site.status = {"hostname": body.hostname, "queue_depth": body.queue_depth, "at": iso(now),
                   "cameras": [c.model_dump() for c in body.cameras]}
    for c in body.cameras:
        if c.session_id is None:
            continue
        try:
            _check_camera_session(db, site, c.camera_id, c.session_id)
        except HTTPException:
            continue
        sc = _coverage(db, c.session_id, c.camera_id)
        if c.state in ("active", "reconnecting"):
            sc.state = "active"  # also re-opens a camera that was restarted after it completed
        elif c.state == "error" and sc.state != "completed":
            sc.state = "error"
        sc.started_at = sc.started_at or now
        sc.frames_processed = max(sc.frames_processed, c.frames_processed)
        sc.seconds_analysed = max(sc.seconds_analysed, c.seconds_analysed)
        sc.seconds_offline = max(sc.seconds_offline, c.seconds_offline)
        sc.seats_detected = max(sc.seats_detected, c.seats)
        sc.last_error = c.error[:1000]
        sc.updated_at = now
    db.commit()
    return {"ok": True, "server_time": iso(now)}


class EventIn(BaseModel):
    id: str
    session_id: int
    camera_id: int
    type: str
    severity: str = Field("medium", pattern="^(low|medium|high)$")
    score: float = Field(0.5, ge=0, le=1)
    seat_label: str = ""
    other_seats: list[str] = Field(default_factory=list)
    started_at: str
    ended_at: str
    details: dict = Field(default_factory=dict)


@router.post("/events")
def post_event(body: EventIn, site: Site = Depends(current_site), db: Session = Depends(get_db)):
    if not _ID_RE.match(body.id):
        raise HTTPException(400, "Bad event id")
    if body.type not in EVENT_TYPES:
        raise HTTPException(400, f"Unknown event type {body.type}")
    _check_camera_session(db, site, body.camera_id, body.session_id)
    e = db.get(Event, body.id)
    if e is None:
        e = Event(id=body.id)
        db.add(e)
    elif e.session_id != body.session_id:
        raise HTTPException(409, "Event id already used")
    e.session_id, e.camera_id, e.type = body.session_id, body.camera_id, body.type
    e.severity, e.score = body.severity, body.score
    e.seat_label, e.other_seats = body.seat_label[:40], body.other_seats[:10]
    e.started_at, e.ended_at = parse_dt(body.started_at), parse_dt(body.ended_at)
    e.details = body.details
    db.commit()
    return {"ok": True, "id": e.id}


@router.post("/events/{event_id}/media")
def post_media(
    event_id: str,
    clip: UploadFile | None = File(None),
    snapshot: UploadFile | None = File(None),
    site: Site = Depends(current_site),
    db: Session = Depends(get_db),
):
    e = db.get(Event, event_id)
    if not e:
        raise HTTPException(404, "Upload the event before its media")
    _check_camera_session(db, site, e.camera_id, e.session_id)
    folder = settings.media_dir / str(e.session_id)
    folder.mkdir(parents=True, exist_ok=True)
    limit = settings.max_upload_mb * 1024 * 1024
    for upload, suffix, attr in ((clip, ".mp4", "clip_path"), (snapshot, ".jpg", "snapshot_path")):
        if upload is None:
            continue
        dest = folder / f"{e.id}{suffix}"
        tmp = dest.with_suffix(suffix + ".part")
        with tmp.open("wb") as fh:
            shutil.copyfileobj(upload.file, fh, length=1024 * 1024)
        if tmp.stat().st_size > limit:
            tmp.unlink()
            raise HTTPException(413, "File too large")
        tmp.replace(dest)
        setattr(e, attr, f"{e.session_id}/{dest.name}")
    db.commit()
    return {"ok": True}


class CompleteIn(BaseModel):
    frames_processed: int = 0
    seconds_analysed: float = 0
    seconds_offline: float = 0
    seats: int = 0
    error: str = ""


@router.post("/sessions/{session_id}/cameras/{camera_id}/complete")
def complete(session_id: int, camera_id: int, body: CompleteIn,
             site: Site = Depends(current_site), db: Session = Depends(get_db)):
    """The edge has finished analysing this camera for this exam and uploaded all its events."""
    _check_camera_session(db, site, camera_id, session_id)
    sc = _coverage(db, session_id, camera_id)
    now = utcnow()
    sc.state = "completed"
    sc.started_at = sc.started_at or now
    sc.ended_at = now
    sc.frames_processed = max(sc.frames_processed, body.frames_processed)
    sc.seconds_analysed = max(sc.seconds_analysed, body.seconds_analysed)
    sc.seconds_offline = max(sc.seconds_offline, body.seconds_offline)
    sc.seats_detected = max(sc.seats_detected, body.seats)
    if body.error:
        sc.last_error = body.error[:1000]
    sc.updated_at = now
    db.commit()
    return {"ok": True}
