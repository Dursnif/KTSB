"""N48 B1 — «Restartet ✓» only when the service is really back.

The bug (owner, 2026-11-26): the receipt came at once — `systemctl restart` returns as soon as a `Type=simple` unit's
process is forked, and the API restarted itself 0.6 s AFTER answering ok. The restart now waits for a real sign of
life: the service's port (address from config), or — for a unit without a port — the same process running for a few
seconds; the API itself hands the page its boot id so the page can see a NEW process answer."""

import asyncio

import pytest

from kaare_core.routers import router_system as rs


class _Done:
    returncode, stdout, stderr = 0, "", ""


@pytest.fixture
def fast(monkeypatch):
    """systemd on the host, a restart that 'succeeds' at once, short waits, no real sleeping."""
    monkeypatch.setattr(rs, "_IN_DOCKER", False)
    monkeypatch.setattr(rs.subprocess, "run", lambda *a, **k: _Done())
    monkeypatch.setattr(rs, "RESTART_READY_TIMEOUT_S", 2.0)
    monkeypatch.setattr(rs, "RESTART_STABLE_S", 0.3)
    monkeypatch.setattr(rs, "RESTART_POLL_S", 0.01)
    clock = {"t": 0.0}
    monkeypatch.setattr(rs.time, "monotonic", lambda: clock["t"])

    def sleep(s):
        clock["t"] += s

    monkeypatch.setattr(rs.time, "sleep", sleep)
    return clock


def test_restart_waits_until_the_service_answers_on_its_port(fast, monkeypatch):
    answers = iter([False, False, False, True])
    seen = []

    def port(host, p):
        seen.append((host, p))
        return next(answers)

    monkeypatch.setattr(rs, "_port_answers", port)
    res = rs.restart_service_blocking("gateway", wait_ready=True)
    assert res["ok"] is True
    assert res["ready"] is True and res["check"] == "port"
    assert len(seen) == 4  # the receipt waited for the answer, it did not come at once


def test_not_answering_in_time_is_said_honestly(fast, monkeypatch):
    monkeypatch.setattr(rs, "_port_answers", lambda host, p: False)
    res = rs.restart_service_blocking("voice", wait_ready=True)
    assert res["ok"] is False
    assert res["code"] == "not_ready" and res["started"] is True


def test_a_unit_without_a_port_must_stay_up_for_a_while(fast, monkeypatch):
    monkeypatch.setattr(rs, "_unit_main_pid", lambda unit: 4242)
    res = rs.restart_service_blocking("argus", wait_ready=True)
    assert res["ok"] is True and res["check"] == "stable"
    assert fast["t"] >= rs.RESTART_STABLE_S


def test_a_unit_that_keeps_crashing_is_not_ready(fast, monkeypatch):
    pids = iter(range(100, 10_000))
    monkeypatch.setattr(rs, "_unit_main_pid", lambda unit: next(pids))  # a new process every poll = crash loop
    res = rs.restart_service_blocking("jing", wait_ready=True)
    assert res["ok"] is False and res["code"] == "not_ready"


def test_ready_addresses_come_from_config(monkeypatch):
    conf = {("internal", "ha_gateway"): "http://gw.example:18002", ("ollama", "embed"): "http://emb.example:19446",
            ("internal", "voice_bridge"): "http://10.1.2.3:18011"}

    def svc(section, key=None):
        if key is None:
            return {}
        return conf.get((section, key))

    monkeypatch.setattr(rs, "_svc", svc)
    monkeypatch.setattr(rs, "_IN_DOCKER", False)
    assert rs._ready_target("gateway") == ("gw.example", 18002)
    assert rs._ready_target("embedding") == ("emb.example", 19446)
    assert rs._ready_target("voice") == ("10.1.2.3", 18011)
    assert rs._ready_target("argus") is None  # no port → «stable for a while»


def test_loopback_target_in_docker_falls_back_to_stable(monkeypatch):
    monkeypatch.setattr(rs, "_svc", lambda s, k=None: "http://127.0.0.1:8011" if k == "voice_bridge" else None)
    monkeypatch.setattr(rs, "_IN_DOCKER", True)
    assert rs._ready_target("voice") is None  # 127.0.0.1 is the API container itself there


def test_the_api_gives_the_page_its_boot_id_to_watch(monkeypatch):
    monkeypatch.setattr(rs, "_IN_DOCKER", False)

    class Tasks:
        def add_task(self, *a, **k):
            pass  # never really restart in a test

    res = asyncio.run(rs.api_restart_service("kaare", Tasks(), _u={"role": "admin"}))
    assert res["ok"] is True and res["self"] is True
    assert res["boot_id"] == rs._BOOT_ID
    assert res["ready_timeout_s"] == rs.RESTART_READY_TIMEOUT_S
    assert asyncio.run(rs.api_boot_id(_u={"role": "admin"})) == {"boot_id": rs._BOOT_ID}


def test_the_restart_button_waits_for_readiness(fast, monkeypatch):
    """The GUI's endpoint (not only the helper) waits — and off the event loop."""
    calls = []

    def blocking(key, wait_ready=False):
        calls.append((key, wait_ready))
        return {"ok": True}

    monkeypatch.setattr(rs, "restart_service_blocking", blocking)
    asyncio.run(rs.api_restart_service("gateway", None, _u={"role": "admin"}))
    assert calls == [("gateway", True)]
