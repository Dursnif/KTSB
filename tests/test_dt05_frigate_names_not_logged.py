"""DT05 M1 (R-PERSON-04): a name Frigate CLAIMS (`sub_label` — a face or a plate name KTSB has not checked) never goes
into the raw Frigate log or an Argus line. The log keeps that a name was claimed (`name_claimed`), never the name;
Argus says «face, name not checked». On purpose: Argus and the inner voices lose Frigate's unchecked names — checked
names reach KTSB through the Frigate user's own pipe (the end-event hook), which still gets the claim in RAM as before.
Opt-out works as before: an opted-out person's claim is dropped before anything, also from the hook.

Users in tmp_path; the MQTT handler is fed a payload directly, its log writer captured; no broker, no live state."""

import asyncio
import json

import pytest

import kaare_argus
from adapters import mqtt_adapter
from kaare_core.users import frigate_consent, store


@pytest.fixture
def household(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "users.db")
    store.init_db()
    store.create_user(username="userb", display_name="Userb", role="adult", pin="482915")
    store.update_user("userb", frigate_faces=["Userb"])
    store.set_frigate_tracking("userb", False)
    frigate_consent.invalidate()
    yield
    frigate_consent.invalidate()


@pytest.fixture
def capture(monkeypatch):
    logged, hooked = [], []
    monkeypatch.setattr(mqtt_adapter, "_write_event_log",
                        lambda event_type, level, message, extra=None: logged.append((message, extra or {})))
    monkeypatch.setattr(mqtt_adapter, "_END_EVENT_HOOKS", [hooked.append])
    monkeypatch.setattr(mqtt_adapter, "spawn", lambda _r: None)
    return logged, hooked


def _event(label, sub_label, etype="end"):
    before = {"id": "1700000000.1-abc", "camera": "inngang", "label": label, "top_score": 0.9, "sub_label": sub_label,
              "start_time": 1.0, "end_time": 5.0, "has_snapshot": True}
    return json.dumps({"type": etype, "before": before, "after": before}).encode()


def _run(payload):
    asyncio.run(mqtt_adapter._process_frigate_event(payload))


@pytest.mark.parametrize(("label", "claim", "name"), [("person", ["Tove", 0.91], "Tove"),
                                                      ("car", ["AB12345", 0.88], "AB12345")])
def test_a_claimed_name_is_neither_in_the_raw_log_nor_in_argus(household, capture, label, claim, name):
    logged, hooked = capture
    _run(_event(label, claim))
    message, extra = logged[0]
    record = {"source": "frigate-mqtt", "stage": "detection_end", "message": message, **extra}
    assert name not in json.dumps(record, ensure_ascii=False)  # not in the raw log line, in any field
    assert record["name_claimed"] is True
    assert name not in kaare_argus.make_message(record, "frigate-mqtt")
    assert hooked[0]["sub_label"] == name  # the Frigate user's pipe still gets the claim (RAM, checked there)


def test_argus_never_shows_a_name_from_an_older_log_line(household):
    old = {"source": "frigate-mqtt", "stage": "detection_end", "camera": "inngang", "label": "person", "score": 0.9,
           "sub_label": "Tove", "sub_label_score": 0.9}
    line = kaare_argus.make_message(old, "frigate-mqtt")
    assert "Tove" not in line and line
    assert not kaare_argus.is_noise({**old, "stage": "detection_update"}, "frigate-mqtt")  # still kept as a face update


def test_an_opted_out_face_counts_as_no_claim_at_all(household, capture):
    logged, hooked = capture
    _run(_event("person", ["Userb", 0.93]))
    assert logged[0][1]["name_claimed"] is False
    assert hooked[0]["sub_label"] is None


def test_no_claim_is_plain_motion(household, capture):
    logged, _ = capture
    _run(_event("person", None))
    record = {"source": "frigate-mqtt", "stage": "detection_end", "message": logged[0][0], **logged[0][1]}
    assert record["name_claimed"] is False
    assert kaare_argus.is_noise({**record, "stage": "detection_update"}, "frigate-mqtt")  # anonymous updates = noise
