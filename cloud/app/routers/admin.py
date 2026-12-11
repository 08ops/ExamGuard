"""Admin management: users, edge sites, rooms, cameras and the exam timetable."""
from __future__ import annotations

import csv
import io
from datetime import timedelta

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..media import event_files, remove_files, remove_session_media
from ..models import Camera, Event, ExamSession, Room, Site, User
from ..security import audit, current_user, generate_api_key, hash_password, require_admin
from ..serialize import camera_out, room_out, session_out, site_out, user_out
from ..timeutil import local_to_utc, parse_dt

router = APIRouter(prefix="/api", tags=["admin"])


# ------------------------------------------------------------------ users
class UserIn(BaseModel):
    username: str = Field(min_length=2, max_length=80)
    full_name: str = ""
    email: str = ""
    role: str = Field("reviewer", pattern="^(admin|reviewer)$")
    password: str | None = None
    is_active: bool = True


@router.get("/users")
def list_users(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    return [user_out(u) for u in db.scalars(select(User).order_by(User.username))]


@router.post("/users")
def create_user(body: UserIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    username = body.username.strip()
    if len(username) < 2:
        raise HTTPException(400, "Username must be at least 2 characters")
    if not body.password or len(body.password) < 10:
        raise HTTPException(400, "Password must be at least 10 characters")
    if db.scalar(select(User).where(User.username == username)):
        raise HTTPException(409, "Username already exists")
    u = User(username=username, full_name=body.full_name, email=body.email,
             role=body.role, is_active=body.is_active, password_hash=hash_password(body.password))
    db.add(u)
    audit(db, admin.username, "create_user", username, body.role)
    db.commit()
    return user_out(u)


@router.put("/users/{user_id}")
def update_user(user_id: int, body: UserIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    u = db.get(User, user_id) or _404("User")
    if u.role == "admin" and u.is_active and (body.role != "admin" or not body.is_active):
        other_admins = db.scalar(select(func.count()).select_from(User).where(
            User.role == "admin", User.is_active.is_(True), User.id != u.id))
        if not other_admins:
            raise HTTPException(409, "This is the last active admin. Make another user an admin first.")
    u.full_name, u.email, u.role, u.is_active = body.full_name, body.email, body.role, body.is_active
    if body.password:
        if len(body.password) < 10:
            raise HTTPException(400, "Password must be at least 10 characters")
        u.password_hash = hash_password(body.password)
    audit(db, admin.username, "update_user", u.username, body.role)
    db.commit()
    return user_out(u)


# ------------------------------------------------------------------ edge sites
class SiteIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    notes: str = ""


@router.get("/sites")
def list_sites(_: User = Depends(current_user), db: Session = Depends(get_db)):
    return [site_out(s) for s in db.scalars(select(Site).order_by(Site.name))]


@router.post("/sites")
def create_site(body: SiteIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if db.scalar(select(Site).where(Site.name == body.name)):
        raise HTTPException(409, "A site with this name exists")
    key, prefix, key_hash = generate_api_key()
    s = Site(name=body.name, notes=body.notes, api_key_hash=key_hash, api_key_prefix=prefix, status={})
    db.add(s)
    audit(db, admin.username, "create_site", body.name)
    db.commit()
    # The full key is shown once; put it in the edge box's .env as EDGE_API_KEY.
    return {**site_out(s), "api_key": key}


@router.post("/sites/{site_id}/rotate-key")
def rotate_key(site_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    s = db.get(Site, site_id) or _404("Site")
    key, prefix, key_hash = generate_api_key()
    s.api_key_hash, s.api_key_prefix = key_hash, prefix
    audit(db, admin.username, "rotate_site_key", s.name)
    db.commit()
    return {**site_out(s), "api_key": key}


@router.put("/sites/{site_id}")
def update_site(site_id: int, body: SiteIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    s = db.get(Site, site_id) or _404("Site")
    if db.scalar(select(Site).where(Site.name == body.name, Site.id != site_id)):
        raise HTTPException(409, "A site with this name exists")
    s.name, s.notes = body.name, body.notes
    db.commit()
    return site_out(s)


@router.delete("/sites/{site_id}")
def delete_site(site_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    s = db.get(Site, site_id) or _404("Site")
    audit(db, admin.username, "delete_site", s.name)
    db.delete(s)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ rooms
class RoomIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    building: str = ""
    capacity: int | None = None
    site_id: int | None = None


@router.get("/rooms")
def list_rooms(_: User = Depends(current_user), db: Session = Depends(get_db)):
    return [room_out(r) for r in db.scalars(select(Room).order_by(Room.name))]


@router.post("/rooms")
def create_room(body: RoomIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if db.scalar(select(Room).where(Room.name == body.name)):
        raise HTTPException(409, "A room with this name exists")
    r = Room(**body.model_dump())
    db.add(r)
    audit(db, admin.username, "create_room", body.name)
    db.commit()
    db.refresh(r)
    return room_out(r)


@router.put("/rooms/{room_id}")
def update_room(room_id: int, body: RoomIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    r = db.get(Room, room_id) or _404("Room")
    if db.scalar(select(Room).where(Room.name == body.name, Room.id != room_id)):
        raise HTTPException(409, "A room with this name exists")
    for k, v in body.model_dump().items():
        setattr(r, k, v)
    db.commit()
    db.refresh(r)
    return room_out(r)


@router.delete("/rooms/{room_id}")
def delete_room(room_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    r = db.get(Room, room_id) or _404("Room")
    if any(s.status() == "in_progress" for s in db.scalars(select(ExamSession).where(ExamSession.room_id == room_id))):
        raise HTTPException(409, "An exam is in progress in this room")
    session_ids = list(db.scalars(select(ExamSession.id).where(ExamSession.room_id == room_id)))
    camera_ids = list(db.scalars(select(Camera.id).where(Camera.room_id == room_id)))
    files = event_files(db, Event.camera_id.in_(camera_ids)) if camera_ids else []
    audit(db, admin.username, "delete_room", r.name)
    db.delete(r)
    db.commit()
    remove_files(files)
    remove_session_media(session_ids)
    return {"ok": True}


# ------------------------------------------------------------------ cameras
class CameraIn(BaseModel):
    room_id: int
    name: str = Field(min_length=1, max_length=120)
    source: str = Field(min_length=1)
    view: str = Field("front", pattern="^(front|back|side)$")
    enabled: bool = True
    settings: dict = Field(default_factory=dict)


@router.get("/cameras")
def list_cameras(room_id: int | None = None, _: User = Depends(current_user), db: Session = Depends(get_db)):
    q = select(Camera).order_by(Camera.room_id, Camera.name)
    if room_id:
        q = q.where(Camera.room_id == room_id)
    return [camera_out(c) for c in db.scalars(q)]


@router.post("/cameras")
def create_camera(body: CameraIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    db.get(Room, body.room_id) or _404("Room")
    c = Camera(**body.model_dump())
    db.add(c)
    audit(db, admin.username, "create_camera", body.name)
    db.commit()
    db.refresh(c)
    return camera_out(c)


@router.put("/cameras/{camera_id}")
def update_camera(camera_id: int, body: CameraIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    c = db.get(Camera, camera_id) or _404("Camera")
    for k, v in body.model_dump().items():
        setattr(c, k, v)
    audit(db, admin.username, "update_camera", c.name)
    db.commit()
    db.refresh(c)
    return camera_out(c)


@router.delete("/cameras/{camera_id}")
def delete_camera(camera_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    c = db.get(Camera, camera_id) or _404("Camera")
    files = event_files(db, Event.camera_id == camera_id)
    audit(db, admin.username, "delete_camera", c.name)
    db.delete(c)
    db.commit()
    remove_files(files)
    return {"ok": True}


# ------------------------------------------------------------------ exam timetable
class SessionIn(BaseModel):
    course_code: str = Field(min_length=1, max_length=40)
    title: str = ""
    room_id: int
    starts_at: str  # ISO 8601 (UTC "Z" or with offset)
    ends_at: str
    pre_buffer_min: int = Field(5, ge=0, le=120)
    post_buffer_min: int = Field(5, ge=0, le=120)
    expected_candidates: int | None = None
    invigilators: str = ""
    notes: str = ""


def _validate_session(db: Session, body: SessionIn, exclude_id: int | None = None):
    db.get(Room, body.room_id) or _404("Room")
    starts, ends = parse_dt(body.starts_at), parse_dt(body.ends_at)
    if ends <= starts:
        raise HTTPException(400, "The exam must end after it starts")
    if ends - starts > timedelta(hours=12):
        raise HTTPException(400, "An exam cannot be longer than 12 hours")
    # Exam mode runs from active_from to active_until (the exam plus its buffers). Two exams whose
    # windows overlap would make the cameras analyse the same room twice.
    active_from = starts - timedelta(minutes=body.pre_buffer_min)
    active_until = ends + timedelta(minutes=body.post_buffer_min)
    max_buffer = timedelta(minutes=120)
    nearby = db.scalars(select(ExamSession).where(
        ExamSession.room_id == body.room_id,
        ExamSession.starts_at < active_until + max_buffer, ExamSession.ends_at > active_from - max_buffer,
        ExamSession.id != (exclude_id or -1)))
    for other in nearby:
        if other.active_from < active_until and other.active_until > active_from:
            raise HTTPException(409, f"Room already booked for {other.course_code} at that time "
                                     "(including the minutes of exam mode before and after)")
    return starts, ends


@router.get("/sessions")
def list_sessions(
    frm: str | None = Query(None, alias="from"), to: str | None = None, room_id: int | None = None,
    order: str = Query("desc", pattern="^(asc|desc)$"), pending_only: bool = False,
    limit: int = Query(500, ge=1, le=2000),
    _: User = Depends(current_user), db: Session = Depends(get_db),
):
    """Exams, newest first by default. The dashboard asks for one window per tab, so a long
    timetable never pushes today's exams out of the list."""
    q = select(ExamSession).order_by(ExamSession.starts_at.asc() if order == "asc" else ExamSession.starts_at.desc())
    if frm:
        q = q.where(ExamSession.ends_at >= parse_dt(frm))
    if to:
        q = q.where(ExamSession.starts_at <= parse_dt(to))
    if room_id:
        q = q.where(ExamSession.room_id == room_id)
    if pending_only:
        q = q.where(ExamSession.id.in_(select(Event.session_id).where(Event.review_status == "pending")))
    sessions = list(db.scalars(q.limit(limit)))
    ids = [s.id for s in sessions]
    counts: dict[int, dict] = {i: {"events_total": 0, "events_pending": 0} for i in ids}
    if ids:
        rows = db.execute(
            select(Event.session_id, Event.review_status, func.count())
            .where(Event.session_id.in_(ids)).group_by(Event.session_id, Event.review_status))
        for sid, st, n in rows:
            counts[sid]["events_total"] += n
            if st == "pending":
                counts[sid]["events_pending"] += n
    return [session_out(s, counts[s.id]) for s in sessions]


@router.post("/sessions")
def create_session(body: SessionIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    starts, ends = _validate_session(db, body)
    s = ExamSession(**body.model_dump(exclude={"starts_at", "ends_at"}), starts_at=starts, ends_at=ends,
                    created_by=admin.username)
    db.add(s)
    audit(db, admin.username, "create_session", body.course_code)
    db.commit()
    db.refresh(s)
    return session_out(s)


@router.put("/sessions/{session_id}")
def update_session(session_id: int, body: SessionIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    s = db.get(ExamSession, session_id) or _404("Exam")
    starts, ends = _validate_session(db, body, exclude_id=session_id)
    for k, v in body.model_dump(exclude={"starts_at", "ends_at"}).items():
        setattr(s, k, v)
    s.starts_at, s.ends_at = starts, ends
    if s.status() != "ready":
        s.report_ready_at = None
    audit(db, admin.username, "update_session", s.course_code)
    db.commit()
    db.refresh(s)
    return session_out(s)


@router.delete("/sessions/{session_id}")
def delete_session(session_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    s = db.get(ExamSession, session_id) or _404("Exam")
    if s.status() == "in_progress":
        raise HTTPException(409, "This exam is in progress")
    audit(db, admin.username, "delete_session", s.course_code)
    db.delete(s)
    db.commit()
    remove_session_media([session_id])
    return {"ok": True}


CSV_COLUMNS = ["course_code", "title", "room", "date", "start_time", "end_time",
               "expected_candidates", "invigilators"]


@router.get("/sessions/import/template", tags=["admin"])
def csv_template(_: User = Depends(current_user)):
    from fastapi.responses import PlainTextResponse
    sample = ",".join(CSV_COLUMNS) + "\n" + \
        'CSC201,Data Structures,LT1,2026-12-14,09:00,11:00,120,"a.mensah@uni.edu;k.owusu@uni.edu"\n'
    return PlainTextResponse(sample, media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=timetable_template.csv"})


@router.post("/sessions/import")
async def import_sessions(
    file: UploadFile = File(...), timezone: str | None = None, dry_run: bool = False,
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    """Import an exam timetable CSV. Dates/times are local to TIMEZONE (or ?timezone=)."""
    try:
        text = (await file.read()).decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "The file is not UTF-8 text. In Excel, save it as 'CSV UTF-8 (Comma delimited)'.")
    reader = csv.DictReader(io.StringIO(text))
    missing = [c for c in ("course_code", "room", "date", "start_time", "end_time") if c not in (reader.fieldnames or [])]
    if missing:
        raise HTTPException(400, f"Missing columns: {', '.join(missing)}")
    rooms = {r.name.strip().lower(): r for r in db.scalars(select(Room))}
    created, errors = [], []
    for line_no, raw in enumerate(reader, start=2):
        # Short rows give None for the missing cells; treat them as empty.
        row = {k: (v if isinstance(v, str) else "") for k, v in raw.items() if k is not None}
        if not any(v.strip() for v in row.values()):
            continue  # blank line
        try:
            room = rooms.get(row.get("room", "").strip().lower())
            if not room:
                raise ValueError(f"unknown room '{row.get('room', '')}'")
            for col in ("course_code", "date", "start_time", "end_time"):
                if not row.get(col, "").strip():
                    raise ValueError(f"'{col}' is empty")
            starts = local_to_utc(row["date"], row["start_time"], timezone)
            ends = local_to_utc(row["date"], row["end_time"], timezone)
            exp = row.get("expected_candidates", "").strip()
            body = SessionIn(
                course_code=row["course_code"].strip(), title=row.get("title", "").strip(),
                room_id=room.id, starts_at=starts.isoformat(), ends_at=ends.isoformat(),
                expected_candidates=int(exp) if exp else None,
                invigilators=row.get("invigilators", "").replace(";", ",").strip(),
            )
            _validate_session(db, body)
            if not dry_run:
                s = ExamSession(**body.model_dump(exclude={"starts_at", "ends_at"}), starts_at=starts,
                                ends_at=ends, created_by=admin.username)
                db.add(s)
                db.flush()  # so later rows see this booking in the clash check
            created.append({"line": line_no, "course_code": body.course_code, "room": room.name})
        except HTTPException as e:
            errors.append({"line": line_no, "error": e.detail})
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            errors.append({"line": line_no, "error": str(e)})
    if not dry_run:
        audit(db, admin.username, "import_sessions", file.filename or "", f"{len(created)} created")
        db.commit()
    return {"created": len(created), "rows": created, "errors": errors, "dry_run": dry_run}


def _404(what: str):
    raise HTTPException(404, f"{what} not found")
