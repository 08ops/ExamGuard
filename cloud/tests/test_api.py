"""End-to-end API tests for the cloud service (uses a throwaway SQLite database)."""
import io
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

_tmp = tempfile.mkdtemp()
os.environ.update(DATA_DIR=_tmp, ADMIN_PASSWORD="adminpass123", JOBS_ENABLED="false", TIMEZONE="Africa/Accra",
                  REPORT_GRACE_MINUTES="0")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import jobs  # noqa: E402
from app.main import app  # noqa: E402


def z(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        r = c.post("/api/auth/login", json={"username": "admin", "password": "adminpass123"})
        assert r.status_code == 200
        yield c


@pytest.fixture(scope="module")
def setup(client):
    site = client.post("/api/sites", json={"name": "Science Block edge"}).json()
    room = client.post("/api/rooms", json={"name": "LT1", "building": "Science", "capacity": 120,
                                           "site_id": site["id"]}).json()
    cam = client.post("/api/cameras", json={"room_id": room["id"], "name": "LT1 front",
                                            "source": "rtsp://${CAM_USER}:${CAM_PASS}@10.0.0.21:554/Streaming/Channels/101",
                                            "view": "front"}).json()
    now = datetime.now(timezone.utc)
    sess = client.post("/api/sessions", json={
        "course_code": "CSC201", "title": "Data Structures", "room_id": room["id"],
        "starts_at": z(now - timedelta(minutes=10)), "ends_at": z(now + timedelta(minutes=50)),
        "expected_candidates": 80, "invigilators": "a@uni.edu"}).json()
    return {"site": site, "room": room, "cam": cam, "session": sess, "key": site["api_key"]}


def test_login_rejects_bad_password(client):
    r = TestClient(app).post("/api/auth/login", json={"username": "admin", "password": "nope"})
    assert r.status_code == 401


def test_requires_login():
    assert TestClient(app).get("/api/sessions").status_code == 401


def test_room_clash_rejected(client, setup):
    s = setup["session"]
    r = client.post("/api/sessions", json={"course_code": "MTH101", "room_id": setup["room"]["id"],
                                           "starts_at": s["starts_at"], "ends_at": s["ends_at"]})
    assert r.status_code == 409


def test_edge_schedule_and_events(client, setup):
    edge = TestClient(app)
    h = {"X-API-Key": setup["key"]}
    assert edge.get("/api/edge/schedule", headers={"X-API-Key": "eg_bad"}).status_code == 401
    sched = edge.get("/api/edge/schedule", headers=h).json()
    assert [c["id"] for c in sched["cameras"]] == [setup["cam"]["id"]]
    assert sched["sessions"][0]["course_code"] == "CSC201"
    # Camera password placeholders are passed through untouched for the edge to expand.
    assert "${CAM_PASS}" in sched["cameras"][0]["source"]

    sid, cid = setup["session"]["id"], setup["cam"]["id"]
    hb = edge.post("/api/edge/heartbeat", headers=h, json={"agent_version": "0.1.0", "cameras": [
        {"camera_id": cid, "session_id": sid, "state": "active", "frames_processed": 100,
         "seconds_analysed": 600, "seats": 42}]})
    assert hb.status_code == 200

    t0 = datetime.now(timezone.utc) - timedelta(minutes=5)
    ev_ids = []
    for kind, seat, other in (("phone_use", "S07", []), ("leaning_together", "S03", ["S04"]),
                              ("looking_at_neighbour", "S07", [])):
        eid = str(uuid.uuid4())
        ev_ids.append(eid)
        r = edge.post("/api/edge/events", headers=h, json={
            "id": eid, "session_id": sid, "camera_id": cid, "type": kind, "severity": "high",
            "score": 0.8, "seat_label": seat, "other_seats": other,
            "started_at": z(t0), "ended_at": z(t0 + timedelta(seconds=6)), "details": {"k": 1}})
        assert r.status_code == 200, r.text
    # Idempotent re-upload
    assert edge.post("/api/edge/events", headers=h, json={
        "id": ev_ids[0], "session_id": sid, "camera_id": cid, "type": "phone_use", "severity": "high",
        "score": 0.9, "seat_label": "S07", "started_at": z(t0), "ended_at": z(t0)}).status_code == 200
    # Unknown type rejected
    assert edge.post("/api/edge/events", headers=h, json={
        "id": str(uuid.uuid4()), "session_id": sid, "camera_id": cid, "type": "telepathy",
        "started_at": z(t0), "ended_at": z(t0)}).status_code == 400

    files = {"clip": ("c.mp4", io.BytesIO(b"\x00\x00\x00\x18ftypmp42fake"), "video/mp4"),
             "snapshot": ("s.jpg", io.BytesIO(b"\xff\xd8\xff\xe0fakejpeg"), "image/jpeg")}
    assert edge.post(f"/api/edge/events/{ev_ids[0]}/media", headers=h, files=files).status_code == 200
    assert edge.post(f"/api/edge/sessions/{sid}/cameras/{cid}/complete", headers=h,
                     json={"frames_processed": 200, "seconds_analysed": 3500, "seats": 42}).status_code == 200

    rep = client.get(f"/api/sessions/{sid}/report").json()
    assert rep["summary"]["events_total"] == 3
    assert rep["seats"][0]["seat_label"] == "S07"  # two flags -> top of the review list
    assert rep["coverage"][0]["state"] == "completed"
    ev = next(e for e in rep["events"] if e["id"] == ev_ids[0])
    assert ev["score"] == 0.9 and ev["clip_url"].endswith(".mp4")
    assert client.get(ev["clip_url"]).content.startswith(b"\x00\x00\x00\x18ftyp")
    assert TestClient(app).get(ev["clip_url"]).status_code == 401  # clips need a login

    r = client.patch(f"/api/events/{ev_ids[0]}", json={"review_status": "dismissed", "review_note": "calculator"})
    assert r.json()["review_status"] == "dismissed" and r.json()["reviewed_by"] == "admin"
    rep = client.get(f"/api/sessions/{sid}/report").json()
    s07 = next(s for s in rep["seats"] if s["seat_label"] == "S07")
    assert s07["pending"] == 1

    csv_text = client.get(f"/api/sessions/{sid}/report.csv").text
    assert "Phone in hand" in csv_text and "calculator" in csv_text


def test_other_site_cannot_post(client, setup):
    other = client.post("/api/sites", json={"name": "Other edge"}).json()
    r = TestClient(app).post("/api/edge/events", headers={"X-API-Key": other["api_key"]}, json={
        "id": str(uuid.uuid4()), "session_id": setup["session"]["id"], "camera_id": setup["cam"]["id"],
        "type": "phone_use", "started_at": z(datetime.now(timezone.utc)), "ends_at": None,
        "ended_at": z(datetime.now(timezone.utc))})
    assert r.status_code == 403


def test_csv_import(client, setup):
    csv_body = ("course_code,title,room,date,start_time,end_time,expected_candidates,invigilators\n"
                "PHY110,Mechanics,LT1,2027-01-11,09:00,11:00,90,x@uni.edu;y@uni.edu\n"
                "PHY111,Clash,LT1,2027-01-11,10:00,12:00,,\n"
                "CHM101,Unknown room,Nowhere,2027-01-11,09:00,11:00,,\n")
    r = client.post("/api/sessions/import", files={"file": ("t.csv", csv_body, "text/csv")}).json()
    assert r["created"] == 1 and len(r["errors"]) == 2
    s = next(x for x in client.get("/api/sessions").json() if x["course_code"] == "PHY110")
    assert s["starts_at"] == "2027-01-11T09:00:00Z"  # Accra is UTC+0
    assert s["invigilators"] == "x@uni.edu,y@uni.edu"


def test_report_ready_job(client):
    room = client.post("/api/rooms", json={"name": "LT9"}).json()
    now = datetime.now(timezone.utc)
    s = client.post("/api/sessions", json={"course_code": "OLD1", "room_id": room["id"],
                                           "starts_at": z(now - timedelta(hours=3)),
                                           "ends_at": z(now - timedelta(hours=2)),
                                           "post_buffer_min": 0}).json()
    assert s["status"] == "processing"
    jobs.run_once()
    s2 = next(x for x in client.get("/api/sessions").json() if x["id"] == s["id"])
    assert s2["status"] == "ready"


def test_reviewer_cannot_admin(client):
    client.post("/api/users", json={"username": "rev1", "password": "reviewerpass1", "role": "reviewer"})
    c2 = TestClient(app)
    c2.post("/api/auth/login", json={"username": "rev1", "password": "reviewerpass1"})
    assert c2.get("/api/sessions").status_code == 200
    assert c2.post("/api/rooms", json={"name": "X"}).status_code == 403
