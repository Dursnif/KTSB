"""A receipt points at ONE save (BUG-log 2026-12-07, memory feedback_rid_and_receipts): every profile observation gets
an id at save time, written in the same (encrypted) text as the observation, and the receipt's ref names it. Edits and
removals name the ids of the lines they actually changed. Old lines without an id are read unchanged; their ref is a
content hash of the line itself. No existing profile is rewritten.

Profiles live in tmp_path.
"""

import re

import pytest

from kaare_core import receipts
from kaare_core.crypto import generate_keypair
from kaare_core.tools import executor_personality as ep
from kaare_core.users import profile_manager as pm

PUB, PRIV = generate_keypair()
OBS_ID = re.compile(r"obs-[0-9a-f]{10}")


@pytest.fixture
def plain(tmp_path, monkeypatch):
    monkeypatch.setattr(pm, "USERS_DIR", tmp_path / "users")
    monkeypatch.setattr(pm, "_get_session_key", lambda uid, allow_system_key=False: None)
    return tmp_path / "users"


@pytest.fixture
def keyed(tmp_path, monkeypatch):
    monkeypatch.setattr(pm, "USERS_DIR", tmp_path / "users")
    monkeypatch.setattr(pm, "_get_session_key", lambda uid, allow_system_key=False: PRIV)
    return tmp_path / "users"


@pytest.fixture(autouse=True)
def _as_user():
    tok = receipts.acting_as("user_a")  # what dispatch sets in a tool call (change receipts need it)
    yield
    receipts.done(tok)


def _ref(reply: str) -> str:
    r = receipts.parse(reply)
    assert len(r) == 1, reply
    return r[0]["ref"]


def test_two_saves_on_one_day_get_two_refs(plain):
    a = _ref(ep._update_user_profile("første observasjon", "user_a", receipt_who="user_a"))
    b = _ref(ep._update_user_profile("andre observasjon", "user_a", receipt_who="user_a"))
    assert a != b
    ida, idb = OBS_ID.search(a).group(0), OBS_ID.search(b).group(0)
    text = (plain / "user_a" / "observations.md").read_text(encoding="utf-8")
    assert ida in text and idb in text  # the ref can be found again in the file


def test_an_edit_and_a_removal_name_the_lines_they_changed(plain):
    ep._update_user_profile("katten heter Pus", "user_a", receipt_who="user_a")
    ep._update_user_profile("hunden heter Bamse", "user_a", receipt_who="user_a")
    ref = _ref(ep._edit_user_profile("Pus", "katten het Pus (testinnhold)", "user_a"))
    edited_id = OBS_ID.search(ref).group(0)
    text = (plain / "user_a" / "observations.md").read_text(encoding="utf-8")
    line = next(ln for ln in text.splitlines() if "testinnhold" in ln)
    assert edited_id in line
    ref = _ref(ep._delete_from_user_profile("Bamse", "user_a"))
    assert OBS_ID.search(ref) and OBS_ID.search(ref).group(0) != edited_id


def test_old_lines_without_an_id_read_unchanged_and_get_a_line_ref(plain):
    d = plain / "user_a"
    d.mkdir(parents=True)
    old = "Toppdel som alltid står.\n\n## 2026-11-27\nliker te bedre enn kaffe\n\n## 2026-11-28\nhar en katt\n"
    (d / "observations.md").write_text(old, encoding="utf-8")
    before = pm.get_recent_observations("user_a", days=36500)
    ep._update_user_profile("ny observasjon", "user_a", receipt_who="user_a")
    after_text = (d / "observations.md").read_text(encoding="utf-8")
    assert after_text.startswith(old)  # nothing above the new entry was rewritten
    assert pm.get_recent_observations("user_a", days=36500).startswith(before)
    ref = _ref(ep._edit_user_profile("te bedre", "liker te (testinnhold)", "user_a"))
    assert "line-" in ref or OBS_ID.search(ref)  # names the line, not the search text
    assert ref != receipts.fragment_ref("profile_obs:user_a", "te bedre", 1)


def test_the_id_is_inside_the_encrypted_text_and_never_in_clear(keyed):
    ref = _ref(ep._update_user_profile("hemmelig observasjon", "user_a", receipt_who="user_a"))
    oid = OBS_ID.search(ref).group(0)
    d = keyed / "user_a"
    assert not (d / "observations.md").exists()
    raw = (d / "observations.enc").read_text(encoding="utf-8")
    assert oid not in raw and "hemmelig" not in raw
    assert oid in pm._read_obs_text("user_a")
