"""DT05-s02 (fix, December release) — P144 «empty picture» in the question tiles (P144 Bugs 2026-12-04 + 2026-12-11).

Before: when Frigate kept no event snapshot, the pipe analysed a recording frame but threw it away
(`_keep_event_snapshot` kept only img_src == "snapshot") → no file → the tile said «Ingen bilde lagret», and the question
lists offered the event anyway. The owner's three points, as approved by the main session:
  (1) code keeps the frame the pipe has (snapshot OR recording); a recording hole at the event's middle → start / end /
      ±2 s INSIDE the event window, never outside it;
  (2) a question without a kept picture is never offered — only while snapshots are kept (snapshots_max_mb > 0; with 0
      it is as before);
  (3) a missing picture is a fact about the pipe: check["no_picture"] = cause on the row, counted on reading, never an
      answer or a weight; a 404 is told apart from a timeout.
Never touches live state: s06a's env points frigate.db / users.db / configs at tmp_path; Frigate REST is faked.
"""

import asyncio

import httpx
import pytest

from kaare_core.domain import frigate_store
from kaare_core.frigate_user import picture_health, pipe, questions
from tests import test_p144_s06a_pipe as s06a
from tests import test_p144_s12_camera_settings as s12

T0 = s06a.T0
env = s06a.env
cams = s12.cams


def _http(status: int) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "http://frigate/x")
    return httpx.HTTPStatusError(str(status), request=req, response=httpx.Response(status, request=req))


def _run(ev, name=None, score=None):
    """pipe.process + every background task it spawned (the snapshot keep runs in one)."""
    async def main():
        result = await pipe.process(ev, name, score)
        for _ in range(20):
            rest = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            if not rest:
                break
            await asyncio.gather(*rest, return_exceptions=True)
        return result
    return asyncio.run(main())


@pytest.fixture
def frigate(cams, monkeypatch, tmp_path):
    """Frigate with no event snapshot (404); the recording answers per `state["recording"]`: ts → bytes or exception."""
    state = {"asked": [], "recording": lambda ts: s06a._jpeg()}

    async def no_snapshot(event_id, height=None):
        raise _http(404)

    async def recording(camera, ts, height=480):
        state["asked"].append(ts)
        r = state["recording"](ts)
        if isinstance(r, BaseException):
            raise r
        return r

    monkeypatch.setattr(pipe, "_load_snapshot", s12.REAL_LOAD_SNAPSHOT)
    monkeypatch.setattr(frigate_store, "SNAPSHOT_DIR", tmp_path / "snaps")
    monkeypatch.setattr(pipe.frigate_adapter, "fetch_event_snapshot", no_snapshot)
    monkeypatch.setattr(pipe.frigate_adapter, "fetch_recording_snapshot", recording)
    monkeypatch.setattr(pipe, "_SNAPSHOT_RETRY_S", 0)
    monkeypatch.setattr(pipe, "_RECORDING_RETRY_S", 0)
    return state


def _kept(eid) -> bool:
    return (frigate_store.SNAPSHOT_DIR / f"{eid}.jpg").is_file()  # the file the tile shows (no new helper needed)


def _window(eid):
    e = s06a._stored(eid)
    return e, e.start_ts, e.end_ts


# ── (1) the picture the pipe has is kept ─────────────────────────────────────────────────────────

def test_recording_only_event_keeps_its_picture(frigate):
    _run(s12._ev("p1"))
    e, _, _ = _window("p1")
    assert e.check["image"] == "recording"
    assert _kept("p1"), "the recording frame the pipe analysed was not kept"
    assert "no_picture" not in e.check


def test_hole_at_the_middle_uses_another_moment_inside_the_event(frigate):
    def rec(ts):
        return _http(404) if not frigate["asked"] or ts == frigate["asked"][0] else s06a._jpeg()
    frigate["recording"] = rec
    _run(s12._ev("p2"))
    e, lo, hi = _window("p2")
    mid = frigate["asked"][0]
    assert _kept("p2")
    assert e.check["image"] == "recording" and e.check["frame_ts"] != pytest.approx(mid, abs=0.01)
    assert all(lo - 0.01 <= ts <= hi + 0.01 for ts in frigate["asked"]), frigate["asked"]


def test_no_recording_anywhere_in_the_window_is_a_recording_gap(frigate):
    frigate["recording"] = lambda ts: _http(404)
    _run(s12._ev("p3"))
    e, lo, hi = _window("p3")
    assert not _kept("p3")
    assert e.check["no_picture"] == "recording_gap" and "image" not in e.check
    assert len(frigate["asked"]) >= 3  # the middle (+ its retry) and more moments
    assert all(lo - 0.01 <= ts <= hi + 0.01 for ts in frigate["asked"])


