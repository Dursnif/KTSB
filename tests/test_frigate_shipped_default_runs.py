"""The camera pipe on the shipped default — the template file as it ships, Frigate's heavy modules m4–m6 off — takes
events, closes every episode and asks no model for more than the gate's look. A stranger's install runs this setup;
tests marked `frigate_household` describe a household with those modules on (R-KJERNE-01: the default must work).
Never touches live state (tmp DBs, the template file itself, fake model)."""

import json

import pytest

from kaare_core.frigate_user import modules, stm
from kaare_core.frigate_user import settings as fsettings
from kaare_core.frigate_user import store as fstore
from kaare_core.paths import ktsb_root
from tests.test_p144_s16_blind_gate import A_PERSON, T0, _ev, _kinds, _run
from tests.test_p144_s16_blind_gate import env as _s16_env  # noqa: F401 — fixture

TEMPLATE = ktsb_root() / "configs_default" / "frigate_user.yaml"


@pytest.fixture
def shipped(_s16_env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(fsettings, "CONFIG_PATH", TEMPLATE)  # read only: the pipe never writes its settings
    return _s16_env


def test_the_shipped_template_has_the_heavy_modules_off():
    res = modules.status()
    assert not any(res[m]["on"] for m in (4, 5, 6)) and res[3]["on"]


@pytest.mark.parametrize("label, role, look", [
    ("person", "front_door", A_PERSON),
    ("deer", "driveway", {"person": False, "animal": "deer", "vehicle": False, "nothing": False}),
    ("person", "driveway", {"person": False, "animal": "none", "vehicle": False, "nothing": True}),
])
def test_events_on_the_default_close_by_code_with_only_the_gate_s_look(shipped, label, role, look):
    before = TEMPLATE.read_bytes()
    shipped["look"] = json.dumps(look)
    assert fstore.record_event(_ev("e1", "door", T0, label=label, role=role))
    assert _run() == 1
    (ep,) = fstore.episodes_between(0, T0 * 2)
    assert ep.conclusion["status"] == "done" and ep.conclusion["by"] == "code"
    assert set(_kinds(shipped)) <= {"look"}  # no description, conclusion or 27B call: those need m4–m6
    assert stm.counts_as_memory(ep.conclusion) is False
    assert _run() == 0  # closed for good, never waits for a module that is off
    assert TEMPLATE.read_bytes() == before
