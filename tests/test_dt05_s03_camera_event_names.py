"""N54 B1 + legacy tool name rule (DT05 December variant of the January test_p144_s33_camera_names checks).

The camera tool's Frigate event list (action «frigate») and the legacy tool `hent_frigate_hendelser` name a camera by its
display name, never the raw Frigate id; a face name from Frigate is shown only when the user may see names
(`frigate_query.names_allowed`), as a labelled claim in the user's language, never the raw [name, score] list.
Frigate is never called: `fetch_events` is replaced by a fixed list.
"""

import asyncio

import pytest

from kaare_core.tools import executor_camera as ec

EVENTS = [{"id": "e1", "camera": "cam_1", "label": "person", "start_time": 1700000000.0, "top_score": 0.91,
           "sub_label": ["Ola", 0.93]}]


@pytest.fixture
def frigate(monkeypatch):
    async def fake_fetch_events(camera=None, label=None, limit=10):
        return [dict(e) for e in EVENTS]

    monkeypatch.setattr(ec, "fetch_events", fake_fetch_events)
    monkeypatch.setattr(ec, "_camera_display", lambda cam: {"cam_1": "Inngang"}.get(cam, cam))
    allowed = {"v": False}
    monkeypatch.setattr(ec.frigate_query, "names_allowed", lambda uid: allowed["v"])
    return allowed


def _frigate_action(lang="en"):
    return asyncio.run(ec.dispatch("camera", {"action": "frigate", "_user_id": "user_a", "lang": lang}))


def _legacy(lang="en"):
    return asyncio.run(ec.dispatch("hent_frigate_hendelser", {"_user_id": "user_a", "lang": lang}))


@pytest.mark.parametrize("call", [_frigate_action, _legacy])
def test_event_list_names_the_camera_never_its_id(frigate, call):
    out = call()
    assert "Inngang" in out and "cam_1" not in out


@pytest.mark.parametrize("call", [_frigate_action, _legacy])
def test_face_name_only_when_names_are_allowed(frigate, call):
    frigate["v"] = False
    assert "Ola" not in call()
    frigate["v"] = True
    out = call()
    assert "Ola" in out and "0.93" not in out
