"""Consent door fails CLOSED on first load (BUG-log 2026-11-26 ~6481, DT05 December fix on v1.11.1's shape).

Before: when the users DB could not be read and consent had never been read in this process, `untracked_faces()`
returned the empty starting set, so every opted-out person's Frigate name passed the door (MQTT, REST, storage).
Now: never read + unreadable → every Frigate name counts as opted out (dropped); after one good read a DB error keeps
the last good set (unchanged). Placeholders only; the users store is replaced in memory, nothing is read from disk."""

import pytest

from kaare_core.users import frigate_consent as fc


class _Store:
    def __init__(self):
        self.fail = False
        self.faces = ["person a"]  # the real store returns casefolded names

    def list_untracked_frigate_faces(self):
        if self.fail:
            raise RuntimeError("users.db unreadable")
        return list(self.faces)


@pytest.fixture
def store(monkeypatch):
    s = _Store()
    monkeypatch.setattr(fc, "store", s)
    monkeypatch.setattr(fc, "_cache", {"faces": frozenset(), "at": 0.0})
    monkeypatch.setattr(fc, "_door", {"read_ok": False, "warned": False}, raising=False)
    return s


def test_never_read_and_unreadable_drops_every_name(store):
    store.fail = True
    assert fc.is_untracked("Person A") is True
    assert fc.is_untracked(["Person B", 0.91]) is True  # nobody opted out by that name — still dropped: fail closed
    ev = fc.strip_event({"sub_label": "Person B", "data": {"sub_label": ["Person B", 0.9], "sub_label_score": 0.9}})
    assert ev["sub_label"] is None and ev["data"]["sub_label"] is None


def test_after_one_good_read_an_error_keeps_the_last_good_set(store):
    assert fc.is_untracked("person a") is True and fc.is_untracked("Person B") is False
    store.fail = True
    fc.invalidate()
    assert fc.is_untracked("Person A") is True and fc.is_untracked("Person B") is False


def test_no_name_is_never_untracked(store):
    store.fail = True
    assert fc.is_untracked(None) is False and fc.is_untracked("") is False
