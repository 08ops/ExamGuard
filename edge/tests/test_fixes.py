"""Regression tests for bugs found in review (no camera, model or ffmpeg needed)."""
import numpy as np
import pytest

from agent.cloud import CloudClient, CloudError, Outbox, Uploader
from agent.config import DEFAULTS
from agent.flags import FlagBook
from agent.integrity import IntegrityMonitor
from agent.rules import BehaviourEngine
from agent.types import FrameResult
from agent.worker import ring_seconds

from tests.test_rules import EXAM_END, EXAM_START, FPS, H, W, by_type, cfg, person, students


# ---------------------------------------------------------------- cloud client
class _Reply:
    status_code = 200
    content = b"<html>Sign in to the campus Wi-Fi</html>"
    headers = {"content-type": "text/html"}
    text = content.decode()

    def json(self):
        raise ValueError("not json")


def test_non_json_reply_is_a_retryable_cloud_error(monkeypatch):
    client = CloudClient("http://cloud.invalid", "eg_key")
    monkeypatch.setattr(client.s, "request", lambda *a, **k: _Reply())
    with pytest.raises(CloudError) as e:
        client.schedule()
    assert e.value.retry


def test_local_upload_error_does_not_block_the_queue(tmp_path):
    class Client:
        def __init__(self):
            self.events = []

        def post_event(self, payload):
            if payload["id"] == "broken":
                raise OSError("file vanished")
            self.events.append(payload["id"])

    ob = Outbox(tmp_path)
    ob.add("event", {"id": "broken"})
    ob.add("event", {"id": "ok"})
    client = Client()
    up = Uploader(client, ob)
    for _ in range(Uploader.MAX_LOCAL_ERRORS + 2):
        ob.db.execute("UPDATE outbox SET next_try=0")
        up.step()
    assert client.events == ["ok"]
    assert ob.depth() == 0


# ---------------------------------------------------------------- clip buffer
def test_ring_reaches_back_past_the_empty_seat_threshold():
    det = dict(DEFAULTS["detection"])
    secs = ring_seconds(DEFAULTS["clips"], det)
    assert secs >= det["vacant_min_s"] + DEFAULTS["clips"]["pre_s"]
    assert ring_seconds(DEFAULTS["clips"], dict(det, vacant_min_s=10_000)) <= 200  # capped


# ---------------------------------------------------------------- clip captions
def test_clip_captions_use_the_final_seat_names(tmp_path):
    """A flag can start before the seats are named. Its clip must show the same seat names as the report
    (R1-S03), not the temporary ones (seat#1) that were current when the frames were captured."""
    import cv2
    from agent.clips import ClipCapture, write_snapshot
    from agent.worker import SeatTag, resolve_seat_tags

    names = {1: "seat#1", 2: "seat#2"}       # before calibration
    cap = ClipCapture("f1", "looking_at_neighbour", 10.0, 2.0, 30.0)
    ok, jpeg = cv2.imencode(".jpg", np.zeros((360, 640, 3), dtype=np.uint8))
    cap.add(10.0, jpeg.tobytes())
    box = np.array([100, 100, 200, 300])
    cap.annotate(10.0, [(box, SeatTag(1), (0, 0, 255)), (box, SeatTag(2, " (empty)"), (0, 140, 255)),
                        (box, "cell phone", (0, 215, 255))])
    names.update({1: "R1-S03", 2: "R1-S04"})  # calibration finished afterwards
    resolve_seat_tags(cap, names.get)
    assert [text for _, items in cap.ann for _, text, _ in items] == ["R1-S03", "R1-S04 (empty)", "cell phone"]
    assert write_snapshot(cap, 10.0, tmp_path / "f1.jpg", 640, "Looking at neighbour | R1-S03 | CSC201")


