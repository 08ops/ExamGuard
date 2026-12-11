"""ExamGuard cloud service: timetable, edge coordination, post-exam review reports."""
from __future__ import annotations

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from .config import settings
from .db import Base, SessionLocal, engine
from .jobs import job_loop
from .models import Site, User
from .routers import admin, auth, edge, reports
from .security import hash_api_key, hash_password

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("examguard")
STATIC = Path(__file__).parent / "static"
VERSION = "0.1.0"


def bootstrap_admin() -> None:
    with SessionLocal() as db:
        if db.scalar(select(User).limit(1)):
            return
        password = settings.admin_password or secrets.token_urlsafe(12)
        db.add(User(username=settings.admin_username, full_name="Administrator", role="admin",
                    password_hash=hash_password(password)))
        db.commit()
        if settings.admin_password:
            log.info("Created admin user '%s' from ADMIN_PASSWORD", settings.admin_username)
        else:
            log.warning("Created admin user '%s' with generated password: %s  (change it after signing in)",
                        settings.admin_username, password)


def bootstrap_internal_edge() -> None:
    """Create (or re-key) the edge site used by an analyser running next to this service."""
    key = settings.internal_edge_key
    if not key:
        return
    if len(key) < 32:
        raise SystemExit("INTERNAL_EDGE_KEY must be at least 32 characters (generate it with deploy/all-in-cloud/setup.sh)")
    parts = key.split("_")
    prefix = parts[1][:16] if len(parts) >= 3 and parts[0] == "eg" else key[:8]
    with SessionLocal() as db:
        # Found by key first, so renaming the site in the dashboard does not create a second one.
        site = (db.scalar(select(Site).where(Site.api_key_hash == hash_api_key(key)))
                or db.scalar(select(Site).where(Site.name == settings.internal_edge_name)))
        if site is None:
            db.add(Site(name=settings.internal_edge_name, api_key_hash=hash_api_key(key), api_key_prefix=prefix,
                        notes="Runs in the cloud next to the dashboard (all-in-cloud deployment).", status={}))
            log.info("Created edge site '%s' for the cloud analyser", settings.internal_edge_name)
        elif site.api_key_hash != hash_api_key(key):
            site.api_key_hash, site.api_key_prefix = hash_api_key(key), prefix
            log.info("Updated the key of edge site '%s' from INTERNAL_EDGE_KEY", settings.internal_edge_name)
        db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    bootstrap_admin()
    bootstrap_internal_edge()
    task = asyncio.create_task(job_loop()) if settings.jobs_enabled else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="ExamGuard", version=VERSION, lifespan=lifespan)
app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(edge.router)
app.include_router(reports.router)


@app.get("/api/health")
def health():
    return {"ok": True, "version": VERSION}


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")