def test_a_timeout_is_not_a_hole(frigate):
    frigate["recording"] = lambda ts: TimeoutError()
    _run(s12._ev("p4"))
    e, _, _ = _window("p4")
    assert len(frigate["asked"]) == 2  # the middle and its retry — no other moments for a timeout
    assert e.check["no_picture"] == "timeout"


def test_unselected_event_wanting_no_picture_gets_no_cause(frigate):
    _run(s12._ev("p5", camera="veg", has_snapshot=False))  # road camera: not selected, no claim → no picture wanted
    assert "no_picture" not in s06a._stored("p5").check and frigate["asked"] == []


@pytest.mark.parametrize("exc, cause", [(_http(404), "404"), (_http(500), "error"), (TimeoutError(), "timeout"),
                                        (httpx.ReadTimeout("t"), "timeout"), (RuntimeError("x"), "error")])
def test_fail_cause_tells_404_from_timeout(exc, cause):
    assert pipe._fail_cause(exc) == cause


@pytest.mark.parametrize("why, cause", [
    ({"snapshot": "404", "recording": "404"}, "recording_gap"),
    ({"snapshot": "404"}, "event_404"),
    ({"snapshot": "none"}, "no_snapshot"),
    ({"snapshot": "404", "recording": "timeout"}, "timeout"),
    ({"snapshot": "timeout"}, "timeout"),
    ({"snapshot": "error", "recording": "error"}, "error"),
])
def test_no_picture_cause_words(why, cause):
    assert pipe._no_picture_cause(why) == cause


def test_window_moments_never_leave_the_window():
    ms = pipe._window_moments(105.0, (100.0, 110.0))
    assert ms[0] == 105.0 and all(100.0 <= m <= 110.0 for m in ms) and {100.0, 110.0} <= set(ms)
    short = pipe._window_moments(100.5, (100.0, 101.0))  # a one-second event: ±2 s clipped to its ends
    assert all(100.0 <= m <= 101.0 for m in short)


# ── (2) no picture → not offered (only while snapshots are kept) ─────────────────────────────────

@pytest.fixture
def cap(monkeypatch):
    def set_cap(mb):
        monkeypatch.setattr(frigate_store, "snapshots_max_mb", lambda: mb, raising=False)  # raising: red run on old code
    return set_cap


def test_pictured_filters_only_while_snapshots_are_kept(frigate, cap, tmp_path):
    (tmp_path / "snaps").mkdir(exist_ok=True)
    (tmp_path / "snaps" / "has.jpg").write_bytes(b"x")
    cap(500)
    p = questions._pictured()
    assert p("has") and not p("missing")
    cap(0)
    p = questions._pictured()
    assert p("has") and p("missing")  # keep none (a GUI choice): as before, nothing filtered


def test_admin_candidates_skip_an_event_without_a_picture(frigate, cap, monkeypatch):
    frigate["recording"] = lambda ts: _http(404)
    _run(s12._ev("q1", camera="innkjorsel"))  # no picture anywhere (another camera: same moment + camera = crowded, N54)
    frigate["recording"] = lambda ts: s06a._jpeg()
    _run(s12._ev("q2"))  # recording frame kept
    monkeypatch.setattr(questions, "_user", lambda u: {"username": u, "role": "admin"})
    monkeypatch.setattr(questions.settings, "enabled", lambda: True)
    now = s06a._stored("q2").start_ts + 60
    cap(500)
    ids = {q["event_id"] for q in questions.admin_candidates("admin", now=now)}
    assert "q2" in ids and "q1" not in ids
    cap(0)
    ids = {q["event_id"] for q in questions.admin_candidates("admin", now=now)}
    assert {"q1", "q2"} <= ids


# ── (3) counted on reading, per camera and cause ─────────────────────────────────────────────────

def test_no_picture_counts_per_camera_and_cause(frigate):
    frigate["recording"] = lambda ts: _http(404)
    _run(s12._ev("c1"))
    frigate["recording"] = lambda ts: TimeoutError()
    _run(s12._ev("c2"))
    frigate["recording"] = lambda ts: s06a._jpeg()
    _run(s12._ev("c3"))
    counts = picture_health.no_picture_counts(0, T0 * 2)
    assert counts == {"inngang": {"recording_gap": 1, "timeout": 1}}


def test_no_picture_counts_never_raise(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db gone")
    monkeypatch.setattr(picture_health.store, "events_between", boom)
    assert picture_health.no_picture_counts(0, 1) == {}
