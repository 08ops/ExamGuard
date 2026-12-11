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
from .models import User
from .routers import admin, auth, edge, reports
from .security import hash_password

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


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    bootstrap_admin()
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
