"""HTTP client for the ExamGuard cloud API and a durable outbox so nothing is lost while offline."""
from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import threading
import time
from pathlib import Path

import requests

log = logging.getLogger("examguard.cloud")


class CloudError(Exception):
    def __init__(self, msg: str, retry: bool) -> None:
        super().__init__(msg)
        self.retry = retry


class CloudClient:
    def __init__(self, base_url: str, api_key: str, timeout: float = 20.0) -> None:
        self.base = base_url.rstrip("/")
        self.s = requests.Session()
        self.s.headers.update({"X-API-Key": api_key, "User-Agent": "examguard-edge"})
        self.timeout = timeout

    def _call(self, method: str, path: str, **kw):
        try:
            r = self.s.request(method, self.base + path, timeout=kw.pop("timeout", self.timeout), **kw)
        except requests.RequestException as e:
            raise CloudError(f"{method} {path}: {e}", retry=True) from e
        if r.status_code >= 400:
            retry = r.status_code >= 500 or r.status_code in (401, 408, 429)
            raise CloudError(f"{method} {path}: HTTP {r.status_code} {r.text[:200]}", retry=retry)
        if not r.content:
            return {}
        try:
            data = r.json()
        except ValueError as e:
            # A proxy, captive portal or wrong CLOUD_URL answering with a web page instead of the API.
            raise CloudError(f"{method} {path}: reply is not JSON ({r.headers.get('content-type', '?')}); "
                             "check CLOUD_URL and any proxy", retry=True) from e
        if not isinstance(data, dict):
            raise CloudError(f"{method} {path}: unexpected reply", retry=True)
        return data

    def schedule(self) -> dict:
        return self._call("GET", "/api/edge/schedule")

    def heartbeat(self, payload: dict) -> dict:
        return self._call("POST", "/api/edge/heartbeat", json=payload)

    def post_event(self, payload: dict) -> dict:
        return self._call("POST", "/api/edge/events", json=payload)

    def post_media(self, event_id: str, clip: Path | None, snapshot: Path | None) -> dict:
        files = {}
        handles = []
        try:
            for name, p, mime in (("clip", clip, "video/mp4"), ("snapshot", snapshot, "image/jpeg")):
                if p and p.exists():
                    fh = p.open("rb")
                    handles.append(fh)
                    files[name] = (p.name, fh, mime)
            if not files:
                return {}
            return self._call("POST", f"/api/edge/events/{event_id}/media", files=files, timeout=300)
        finally:
            for fh in handles:
                fh.close()

    def complete(self, session_id: int, camera_id: int, payload: dict) -> dict:
        return self._call("POST", f"/api/edge/sessions/{session_id}/cameras/{camera_id}/complete", json=payload)


class Outbox:
    """SQLite-backed FIFO of uploads. Survives restarts and internet outages."""

    def __init__(self, data_dir: Path) -> None:
        self.dir = data_dir / "outbox"
        self.dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "failed").mkdir(exist_ok=True)
        self.failed_dir = data_dir / "failed"
        self.db = sqlite3.connect(str(data_dir / "outbox.db"), check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.db.execute("""CREATE TABLE IF NOT EXISTS outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, payload TEXT, files TEXT,
                attempts INTEGER DEFAULT 0, next_try REAL DEFAULT 0, created REAL)""")
            self.db.commit()

    def add(self, kind: str, payload: dict, files: dict | None = None) -> None:
        with self.lock:
            self.db.execute("INSERT INTO outbox(kind, payload, files, created) VALUES (?,?,?,?)",
                            (kind, json.dumps(payload), json.dumps(files or {}), time.time()))
            self.db.commit()

    def depth(self) -> int:
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]

    def head(self):
        with self.lock:
            return self.db.execute("SELECT id, kind, payload, files, attempts, next_try FROM outbox "
                                   "ORDER BY id LIMIT 1").fetchone()

    def done(self, row_id: int, files: dict) -> None:
        with self.lock:
            self.db.execute("DELETE FROM outbox WHERE id=?", (row_id,))
            self.db.commit()
        for p in files.values():
            Path(p).unlink(missing_ok=True)

    def retry_later(self, row_id: int, attempts: int) -> float:
        delay = min(600.0, 5.0 * (2 ** min(attempts, 7)))
        with self.lock:
            self.db.execute("UPDATE outbox SET attempts=?, next_try=? WHERE id=?",
                            (attempts + 1, time.time() + delay, row_id))
            self.db.commit()
        return delay

    def give_up(self, row_id: int, kind: str, payload: dict, files: dict, error: str) -> None:
        dest = self.failed_dir / f"{row_id}_{kind}.json"
        dest.write_text(json.dumps({"payload": payload, "files": files, "error": error}, indent=2))
        for p in files.values():
            if Path(p).exists():
                shutil.move(p, self.failed_dir / Path(p).name)
        with self.lock:
            self.db.execute("DELETE FROM outbox WHERE id=?", (row_id,))
            self.db.commit()


class Uploader(threading.Thread):
    # A row that keeps failing for reasons other than the network (unreadable file, bad data)
    # is moved to failed/ after this many attempts so it cannot block the queue forever.
    MAX_LOCAL_ERRORS = 8

    def __init__(self, client: CloudClient, outbox: Outbox) -> None:
        super().__init__(daemon=True, name="uploader")
        self.client, self.outbox = client, outbox
        self.stop_event = threading.Event()
        self.step_lock = threading.Lock()

    def run(self) -> None:
        backoff = 2.0
        while not self.stop_event.is_set():
            try:
                sent = self.step()
                backoff = 2.0
            except Exception:  # noqa: BLE001 - the uploader must never die silently
                log.exception("Uploader error; retrying in %.0fs", backoff)
                sent = False
                backoff = min(backoff * 2, 300.0)
            if not sent:
                self.stop_event.wait(backoff)

    def step(self) -> bool:
        """Upload the oldest item. Returns True if something was sent."""
        with self.step_lock:
            return self._step()

    def _step(self) -> bool:
        row = self.outbox.head()
        if not row:
            return False
        row_id, kind, payload_s, files_s, attempts, next_try = row
        if next_try > time.time():
            return False
        payload, files = payload_s, {}
        try:
            payload, files = json.loads(payload_s), json.loads(files_s)
            if kind == "event":
                self.client.post_event(payload)
                clip, snap = files.get("clip"), files.get("snapshot")
                if clip or snap:
                    self.client.post_media(payload["id"], Path(clip) if clip else None, Path(snap) if snap else None)
            elif kind == "complete":
                self.client.complete(payload["session_id"], payload["camera_id"], payload["stats"])
            self.outbox.done(row_id, files)
            return True
        except CloudError as e:
            if e.retry:
                delay = self.outbox.retry_later(row_id, attempts)
                log.warning("Upload failed (%s); retrying in %.0fs", e, delay)
            else:
                log.error("Upload rejected, kept in failed/: %s", e)
                self.outbox.give_up(row_id, kind, payload, files, str(e))
            return False
        except (OSError, ValueError, KeyError, TypeError) as e:
            if attempts + 1 >= self.MAX_LOCAL_ERRORS:
                log.error("Upload of item %s keeps failing locally, kept in failed/: %s", row_id, e)
                self.outbox.give_up(row_id, kind, payload, files, repr(e))
            else:
                delay = self.outbox.retry_later(row_id, attempts)
                log.warning("Upload of item %s failed locally (%r); retrying in %.0fs", row_id, e, delay)
            return False

    def drain(self, timeout: float) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self.outbox.depth() == 0:
                return True
            if not self.step():
                time.sleep(0.5)
        return self.outbox.depth() == 0
