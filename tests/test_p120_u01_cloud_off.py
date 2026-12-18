"""s07 finding: with the cloud switched off (Settings → LLM / Models → Cloud LLM, `cloud.enabled: false`) nothing may go
to the cloud — not the «use online» trigger and not Miss Library online — even with a key in place and a role that may.
Decided in the one gate (R-KJERNE-44), with a plain refusal (D5)."""

import asyncio

import pytest

from kaare_core import access, config
from kaare_core.tools import executor
from kaare_core.users import store as ustore


@pytest.fixture
def adult(tmp_path, monkeypatch):
    monkeypatch.setattr(ustore, "DB_PATH", tmp_path / "users.db")
    ustore.init_db()
    ustore.create_user(username="cloud_anna", display_name="Anna", role="adult", pin="739148", must_change_pin=False)
    return access.make(rid="rid-cloud-1", user_id="cloud_anna", network="local")


def _cloud(monkeypatch, enabled):
    """The GUI switch as KTSB holds it (llm.yaml cloud.enabled → the loaded config every accessor reads)."""
    monkeypatch.setitem(config._LLM_CFG.setdefault("cloud", {}), "enabled", enabled)


@pytest.mark.parametrize("name, args", [(access.CLOUD, {"query": "x"}), ("library", {"action": "online", "query": "x"})])
def test_the_cloud_switched_off_closes_both_ways(adult, monkeypatch, name, args):
    _cloud(monkeypatch, False)
    d = access.decide(name, {**args, "_lang": "en"}, ctx=adult, log=False)
    assert not d and "cloud is switched off" in d.text and "LLM / Models" in d.text


def test_the_cloud_switched_on_is_allowed_for_a_role_that_may(adult, monkeypatch):
    _cloud(monkeypatch, True)
    assert access.decide(access.CLOUD, {"query": "x"}, ctx=adult, log=False)


def test_the_library_tool_does_not_run_online_with_the_cloud_off(adult, monkeypatch):
    _cloud(monkeypatch, False)
    ran = []

    async def fake_dispatch(name, arguments):
        ran.append(name)
        return "online answer"
    monkeypatch.setattr(executor, "_dispatch", fake_dispatch)

    async def turn():
        access.enter(adult)
        return await executor.execute_tool("library", {"action": "online", "query": "x", "_lang": "en"})
    assert asyncio.run(turn()).startswith("[Stopped") and ran == []
