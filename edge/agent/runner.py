"""The edge agent: follows the exam timetable and switches cameras in and out of exam mode."""
from __future__ import annotations

import json
import logging
import signal
import socket
import threading
import time
from datetime import datetime
from pathlib import Path

from . import __version__
from .cloud import CloudClient, CloudError, Outbox, Uploader
from .worker import CameraWorker, OutboxSink

log = logging.getLogger("examguard.agent")


def epoch(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def session_times(s: dict) -> dict:
    return {**s, "starts_at": epoch(s["starts_at"]), "ends_at": epoch(s["ends_at"]),
            "active_from": epoch(s["active_from"]), "active_until": epoch(s["active_until"])}


class Agent:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.data = Path(cfg["data_dir"])
        if not cfg.get("api_key") or cfg["api_key"].startswith("${"):
            raise SystemExit("EDGE_API_KEY is not set. Create a site in the dashboard and put its key in .env")
        self.client = CloudClient(cfg["cloud_url"], cfg["api_key"])
        self.outbox = Outbox(self.data)
        self.uploader = Uploader(self.client, self.outbox)
        self.sink = OutboxSink(self.outbox)
        self.workers: dict[tuple[int, int], CameraWorker] = {}
        self.retry_after: dict[tuple[int, int], float] = {}
        # Last status of workers that crashed, so the dashboard shows the error until a retry starts.
        self.failed: dict[tuple[int, int], dict] = {}
        self.done: set[tuple[int, int, float]] = set()
        self.cache = self.data / "schedule.json"
        self.schedule: dict = json.loads(self.cache.read_text()) if self.cache.exists() else {"cameras": [], "sessions": []}
        self.stopping = threading.Event()

    # ------------------------------------------------------------------ loop
    def run_forever(self) -> None:
        signal.signal(signal.SIGTERM, lambda *_: self.stopping.set())
        signal.signal(signal.SIGINT, lambda *_: self.stopping.set())
        self.uploader.start()
        log.info("ExamGuard edge %s started; cloud=%s", __version__, self.cfg["cloud_url"])
        last_poll = last_hb = 0.0
        try:
            while not self.stopping.is_set():
                now = time.time()
                try:
                    if now - last_poll >= self.cfg["poll_interval_s"]:
                        last_poll = now
                        self.refresh_schedule()
                    self.reconcile(now)
                    if now - last_hb >= self.cfg["heartbeat_interval_s"]:
                        last_hb = now
                        self.heartbeat()
                except Exception:  # noqa: BLE001 - one bad step must not end running exams
                    log.exception("Agent loop error; continuing")
                    self.stopping.wait(5.0)
                self.stopping.wait(1.0)
        finally:
            self.shutdown()

    def refresh_schedule(self) -> None:
        try:
            sched = self.client.schedule()
        except CloudError as e:
            log.warning("Cloud unreachable, using cached timetable (%s)", e)
            return
        try:
            sessions = [session_times(s) for s in sched["sessions"]]
            if not isinstance(sched["cameras"], list) or not all("id" in c and "room_id" in c for c in sched["cameras"]):
                raise ValueError("cameras list is malformed")
            if not all("id" in s and "room_id" in s for s in sessions):
                raise ValueError("sessions list is malformed")
            epoch(sched["server_time"])
        except (KeyError, TypeError, ValueError) as e:
            log.warning("Cloud sent a timetable this agent cannot read (%r); keeping the cached one", e)
            return
        self.schedule = sched
        tmp = self.cache.with_suffix(".tmp")
        tmp.write_text(json.dumps(sched))
        tmp.replace(self.cache)
        skew = time.time() - epoch(sched["server_time"])
        if abs(skew) > 30:
            log.warning("This box's clock is %.0fs off the server. Enable NTP: exam windows depend on it.", skew)

    def wanted(self, now: float) -> dict[tuple[int, int], tuple[dict, dict]]:
        cams = [c for c in self.schedule.get("cameras", []) if c.get("enabled", True)]
        out = {}
        for s in self.schedule.get("sessions", []):
            st = session_times(s)
            if st["active_from"] <= now < st["active_until"]:
                for c in cams:
                    if c["room_id"] == s["room_id"]:
                        out[(s["id"], c["id"])] = (c, st)
        return out

    def reconcile(self, now: float) -> None:
        wanted = self.wanted(now)
        for key, w in list(self.workers.items()):
            if not w.is_alive():
                del self.workers[key]
                if not w.finished_ok:
                    log.warning("Worker %s stopped with an error; restarting in 30s", w.name)
                    self.retry_after[key] = now + 30
                    self.failed[key] = w.status_dict()
                elif not w.stop_event.is_set():
                    # Finished because the exam window ended. A worker stopped by the agent (camera
                    # disabled, exam removed) is not "done": it restarts if it is wanted again.
                    self.done.add((*key, w.session["active_until"]))
            elif key not in wanted:
                log.info("Exam %s / camera %s is no longer wanted (timetable changed or camera disabled); stopping",
                         key[0], key[1])
                w.stop()
            else:
                w.update_session(wanted[key][1])
        for key in list(self.failed):
            if key not in wanted:
                del self.failed[key]
        for key, (cam, sess) in wanted.items():
            if key in self.workers or self.retry_after.get(key, 0) > now:
                continue
            if (*key, sess["active_until"]) in self.done:
                continue
            self.failed.pop(key, None)
            w = CameraWorker(self.cfg, cam, sess, self.sink)
            self.workers[key] = w
            w.start()

    def heartbeat(self) -> None:
        payload = {"agent_version": __version__, "hostname": socket.gethostname(),
                   "queue_depth": self.outbox.depth(),
                   "cameras": [w.status_dict() for w in self.workers.values()] + list(self.failed.values())}
        try:
            self.client.heartbeat(payload)
        except CloudError as e:
            log.debug("heartbeat failed: %s", e)

    def shutdown(self) -> None:
        log.info("Shutting down: closing open flags and flushing uploads")
        for w in self.workers.values():
            w.stop()
        for w in self.workers.values():
            w.join(timeout=60)
        self.uploader.stop_event.set()
        self.uploader.drain(timeout=30)
