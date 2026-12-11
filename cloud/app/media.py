"""Deleting clip and snapshot files when the records that point to them are deleted.

Clips are kept in MEDIA_DIR/<session id>/<event id>.mp4|.jpg. Deleting an exam, a room or a camera
removes their event rows (database cascade); these helpers remove the matching files, so student
video never outlives its records.
"""
from __future__ import annotations

import logging
import shutil
from collections.abc import Iterable
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .models import Event, ExamSession

log = logging.getLogger("examguard.media")


def _inside_media(p: Path) -> bool:
    root = settings.media_dir.resolve()
    return root in p.resolve().parents


def event_files(db: Session, *conditions) -> list[Path]:
    """Files of the events matching the conditions (collect them before deleting the rows)."""
    out = []
    for clip, snap in db.execute(select(Event.clip_path, Event.snapshot_path).where(*conditions)):
        out += [settings.media_dir / rel for rel in (clip, snap) if rel]
    return out


def remove_files(paths: Iterable[Path]) -> None:
    for p in paths:
        if _inside_media(p):
            try:
                p.unlink(missing_ok=True)
            except OSError as e:
                log.warning("Could not delete %s: %s", p, e)


def remove_session_media(session_ids: Iterable[int]) -> None:
    for sid in session_ids:
        folder = settings.media_dir / str(int(sid))
        if folder.is_dir() and _inside_media(folder):
            shutil.rmtree(folder, ignore_errors=True)


def sweep_orphans(db: Session) -> int:
    """Remove media folders whose exam no longer exists (e.g. after a crash between delete and cleanup)."""
    if not settings.media_dir.is_dir():
        return 0
    existing = set(db.scalars(select(ExamSession.id)))
    stale = [p for p in settings.media_dir.iterdir() if p.is_dir() and p.name.isdigit() and int(p.name) not in existing]
    remove_session_media(int(p.name) for p in stale)
    return len(stale)