# ---------------------------------------------------------------- camera integrity
def _scene(level: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 255, (270, 480), dtype=np.uint8)
    img = np.clip(img.astype(int) // 2 + level, 0, 255).astype(np.uint8)
    return np.dstack([img] * 3)


def test_lasting_scene_change_is_accepted_after_a_while():
    mon = IntegrityMonitor(rebaseline_s=60)
    day = _scene(20, seed=1)
    t = 0.0
    while t < 30:
        assert mon.check(day, t)[0] is False
        t += 1
    night = _scene(100, seed=2)  # a different, normal-looking picture (e.g. IR mode switched on)
    assert mon.check(night, t)[0] is True
    while t < 30 + 60 + 30:
        bad, _ = mon.check(night, t)
        t += 1
    assert bad is False  # re-baselined: the camera is no longer treated as blocked


def test_dark_image_is_never_accepted_as_normal():
    mon = IntegrityMonitor(rebaseline_s=10)
    dark = np.zeros((270, 480, 3), dtype=np.uint8)
    assert all(mon.check(dark, float(t))[0] for t in range(60))


# ---------------------------------------------------------------- agent restarts and error reporting
class FakeWorker:
    instances: list = []

    def __init__(self, cfg, cam, sess, sink):
        import threading
        self.cam, self.session = cam, dict(sess)
        self.name = f"cam{cam['id']}-s{sess['id']}"
        self.stop_event = threading.Event()
        self.alive, self.finished_ok = True, False
        self.status = {"camera_id": cam["id"], "session_id": sess["id"], "state": "active", "error": ""}
        FakeWorker.instances.append(self)

    def start(self):
        pass

    def is_alive(self):
        return self.alive

    def stop(self):
        self.stop_event.set()
        self.alive, self.finished_ok = False, True

    def update_session(self, s):
        self.session.update(s)

    def status_dict(self):
        return dict(self.status)


def _agent(tmp_path, monkeypatch, now):
    from agent import runner
    from agent.runner import Agent
    monkeypatch.setattr(runner, "CameraWorker", FakeWorker)
    FakeWorker.instances = []
    iso = lambda t: __import__("datetime").datetime.fromtimestamp(t, __import__("datetime").timezone.utc).isoformat()  # noqa: E731
    a = Agent({"api_key": "eg_test", "cloud_url": "http://cloud.invalid", "data_dir": str(tmp_path)})
    a.schedule = {"cameras": [{"id": 7, "room_id": 1, "enabled": True}],
                  "sessions": [{"id": 3, "room_id": 1, "starts_at": iso(now - 60), "ends_at": iso(now + 3600),
                                "active_from": iso(now - 120), "active_until": iso(now + 3700)}]}
    sent = []
    monkeypatch.setattr(a.client, "heartbeat", lambda payload: sent.append(payload))
    return a, sent


def test_camera_disabled_then_enabled_restarts(tmp_path, monkeypatch):
    import time
    now = time.time()
    a, _ = _agent(tmp_path, monkeypatch, now)
    a.reconcile(now)
    assert len(FakeWorker.instances) == 1
    a.schedule["cameras"][0]["enabled"] = False
    a.reconcile(now + 1)   # stops the worker
    a.reconcile(now + 2)   # notices it ended
    a.schedule["cameras"][0]["enabled"] = True
    a.reconcile(now + 3)
    assert len(FakeWorker.instances) == 2  # restarted, not remembered as "done"


def test_crashed_worker_error_reaches_heartbeat(tmp_path, monkeypatch):
    import time
    now = time.time()
    a, sent = _agent(tmp_path, monkeypatch, now)
    a.reconcile(now)
    w = FakeWorker.instances[0]
    w.status.update(state="error", error="edge .env is missing NVR2_PASS")
    w.alive, w.finished_ok = False, False
    a.reconcile(now + 1)
    a.heartbeat()
    cams = sent[-1]["cameras"]
    assert cams and cams[0]["state"] == "error" and "NVR2_PASS" in cams[0]["error"]
    a.reconcile(now + 40)   # retried after 30 s: the error is cleared once a new worker runs
    a.heartbeat()
    assert sent[-1]["cameras"][0]["state"] == "active"


# ---------------------------------------------------------------- stale behaviour timers
def test_head_turn_timer_does_not_survive_an_unobserved_gap():
    """One turned frame, then minutes with the face not measurable, then one more turned frame
    must not become a 'sustained' head turn lasting minutes."""
    turn_at, hidden_until = 300.0, 600.0

    def a(t, i, x, y):
        if abs(t - turn_at) < 0.2 or abs(t - hidden_until) < 0.2:
            return person(i, x, y, head_dx=0.6)
        if turn_at < t < hidden_until:
            p = person(i, x, y)
            p.kpts[0:5, 2] = 0.0   # face keypoints not visible (looking down at the paper)
            return p
        return person(i, x, y)

    eng = BehaviourEngine(cfg(), "front", EXAM_START, EXAM_END, start_t=0.0, frame_size=(W, H),
                          book=FlagBook(3.0, 8.0))
    t = 0.0
    while t <= hidden_until + 2:
        eng.update(FrameResult(t, W, H, students(t, a=a), []))
        t = round(t + 1 / FPS, 4)
    eng.book.close_all()
    flags = [eng.finalize(f) for f in eng.book.pop_finished()]
    assert by_type(flags, "looking_at_neighbour") == []
