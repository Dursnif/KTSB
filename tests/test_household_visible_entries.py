"""household_visible.current_context is a LIST of entries per person (BUG-log 2026-12-06, kaare-9b): a household «away»
entry written to every admin/adult must update that person's own household entry and leave their other entries alone —
before the fix `update_household_visible` replaced the whole list with the one dict. And writing a profile WITHOUT the
person's key (they are not logged in) must never drop their encrypted private part.

Profiles live in tmp_path; no real profile is read or written.
"""

import asyncio

import pytest
import yaml

from kaare_core.crypto import encrypt_dict, generate_keypair
from kaare_core.tools import executor_household as eh
from kaare_core.tools import household_state as hs
from kaare_core.users import profile_manager as pm

PUB, PRIV = generate_keypair()
PEOPLE = [{"username": "person_a", "role": "admin"}, {"username": "person_b", "role": "adult"},
          {"username": "person_c", "role": "child"}]


@pytest.fixture
def home(tmp_path, monkeypatch):
    users = tmp_path / "users"
    monkeypatch.setattr(pm, "USERS_DIR", users)
    monkeypatch.setattr(pm, "_get_session_key", lambda uid, allow_system_key=False: None)  # nobody logged in
    monkeypatch.setattr(hs, "_STATE_PATH", tmp_path / "household_state.yaml")
    monkeypatch.setattr(eh, "list_users", lambda: PEOPLE)
    return users


def _write(users, user, hv_context, private=False):
    d = users / user
    d.mkdir(parents=True, exist_ok=True)
    prof = {"household_visible": {"preferred_name": user, "current_context": hv_context}, "meta": {"user_id": user}}
    if private:
        prof["private_encrypted"] = encrypt_dict({"identity": {"known_name": "hemmelig"}}, PRIV)
    (d / "profile.yaml").write_text(yaml.dump(prof, allow_unicode=True), encoding="utf-8")
    return prof


def _ctx(users, user):
    return yaml.safe_load((users / user / "profile.yaml").read_text(encoding="utf-8"))["household_visible"][
        "current_context"]


def test_away_keeps_each_persons_own_entries(home):
    own_a = {"text": "A er på jobb til 16", "set": "2026-12-06", "expires": None, "trigger": None}
    _write(home, "person_a", [own_a])
    _write(home, "person_b", "B har fri i dag")  # legacy string form
    asyncio.run(eh.dispatch("household", {"action": "set_away", "reason": "ferie"}, user_id="person_a"))
    a, b = _ctx(home, "person_a"), _ctx(home, "person_b")
    assert isinstance(a, list) and own_a in a and any(e.get("trigger") == "household_home" for e in a)
    assert isinstance(b, list) and "B har fri i dag" in b and any(
        isinstance(e, dict) and e.get("trigger") == "household_home" for e in b)
    assert not (home / "person_c").exists()  # only admin/adult get the entry


def test_a_second_away_updates_the_household_entry_not_adds_one(home):
    _write(home, "person_a", [{"text": "egen", "set": "2026-12-06", "expires": None, "trigger": None}])
    for reason in ("ferie", "hytta"):
        asyncio.run(eh.dispatch("household", {"action": "set_away", "reason": reason}, user_id="person_a"))
    a = _ctx(home, "person_a")
    house = [e for e in a if isinstance(e, dict) and e.get("trigger") == "household_home"]
    assert len(house) == 1 and "hytta" in house[0]["text"] and len(a) == 2


def test_an_already_broken_single_dict_is_kept_as_an_entry(home):
    broken = {"text": "Husstand på bortreise", "set": "2026-07-01", "expires": None, "trigger": "household_home"}
    _write(home, "person_a", broken)
    pm.update_household_visible("person_a", "current_context", {"text": "egen ny", "set": "2026-12-06",
                                                                 "expires": None, "trigger": None})
    a = _ctx(home, "person_a")
    assert isinstance(a, list) and broken in a and len(a) == 2


def test_writing_without_the_key_never_drops_the_private_part(home):
    before = _write(home, "person_a", [], private=True)["private_encrypted"]
    pm.update_household_visible("person_a", "current_context", {"text": "x", "set": "2026-12-06", "expires": None,
                                                                "trigger": None})
    raw = yaml.safe_load((home / "person_a" / "profile.yaml").read_text(encoding="utf-8"))
    assert raw.get("private_encrypted") == before
