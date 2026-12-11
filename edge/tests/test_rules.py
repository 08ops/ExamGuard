"""Behaviour-rule tests on synthetic pose data (no camera or model needed)."""
import numpy as np
import pytest

from agent.config import DEFAULTS
from agent.flags import FlagBook
from agent.rules import BehaviourEngine
from agent.types import Detection, FrameResult, Person

FPS = 3
W, H = 1920, 1080
# Two rows of three students; the camera faces them, so the lower row (larger y) is the front row.
SEATS = {"a": (500, 400), "b": (650, 400), "c": (800, 400),
         "d": (500, 650), "e": (650, 650), "f": (800, 650)}
EXAM_START, EXAM_END = 60.0, 3600.0


def person(tid, cx, cy, h=200.0, w=120.0, head_dx=0.0, wrists=None, nose_shift=0.0):
    box = np.array([cx - w / 2, cy - 0.35 * h, cx + w / 2, cy + 0.65 * h])
    k = np.zeros((17, 3))
    sw = 0.8 * w
    k[5] = [cx + 0.4 * w, cy, 0.9]   # left shoulder (appears on image right for a front-facing person)
    k[6] = [cx - 0.4 * w, cy, 0.9]
    nx = cx + head_dx * sw + nose_shift
    k[0] = [nx, cy - 0.2 * h, 0.9]
    k[1] = [nx + 10, cy - 0.22 * h, 0.9]
    k[2] = [nx - 10, cy - 0.22 * h, 0.9]
    k[3] = [nx + 25, cy - 0.2 * h, 0.8]
    k[4] = [nx - 25, cy - 0.2 * h, 0.8]
    wl, wr = wrists or ((cx + 0.3 * w, cy + 0.4 * h), (cx - 0.3 * w, cy + 0.4 * h))
    k[9] = [*wl, 0.9]
    k[10] = [*wr, 0.9]
    return Person(track_id=tid, box=box, conf=0.9, kpts=k)


def cfg(**over):
    c = dict(DEFAULTS["detection"])
    c.update(calibration_s=120, seat_settle_s=30)
    c.update(over)
    return c


def run(scene, t_end, view="front", start=0.0, **over):
    """scene(t) -> (persons, objects). Returns the finalised flags."""
    eng = BehaviourEngine(cfg(**over), view, EXAM_START, EXAM_END, start_t=start, frame_size=(W, H),
                          book=FlagBook(3.0, 8.0))
    t = start
    while t <= t_end:
        persons, objects = scene(t)
        eng.update(FrameResult(t, W, H, persons, objects))
        t = round(t + 1 / FPS, 4)
    eng.book.close_all()
    out = [eng.finalize(f) for f in eng.book.pop_finished()]
    return eng, [f for f in out if not f["drop"]]


def students(t, **mods):
    out = []
    for i, (name, (x, y)) in enumerate(SEATS.items(), start=1):
        if name in mods:
            p = mods[name](t, i, x, y)
            if p is not None:
                out.append(p)
        else:
            out.append(person(i, x, y))
    return out


def by_type(flags, kind):
    return [f for f in flags if f["type"] == kind]


def test_seats_are_labelled_front_row_first():
    eng, flags = run(lambda t: (students(t), []), 200)
    labels = {s.label for s in eng.seats.values()}
    assert labels == {"R1-S01", "R1-S02", "R1-S03", "R2-S01", "R2-S02", "R2-S03"}
    front = [s for s in eng.seats.values() if s.label == "R1-S01"][0]
    assert front.center[1] == pytest.approx(650, abs=1)  # bottom of the image
    assert flags == []  # quiet room, no flags


def test_back_view_numbers_rows_from_top():
    eng, _ = run(lambda t: (students(t), []), 200, view="back")
    r1 = [s for s in eng.seats.values() if s.label == "R1-S01"][0]
    assert r1.center[1] == pytest.approx(400, abs=1)


def test_phone_in_hand_is_flagged_for_the_right_seat():
    def scene(t):
        objs = []
        if 300 <= t <= 306:
            x, y = SEATS["e"]
            objs.append(Detection("cell phone", np.array([x + 25, y + 70, x + 45, y + 100]), 0.6))
        return students(t), objs
    _, flags = run(scene, 330)
    phones = by_type(flags, "phone_use")
    assert len(phones) == 1
    assert phones[0]["seat_label"] == "R1-S02" and phones[0]["severity"] == "high"
    assert phones[0]["end"] - phones[0]["start"] >= 5


def test_single_false_phone_detection_is_ignored():
    def scene(t):
        objs = [Detection("cell phone", np.array([660, 720, 680, 750]), 0.4)] if abs(t - 300) < 0.2 else []
        return students(t), objs
    _, flags = run(scene, 330)
    assert by_type(flags, "phone_use") == []


def test_sustained_head_turn_points_at_neighbour():
    def turn(t, i, x, y):
        return person(i, x, y, head_dx=0.45 if 400 <= t <= 408 else 0.0)
    _, flags = run(lambda t: (students(t, e=turn), []), 440)
    looks = by_type(flags, "looking_at_neighbour")
    assert len(looks) == 1
    assert looks[0]["seat_label"] == "R1-S02"
    assert looks[0]["details"]["toward_seat"] == "R1-S03"  # the student to the image-right
    assert looks[0]["start"] == pytest.approx(400, abs=0.5)


