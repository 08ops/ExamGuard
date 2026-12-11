from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .timeutil import utcnow


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(160), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(300))
    # admin: manage everything. reviewer: view and review reports only.
    role: Mapped[str] = mapped_column(String(20), default="reviewer")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Site(Base):
    """An on-campus edge box that analyses the cameras of one or more rooms."""
    __tablename__ = "sites"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    api_key_hash: Mapped[str] = mapped_column(String(128), index=True)
    api_key_prefix: Mapped[str] = mapped_column(String(16))
    notes: Mapped[str] = mapped_column(Text, default="")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    agent_version: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    rooms: Mapped[list[Room]] = relationship(back_populates="site")


class Room(Base):
    __tablename__ = "rooms"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    building: Mapped[str] = mapped_column(String(120), default="")
    capacity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id", ondelete="SET NULL"), nullable=True)

    site: Mapped[Site | None] = relationship(back_populates="rooms")
    cameras: Mapped[list[Camera]] = relationship(back_populates="room", cascade="all, delete-orphan")


class Camera(Base):
    __tablename__ = "cameras"
    id: Mapped[int] = mapped_column(primary_key=True)
    room_id: Mapped[int] = mapped_column(ForeignKey("rooms.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120))
    # RTSP URL, "usb:0" or "file:/path.mp4". May contain ${VARS} that only the edge box
    # expands from its own .env, so camera passwords never need to be stored in the cloud.
    source: Mapped[str] = mapped_column(Text)
    # Where the camera looks at students from: front views allow head-turn detection.
    view: Mapped[str] = mapped_column(String(10), default="front")  # front | back | side
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Per-camera overrides of detection thresholds and ignore zones (see edge config).
    settings: Mapped[dict] = mapped_column(JSON, default=dict)

    room: Mapped[Room] = relationship(back_populates="cameras")


class ExamSession(Base):
    __tablename__ = "exam_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    course_code: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    room_id: Mapped[int] = mapped_column(ForeignKey("rooms.id", ondelete="CASCADE"))
    starts_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    ends_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    pre_buffer_min: Mapped[int] = mapped_column(Integer, default=5)
    post_buffer_min: Mapped[int] = mapped_column(Integer, default=5)
    expected_candidates: Mapped[int | None] = mapped_column(Integer, nullable=True)
    invigilators: Mapped[str] = mapped_column(Text, default="")  # comma-separated e-mails
    notes: Mapped[str] = mapped_column(Text, default="")
    report_ready_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    room: Mapped[Room] = relationship()
    events: Mapped[list[Event]] = relationship(back_populates="session", cascade="all, delete-orphan")
    coverage: Mapped[list[SessionCamera]] = relationship(back_populates="session", cascade="all, delete-orphan")

    @property
    def active_from(self) -> datetime:
        return self.starts_at - timedelta(minutes=self.pre_buffer_min or 0)

    @property
    def active_until(self) -> datetime:
        return self.ends_at + timedelta(minutes=self.post_buffer_min or 0)

    def status(self, now: datetime | None = None) -> str:
        now = now or utcnow()
        if now < self.active_from:
            return "scheduled"
        if now <= self.active_until:
            return "in_progress"
        if self.report_ready_at is None:
            return "processing"
        return "ready"


class SessionCamera(Base):
    """How much of an exam each camera actually covered (shown in the report)."""
    __tablename__ = "session_cameras"
    __table_args__ = (UniqueConstraint("session_id", "camera_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("exam_sessions.id", ondelete="CASCADE"))
    camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id", ondelete="CASCADE"))
    state: Mapped[str] = mapped_column(String(20), default="waiting")  # waiting|active|completed|error
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    frames_processed: Mapped[int] = mapped_column(Integer, default=0)
    seconds_analysed: Mapped[float] = mapped_column(Float, default=0.0)
    seconds_offline: Mapped[float] = mapped_column(Float, default=0.0)
    seats_detected: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    session: Mapped[ExamSession] = relationship(back_populates="coverage")
    camera: Mapped[Camera] = relationship()


class Event(Base):
    """One flagged moment. It is a prompt for human review, never a finding of misconduct."""
    __tablename__ = "events"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # UUID generated on the edge (idempotent upload)
    session_id: Mapped[int] = mapped_column(ForeignKey("exam_sessions.id", ondelete="CASCADE"), index=True)
    camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(40), index=True)
    severity: Mapped[str] = mapped_column(String(10), default="medium")  # low|medium|high
    score: Mapped[float] = mapped_column(Float, default=0.5)
    seat_label: Mapped[str] = mapped_column(String(40), default="")
    other_seats: Mapped[list] = mapped_column(JSON, default=list)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    ended_at: Mapped[datetime] = mapped_column(DateTime)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    clip_path: Mapped[str] = mapped_column(String(300), default="")
    snapshot_path: Mapped[str] = mapped_column(String(300), default="")
    media_deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_status: Mapped[str] = mapped_column(String(12), default="pending")  # pending|confirmed|dismissed
    review_note: Mapped[str] = mapped_column(Text, default="")
    reviewed_by: Mapped[str] = mapped_column(String(80), default="")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    session: Mapped[ExamSession] = relationship(back_populates="events")
    camera: Mapped[Camera] = relationship()


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(60))
    target: Mapped[str] = mapped_column(String(120), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
