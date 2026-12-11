"""Uploads survive outages: the outbox keeps order, retries network errors and parks rejected items."""
import os

from agent.cloud import CloudError, Outbox, Uploader
from agent.config import expand_env


class FakeClient:
    def __init__(self):
        self.down = False
        self.reject = set()
        self.events, self.media, self.completed = [], [], []

    def _check(self, eid=None):
        if self.down:
            raise CloudError("offline", retry=True)
        if eid in self.reject:
            raise CloudError("HTTP 400", retry=False)

    def post_event(self, payload):
        self._check(payload["id"])
        self.events.append(payload["id"])

    def post_media(self, event_id, clip, snapshot):
        self._check()
        self.media.append((event_id, clip.name if clip else None))

    def complete(self, session_id, camera_id, stats):
        self._check()
        self.completed.append((session_id, camera_id))


def test_outbox_retries_and_keeps_order(tmp_path):
    ob = Outbox(tmp_path)
    clip = ob.dir / "e1.mp4"
    clip.write_bytes(b"video")
    ob.add("event", {"id": "e1"}, {"clip": str(clip)})
    ob.add("event", {"id": "e2"})
    ob.add("complete", {"session_id": 1, "camera_id": 2, "stats": {}})
    client = FakeClient()
    up = Uploader(client, ob)

    client.down = True
    assert up.step() is False and ob.depth() == 3       # nothing lost while offline
    ob.db.execute("UPDATE outbox SET next_try=0")       # skip the back-off wait in the test
    client.down = False
    assert up.drain(timeout=5)
    assert client.events == ["e1", "e2"] and client.completed == [(1, 2)]
    assert client.media == [("e1", "e1.mp4")]
    assert not clip.exists()                            # local copy removed after upload


def test_rejected_upload_is_parked_not_blocking(tmp_path):
    ob = Outbox(tmp_path)
    ob.add("event", {"id": "bad"})
    ob.add("event", {"id": "good"})
    client = FakeClient()
    client.reject.add("bad")
    assert Uploader(client, ob).drain(timeout=5)
    assert client.events == ["good"]
    assert any(p.name.endswith("_event.json") for p in (tmp_path / "failed").iterdir())


def test_outbox_survives_restart(tmp_path):
    Outbox(tmp_path).add("event", {"id": "x"})
    assert Outbox(tmp_path).depth() == 1


def test_env_expansion_reports_missing():
    os.environ["EG_TEST_USER"] = "viewer"
    missing = []
    out = expand_env("rtsp://${EG_TEST_USER}:${EG_TEST_NOPE}@10.0.0.2/x", missing)
    assert out == "rtsp://viewer:${EG_TEST_NOPE}@10.0.0.2/x" and missing == ["EG_TEST_NOPE"]
