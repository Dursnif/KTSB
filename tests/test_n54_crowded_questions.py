"""N54 (owner decision 2026-12-01): «Var det deg?» never asks about an event where code sees more than one person.

«More than one person» from stored data only:
  - seen together: another person event on the SAME camera has a box point (Frigate's box track, J19) within
    TOGETHER_S of one of this event's box points — both tracked in view at the same moment;
  - without boxes on either event: their [start, end] windows overlap by more than Frigate's end-time linger
    (FRIGATE_LINGER_S — end_time runs 6–8 s past the last sighting, P144-s25), so a hand-over at a door is not «two»;
  - or the snapshot itself showed two or more faces (`check["snapshot"]["faces"]`, kept by the pipe from Frigate's
    `data.attributes` from now on — older events carry no count).
One rule for every channel: the GUI list, the chat queue and open chat cards, the answer itself, admin's «hvem var
dette?» list and its answer. December: the questions API carries no box (the picture frame in the GUI is January). Placeholders only; users.db, frigate.db and weights.db in tmp_path."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kaare_core.frigate_user import pipe, questions
from kaare_core.frigate_user import store as fstore
from kaare_core.memory import chat_questions
from kaare_core.routers import router_frigate_user as rfu
from kaare_core.users import auth
from tests import test_p149_j2_questions as j2

env = j2.env  # the shared fixture: users.db, frigate.db, weights.db and the yaml files in tmp_path
NOW, _ev = j2.NOW, j2._ev

H = 3600
T = NOW - 2 * H
SNAP = [0.41, 0.22, 0.12, 0.47]


def _with(ev, *, boxes=None, end=None, snapshot=None):
    ev.boxes = boxes if boxes is not None else []
    if end is not None:
        ev.end_ts = end
    if snapshot is not None:
        ev.check = {**ev.check, "snapshot": snapshot}
    return ev


def _track(t0, n=5, x=0.4):
    return [[round(t0 + i, 2), x, 0.2, 0.1, 0.4, 0.5, 0, 0] for i in range(n)]


def _other(event_id, start, camera="cam_door"):
    """A second person nobody named (faceless) — enough for «two people in view»."""
    return _ev(event_id, start, ref=None, kind="unknown", claim="none", sensors={}, camera=camera)


def _mine(user="user_a"):
    return {q["event_id"] for q in questions.candidates(user, "gui")}


def test_alone_is_asked(env):
    fstore.record_event(_with(_ev("e1", T), boxes=_track(T), snapshot={"box": SNAP, "faces": 1}))
    # a person who came 15 s later — the windows touch only through Frigate's linger, never seen together
    fstore.record_event(_with(_other("e2", T + 15), boxes=_track(T + 15)))
    assert _mine() == {"e1"}
    app = TestClient(_app())
    items = app.get("/api/frigate_user/questions/mine", headers=_hdr("user_a")).json()["questions"]
    cam = [i for i in items if i["kind"] == "camera"]
    assert len(cam) == 1 and cam[0]["event_id"] == "e1" and "box" not in cam[0]  # December: no box in the API


def test_two_people_seen_together_on_the_same_camera_are_never_asked(env):
    fstore.record_event(_with(_ev("e1", T), boxes=_track(T)))
    fstore.record_event(_with(_other("e2", T + 2), boxes=_track(T + 2, x=0.7)))
    assert _mine() == set()


def test_the_same_moment_on_another_camera_is_not_two_people(env):
    fstore.record_event(_with(_ev("e1", T), boxes=_track(T)))
    fstore.record_event(_with(_other("e2", T + 2, camera="cam_yard"), boxes=_track(T + 2)))
    assert _mine() == {"e1"}


def test_without_boxes_a_long_overlap_counts_and_a_linger_does_not(env):
    fstore.record_event(_with(_ev("e1", T), end=T + 30))
    fstore.record_event(_with(_other("e2", T + 25), end=T + 60))  # 5 s overlap = Frigate's linger
    assert _mine() == {"e1"}
    fstore.record_event(_with(_other("e3", T + 5), end=T + 40))  # 25 s together
    assert _mine() == set()


def test_two_faces_on_the_snapshot_is_never_asked(env):
    fstore.record_event(_with(_ev("e1", T), boxes=_track(T), snapshot={"box": SNAP, "faces": 2}))
    assert _mine() == set()


def test_chat_queue_open_card_answer_and_admin_follow_the_same_rule(env):
    fstore.record_event(_with(_ev("e1", T), boxes=_track(T)))
    card = chat_questions.add_card("user_a", "camera", "e1", source="gui")
    assert [c["qid"] for c in chat_questions.open_cards("user_a", now=NOW)] == [card["qid"]]
    fstore.record_event(_with(_other("e2", T + 1), boxes=_track(T + 1, x=0.8)))  # a second person turns up in the data
    assert chat_questions.open_cards("user_a", now=NOW) == []  # the open card drops out
    assert questions.queue_for("user_a", "e1")["error"] == "not_a_question"
    assert questions.answer("user_a", "e1", "yes")["error"] == "not_a_question"
    assert [q["event_id"] for q in questions.admin_candidates("boss", now=NOW)] == []
    assert questions.answer_about("boss", "user_b", "e1")["error"] == "not_a_question"


def test_admin_list_carries_no_box(env):
    fstore.record_event(_with(_ev("e1", T), boxes=_track(T), snapshot={"box": SNAP, "faces": 1}))
    fstore.record_event(_with(_ev("e9", T + 600), boxes=_track(T + 600)))  # an older-style event: no snapshot facts
    qs = TestClient(_app()).get("/api/frigate_user/questions/who", headers=_hdr("boss", "admin")).json()["questions"]
    assert {q["event_id"] for q in qs} == {"e1", "e9"} and all("box" not in q for q in qs)


@pytest.mark.parametrize(("data", "want"), [
    ({"box": [0.41, 0.22, 0.12, 0.47], "attributes": [{"label": "face", "box": [0.45, 0.25, 0.03, 0.05]}]},
     {"box": [0.41, 0.22, 0.12, 0.47], "faces": 1}),
    ({"box": [0.1, 0.1, 0.2, 0.2], "attributes": [{"label": "face"}, {"label": "face"}, {"label": "license_plate"}]},
     {"box": [0.1, 0.1, 0.2, 0.2], "faces": 2}),
    ({"box": [1.4, 0.1, 0.2, 0.2]}, {"box": None, "faces": 0}),  # not a relative box → none (never a guess)
    ({}, {"box": None, "faces": 0}),
])
def test_pipe_keeps_the_snapshot_box_and_face_count_from_frigate(data, want):
    assert pipe._snapshot_facts(data) == want


def _app():
    app = FastAPI()
    app.include_router(rfu.router)
    return app


def _hdr(user, role="adult"):
    return {"Authorization": f"Bearer {auth.create_token(user, role)}"}


@pytest.fixture(autouse=True)
def _events_have_pictures(monkeypatch):
    """DT05-s02: a question is offered only with a kept picture. These tests are about other rules, so their events
    count as pictured (the picture filter itself: tests/test_dt05_s02_no_picture.py)."""
    monkeypatch.setattr(questions.frigate_store, "has_snapshot", lambda _event_id: True)
