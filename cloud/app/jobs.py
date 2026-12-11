"""Periodic housekeeping: mark reports ready, e-mail invigilators, enforce clip retention."""
from __future__ import annotations

import asyncio
import logging
import smtplib
from datetime import timedelta
from email.message import EmailMessage

from sqlalchemy import select

from .config import settings
from .db import SessionLocal
from .media import sweep_orphans
from .models import Event, ExamSession
from .timeutil import utcnow

log = logging.getLogger("examguard.jobs")

# A camera that is still uploading may delay a report by at most this long after the grace period.
UPLOAD_WAIT = timedelta(hours=2)
MAIL_RETRY_FOR = timedelta(hours=24)
_mail_next_try: dict[int, tuple[int, object]] = {}  # session id -> (attempts, next attempt time)


def _uploads_pending(s: ExamSession) -> bool:
    """A camera that took part but has not reported 'completed' may still be uploading flags."""
    return any(c.state in ("active", "waiting") for c in s.coverage)


def finalize_reports(db) -> int:
    now = utcnow()
    grace = timedelta(minutes=settings.report_grace_minutes)
    n = 0
    for s in db.scalars(select(ExamSession).where(ExamSession.report_ready_at.is_(None), ExamSession.ends_at < now)):
        ready_from = s.active_until + grace
        if now < ready_from or (_uploads_pending(s) and now < ready_from + UPLOAD_WAIT):
            continue
        s.report_ready_at = now
        n += 1
    db.commit()
    _send_pending_mail(db, now)
    return n


def _send_pending_mail(db, now) -> None:
    """E-mail invigilators about ready reports; failed sends are retried with backoff for a day."""
    if not settings.smtp_host:
        return
    q = select(ExamSession).where(ExamSession.report_ready_at.is_not(None), ExamSession.notified_at.is_(None),
                                  ExamSession.invigilators != "", ExamSession.report_ready_at > now - MAIL_RETRY_FOR)
    for s in db.scalars(q):
        attempts, next_try = _mail_next_try.get(s.id, (0, None))
        if next_try is not None and now < next_try:
            continue
        try:
            _send_ready_mail(s)
            s.notified_at = now
            _mail_next_try.pop(s.id, None)
        except Exception as exc:  # noqa: BLE001 - mail problems must not stop the job loop
            attempts += 1
            delay = timedelta(minutes=min(240, 2 ** attempts))
            _mail_next_try[s.id] = (attempts, now + delay)
            log.warning("Could not e-mail report for session %s (attempt %d, retrying in %s): %s",
                        s.id, attempts, delay, exc)
        db.commit()


def _send_ready_mail(s: ExamSession) -> None:
    flagged = len(s.events)
    msg = EmailMessage()
    msg["Subject"] = f"Exam review ready: {s.course_code} ({s.starts_at:%d %b %Y})"
    msg["From"] = settings.smtp_from
    msg["To"] = ", ".join(x.strip() for x in s.invigilators.split(",") if x.strip())
    msg.set_content(
        f"The camera review report for {s.course_code} {s.title} in {s.room.name} is ready.\n\n"
        f"Flags to review: {flagged}\n"
        f"Open: {settings.public_url}/#/report/{s.id}\n\n"
        "Flags are prompts for human review, not findings of misconduct.\n")
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
        if settings.smtp_starttls:
            smtp.starttls()
        if settings.smtp_user:
            smtp.login(settings.smtp_user, settings.smtp_password or "")
        smtp.send_message(msg)


def enforce_retention(db) -> int:
    now = utcnow()
    n = 0
    rules = (
        (Event.review_status != "confirmed", settings.retention_days_unconfirmed),
        (Event.review_status == "confirmed", settings.retention_days_confirmed),
    )
    for condition, days in rules:
        cutoff = now - timedelta(days=days)
        q = select(Event).where(condition, Event.media_deleted_at.is_(None), Event.created_at < cutoff)
        for e in db.scalars(q):
            for rel in (e.clip_path, e.snapshot_path):
                if rel:
                    p = settings.media_dir / rel
                    p.unlink(missing_ok=True)
            e.clip_path = e.snapshot_path = ""
            e.media_deleted_at = now
            n += 1
    db.commit()
    return n


def run_once() -> None:
    with SessionLocal() as db:
        ready = finalize_reports(db)
        purged = enforce_retention(db)
        orphans = sweep_orphans(db)
        if ready or purged or orphans:
            log.info("jobs: %d reports ready, %d clips past retention removed, %d orphaned media folders removed",
                     ready, purged, orphans)


async def job_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(run_once)
        except Exception:  # noqa: BLE001
            log.exception("job loop failed")
        await asyncio.sleep(settings.jobs_interval_s)
