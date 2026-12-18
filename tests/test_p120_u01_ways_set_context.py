"""s06 R11 (b): every way in sets the request's context ITSELF. These tests run WITHOUT the conftest default context
(`no_request_context`): each calls the real way in and reads the context at the first call after it. A way that forgot
`access.enter/system` shows the strictest context (no identity) here — and would refuse everything in use."""

import asyncio

import pytest
from starlette.requests import Request

import kaare_api
import kaare_dev_meeting
import kaare_night_sequence as ns
from kaare_core import access
from kaare_core import reflection_loop as rl
from kaare_core.dev_slot import run as dev_slot_run
from kaare_core.memory.short_term import ShortTermMemory
from kaare_core.routers import router_generate as rg
from kaare_core.tools import timer_service

pytestmark = pytest.mark.no_request_context


class _Stop(BaseException):  # leaves the way in right after the context was read, past any `except Exception`
    pass


def _grab(seen):
    def grab(*a, **k):
        seen.append(access.current())
        raise _Stop()
    return grab


def _assert_set(seen, user, source=None):
    assert seen, "the way in never reached the call after its context"
    ctx = seen[0]
    assert ctx.user_id == user and ctx.rid, ctx
    if source:
        assert ctx.source == source, ctx


def test_before_any_way_in_there_is_no_context():
    assert access.current() == access.STRICTEST


def test_the_chat_entrance_sets_it(monkeypatch):
    seen = []
    monkeypatch.setattr(kaare_api, "_identify_caller", lambda h, b: ("global_user", True))
    monkeypatch.setattr(kaare_api, "_client_ip_of", lambda http: "127.0.0.1")
    monkeypatch.setattr(kaare_api, "_get_network_context", lambda ip: "local")
    monkeypatch.setattr(kaare_api, "_rate_check", lambda k, n: True)
    monkeypatch.setattr(kaare_api, "_route_log", lambda *a, **k: None)
    monkeypatch.setattr(kaare_api, "match_fastpath", _grab(seen))
    http = Request({"type": "http", "method": "POST", "path": "/api/generate", "headers": [], "client": ("127.0.0.1", 1)})
    with pytest.raises(_Stop):
        asyncio.run(kaare_api.generate(kaare_api.PromptRequest(prompt="hei", source="voice_bridge"), http))
    _assert_set(seen, "global_user", "voice_bridge")


def test_the_turn_sets_it_after_the_voice_unlock(monkeypatch):
    seen = []
    monkeypatch.setattr(rg, "_reply_lang", _grab(seen))
    with pytest.raises(_Stop):
        asyncio.run(rg.handle_generate(prompt="hei", user_id="global_user", memory=ShortTermMemory(), rid="rid-w",
                                       source="gui", network_context="local"))
    _assert_set(seen, "global_user", "gui")


def test_a_night_step_sets_it():
    seen = []

    async def body():
        seen.append(access.current())
    asyncio.run(ns._step("probe", body(), 10))
    _assert_set(seen, "kare", "night_probe")


def test_jang_sets_it(tmp_path, monkeypatch):
    seen = []
    (tmp_path / "t.txt").write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(rl, "_INNER_THOUGHTS_PATH", tmp_path / "t.txt")
    monkeypatch.setattr(rl, "_read_inner_tail", _grab(seen))
    with pytest.raises(_Stop):
        asyncio.run(rl._run_jang_reflection())
    _assert_set(seen, "kare", "reflection")


def test_a_firing_timer_sets_its_owner(monkeypatch):
    seen = []
    monkeypatch.setattr(timer_service, "_deliver_tts", _grab(seen))
    with pytest.raises(_Stop):
        asyncio.run(timer_service._fire("t-ctx", {"user_id": "global", "action": "tts_response", "fires_at_ts": 1}))
    _assert_set(seen, "global", "timer")


def test_the_dev_slot_sets_it(monkeypatch):
    seen = []
    monkeypatch.setattr(dev_slot_run.steps, "Budget", _grab(seen))
    with pytest.raises(_Stop):
        asyncio.run(dev_slot_run.main())
    _assert_set(seen, "kare", "dev_slot")


def test_the_dev_meeting_sets_it(monkeypatch):
    seen = []
    monkeypatch.setattr(kaare_dev_meeting, "now_local", _grab(seen))
    with pytest.raises(_Stop):
        asyncio.run(kaare_dev_meeting.main())
    _assert_set(seen, "kare", "dev_meeting")


def test_after_each_way_in_the_task_is_clean_again():
    assert access.current() == access.STRICTEST
