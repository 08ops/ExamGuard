"""Runtime configuration, read from environment variables (see .env.example)."""
from __future__ import annotations

import os
import secrets
from pathlib import Path


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


class Settings:
    def __init__(self) -> None:
        self.data_dir = Path(_env("DATA_DIR", "./data")).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.database_url = _env("DATABASE_URL", f"sqlite:///{self.data_dir / 'examguard.db'}")
        self.media_dir = Path(_env("MEDIA_DIR", str(self.data_dir / "media"))).resolve()
        self.media_dir.mkdir(parents=True, exist_ok=True)

        # Timetable times typed into the dashboard or CSV are in this zone (e.g. Africa/Accra).
        self.timezone = _env("TIMEZONE", "UTC")
        self.public_url = _env("PUBLIC_URL", "http://localhost:8000").rstrip("/")

        self.admin_username = _env("ADMIN_USERNAME", "admin")
        self.admin_password = _env("ADMIN_PASSWORD")

        self.session_hours = int(_env("SESSION_HOURS", "12"))
        self.cookie_secure = (_env("COOKIE_SECURE", "false") or "false").lower() == "true"

        # A report becomes "ready" this long after the exam window (incl. post-buffer) closes.
        self.report_grace_minutes = int(_env("REPORT_GRACE_MINUTES", "15"))
        # Video clips are deleted after these periods; event records are kept.
        self.retention_days_unconfirmed = int(_env("RETENTION_DAYS_UNCONFIRMED", "30"))
        self.retention_days_confirmed = int(_env("RETENTION_DAYS_CONFIRMED", "365"))
        self.max_upload_mb = int(_env("MAX_UPLOAD_MB", "200"))
        self.jobs_enabled = (_env("JOBS_ENABLED", "true") or "true").lower() == "true"
        self.jobs_interval_s = int(_env("JOBS_INTERVAL_S", "60"))

        # Optional e-mail when a report is ready.
        self.smtp_host = _env("SMTP_HOST")
        self.smtp_port = int(_env("SMTP_PORT", "587"))
        self.smtp_user = _env("SMTP_USER")
        self.smtp_password = _env("SMTP_PASSWORD")
        self.smtp_from = _env("SMTP_FROM", "examguard@localhost")
        self.smtp_starttls = (_env("SMTP_STARTTLS", "true") or "true").lower() == "true"

        self.secret_key = _env("SECRET_KEY") or self._load_or_create_secret()

        # All-in-cloud deployments run the video analyser next to this service. Its API key is set
        # here and in the analyser's environment, so no manual "Add edge box" step is needed.
        self.internal_edge_key = _env("INTERNAL_EDGE_KEY")
        self.internal_edge_name = _env("INTERNAL_EDGE_NAME", "Cloud analyser")

    def _load_or_create_secret(self) -> str:
        path = self.data_dir / ".secret_key"
        if path.exists():
            return path.read_text().strip()
        key = secrets.token_urlsafe(48)
        path.write_text(key)
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return key


settings = Settings()
