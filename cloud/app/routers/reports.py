"""Post-exam review: reports, flag review, clip playback, CSV export."""
from __future__ import annotations

import csv
import io
import re

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..catalog import EVENT_TYPES
from ..config import settings
from ..db import get_db
from ..models import AuditLog, Event, ExamSession, User
from ..reports import build_report
from ..security import audit, current_user, require_admin
from ..serialize import event_out
from ..timeutil import iso, utcnow

router = APIRouter(prefix="/api", tags=["reports"])
_MEDIA_RE = re.compile(r"^[A-Za-z0-9-]{8,40}\.(mp4|jpg)$")


def _cell(v) -> str:
    """Stop spreadsheet apps from running text such as a review note as a formula."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


@router.get("/catalog")
def catalog(_: User = Depends(current_user)):
    return {"event_types": EVENT_TYPES}


@router.get("/sessions/{session_id}/report")
def report(session_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = db.get(ExamSession, session_id)
    if not s:
        raise HTTPException(404, "Exam not found")
    audit(db, user.username, "view_report", f"session:{s.id}", s.course_code)
    db.commit()
    return build_report(db, s)


class ReviewIn(BaseModel):
    review_status: str = Field(pattern="^(pending|confirmed|dismissed)$")
    review_note: str = ""


@router.patch("/events/{event_id}")
def review_event(event_id: str, body: ReviewIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    e = db.get(Event, event_id)
    if not e:
        raise HTTPException(404, "Flag not found")
    e.review_status = body.review_status
    e.review_note = body.review_note[:4000]
    e.reviewed_by = user.username if body.review_status != "pending" else ""
    e.reviewed_at = utcnow() if body.review_status != "pending" else None
    audit(db, user.username, "review_event", f"event:{e.id}", f"{body.review_status}: {body.review_note[:200]}")
    db.commit()
    return event_out(e)


@router.get("/media/{session_id}/{filename}")
def media(session_id: int, filename: str, _: User = Depends(current_user)):
    if not _MEDIA_RE.match(filename):
        raise HTTPException(400, "Bad file name")
    path = (settings.media_dir / str(session_id) / filename).resolve()
    if settings.media_dir not in path.parents or not path.exists():
        raise HTTPException(404, "Media not found (it may have passed its retention period)")
    media_type = "video/mp4" if filename.endswith(".mp4") else "image/jpeg"
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "private, max-age=3600"})


@router.get("/sessions/{session_id}/report.csv")
def report_csv(session_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = db.get(ExamSession, session_id)
    if not s:
        raise HTTPException(404, "Exam not found")
    events = db.scalars(select(Event).where(Event.session_id == s.id).order_by(Event.started_at))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["course_code", "room", "camera", "seat", "other_seats", "behaviour", "severity", "score",
                "started_at_utc", "ended_at_utc", "review_status", "reviewed_by", "review_note", "event_id"])
    for e in events:
        w.writerow([_cell(x) for x in (
            s.course_code, s.room.name if s.room else "", e.camera.name if e.camera else "",
            e.seat_label, " ".join(e.other_seats or []), EVENT_TYPES.get(e.type, {}).get("label", e.type),
            e.severity, f"{e.score:.2f}", iso(e.started_at), iso(e.ended_at), e.review_status,
            e.reviewed_by, e.review_note, e.id)])
    audit(db, user.username, "export_report", f"session:{s.id}")
    db.commit()
    name = f"{s.course_code}_{s.starts_at:%Y%m%d}_flags.csv".replace(" ", "_")
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename={name}"})


@router.get("/audit")
def audit_log(limit: int = 200, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(AuditLog).order_by(AuditLog.at.desc()).limit(min(limit, 1000)))
    return [{"at": iso(a.at), "actor": a.actor, "action": a.action, "target": a.target, "detail": a.detail}
            for a in rows]