def test_head_turn_not_used_for_back_view_cameras():
    def turn(t, i, x, y):
        return person(i, x, y, head_dx=0.45 if 400 <= t <= 408 else 0.0)
    _, flags = run(lambda t: (students(t, e=turn), []), 440, view="back")
    assert by_type(flags, "looking_at_neighbour") == []


def test_repeated_short_glances():
    glance_starts = [400, 410, 420, 430, 440]
    def glance(t, i, x, y):
        on = any(s <= t < s + 1.5 for s in glance_starts)
        return person(i, x, y, head_dx=-0.4 if on else 0.0)
    _, flags = run(lambda t: (students(t, b=glance), []), 480)
    g = by_type(flags, "repeated_glancing")
    assert len(g) == 1 and g[0]["seat_label"] == "R2-S02"
    assert by_type(flags, "looking_at_neighbour") == []  # each glance is too short on its own


def test_leaning_together():
    def lean(direction):
        def f(t, i, x, y):
            return person(i, x, y, nose_shift=direction * 45 if 500 <= t <= 510 else 0.0)
        return f
    _, flags = run(lambda t: (students(t, d=lean(+1), e=lean(-1)), []), 540)
    lt = by_type(flags, "leaning_together")
    assert len(lt) == 1
    assert {lt[0]["seat_label"], *lt[0]["other_seats"]} == {"R1-S01", "R1-S02"}


def test_reaching_into_neighbour_space():
    def reach(t, i, x, y):
        if 500 <= t <= 503:
            return person(i, x, y, wrists=((x + 130, y + 30), (x - 30, y + 80)))
        return person(i, x, y)
    _, flags = run(lambda t: (students(t, a=reach), []), 530)
    r = by_type(flags, "reaching_over")
    assert len(r) == 1 and r[0]["seat_label"] == "R2-S01" and r[0]["other_seats"] == ["R2-S02"]


def test_left_seat_and_returned_is_flagged():
    def away(t, i, x, y):
        return None if 600 <= t <= 700 else person(i if t < 600 else 99, x, y)
    _, flags = run(lambda t: (students(t, c=away), []), 760)
    ls = by_type(flags, "left_seat")
    assert len(ls) == 1 and ls[0]["seat_label"] == "R2-S03"
    assert ls[0]["details"]["returned"] is True


def test_finishing_early_is_not_flagged_by_default():
    def gone(t, i, x, y):
        return None if t >= 600 else person(i, x, y)
    _, flags = run(lambda t: (students(t, c=gone), []), 760)
    assert by_type(flags, "left_seat") == []
    _, flags = run(lambda t: (students(t, c=gone), []), 760, flag_permanent_departures=True)
    ls = by_type(flags, "left_seat")
    assert len(ls) == 1 and ls[0]["details"]["returned"] is False


def test_unexpected_person_after_grace_period():
    def scene(t):
        ps = students(t)
        if t >= 1500:
            ps.append(person(50, 1100, 650))
        return ps, []
    _, flags = run(scene, 1600)
    u = by_type(flags, "unexpected_person")
    assert len(u) == 1 and u[0]["seat_label"].startswith("R1-X")


def test_ignore_zone_has_no_seat():
    zone = [[[0.6, 0.5], [0.8, 0.5], [0.8, 0.8], [0.6, 0.8]]]  # around x=1150-1536, y=540-864
    def scene(t):
        return students(t) + [person(77, 1300, 650)], []
    eng, _ = run(scene, 200, ignore_zones=zone)
    assert len(eng.seats) == 6


def test_flag_merging():
    book = FlagBook(gap_s=3, merge_s=8)
    for t in (0, 1, 2):
        book.signal(("x",), "phone_use", [1], 0.5, t)
    book.sweep(6)       # closed after gap
    book.signal(("x",), "phone_use", [1], 0.9, 9)  # within merge window -> same flag
    book.sweep(30)
    done = book.pop_finished()
    assert len(done) == 1 and done[0].start == 0 and done[0].last == 9 and done[0].peak == 0.9


@pytest.mark.parametrize("new_ids", [False, True])
def test_camera_outage_keeps_seats_and_does_not_flag_everyone(new_ids):
    def scene(t):
        if 600 <= t < 700:            # camera covered / feed lost: nobody visible for 100 s
            return [], []
        ps = students(t)
        if new_ids and t >= 700:      # the tracker may hand out new IDs afterwards
            for p in ps:
                p.track_id += 100
        return ps, []
    eng, flags = run(scene, 800)
    assert len(eng.seats) == 6
    assert {s.label for s in eng.seats.values()} == {"R1-S01", "R1-S02", "R1-S03", "R2-S01", "R2-S02", "R2-S03"}
    assert by_type(flags, "left_seat") == [] and by_type(flags, "unexpected_person") == []
    assert all(s.track_id is not None for s in eng.seats.values())
