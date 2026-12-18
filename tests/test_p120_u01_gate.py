"""P120-u01 — one way in (R-KJERNE-44): every action passes ONE decision with the request's context.

Each test sets the context the way its way in will (`access.enter` / `access.system`) and calls the REAL function that
acts today; the acting part underneath is replaced by a recorder, so nothing reaches a device, the cloud or a file of the
house. Red on v1.11.1 code = the action ran although the context forbids it.
"""

import asyncio

import pytest

from kaare_core import access, log_buffer, service_auth
from kaare_core.agents.mechanic import tools as mechanic_tools
from kaare_core.tools import executor, timer_service
from kaare_core.users import store as ustore


@pytest.fixture
def users(tmp_path, monkeypatch):
    monkeypatch.setattr(ustore, "DB_PATH", tmp_path / "users.db")
    ustore.init_db()
    for name, role in (("p120_anna", "adult"), ("p120_kid", "child"), ("p120_boss", "admin")):
        ustore.create_user(username=name, display_name=name, role=role, pin="739148", must_change_pin=False)
    ustore.update_user("p120_anna", vpn_access="ai_only")
    monkeypatch.setattr(access, "ACCESS_LOG", tmp_path / "access.log")
    return tmp_path


@pytest.fixture
def ran(monkeypatch):
    """Record every tool that really ran (executor._dispatch), instead of running it."""
    calls = []

    async def fake_dispatch(name, arguments):
        calls.append((name, arguments.get("action")))
        return f"ran {name}"

    monkeypatch.setattr(executor, "_dispatch", fake_dispatch)
    return calls


def _as(ctx):
    """Run `fn` under the context, as the way in will."""
    def run(coro_fn):
        async def go():
            tok = access.enter(ctx)
            try:
                return await coro_fn()
            finally:
                access.leave(tok)
        return asyncio.run(go())
    return run


_N = iter(range(10**9))


def _ctx(user, network="local", **kw):
    """A fresh RID per context: the raised origin is kept per RID, a reused one would carry over between tests."""
    return access.make(rid=f"rid-p120-{user}-{next(_N)}", user_id=user, network=network, **kw)


# ── F1: execute_tool, the one door for every tool call ───────────────────────

def test_a_stranger_cannot_switch_a_device_through_any_caller(users, ran):
    out = _as(_ctx("unknown_user", source="voice_bridge"))(
        lambda: executor.execute_tool("ha_control", {"action": "turn_on", "entity_id": "light.x", "_lang": "en"}))
    assert ran == []
    assert out.startswith("[Stopped: ha_control turn_on.") and "Tools" in out  # plain words + where it opens


@pytest.mark.parametrize("name, args", [
    ("ha_control", {"action": "turn_on", "entity_id": "light.x"}),
    ("media", {"action": "play", "query": "x"}),
    ("announce", {"action": "speak", "text": "x"}),
    ("timer", {"action": "set", "ha_payload": {"action": "turn_on", "entity_id": "light.x"}}),
    ("restart_docker_container", {"container": "x"}),
    ("library", {"action": "online", "query": "x"}),
])
def test_kare_s_own_jobs_never_act_in_the_house_or_the_cloud(users, ran, name, args):
    """Reflection, dev meeting and dev slot run as `kare` with a fixed list: today the dev meeting offers every tool."""
    out = _as(_ctx("kare", source="dev_meeting"))(lambda: executor.execute_tool(name, {**args, "_lang": "en"}))
    assert ran == [] and "Stopped" in out


def test_kare_s_own_jobs_still_read(users, ran):
    _as(_ctx("kare", source="dev_meeting"))(lambda: executor.execute_tool("memory", {"action": "search", "query": "x"}))
    assert ran == [("memory", "search")]


def test_vpn_ai_only_talks_but_does_not_switch(users, ran):
    run = _as(_ctx("p120_anna", network="vpn"))
    out = run(lambda: executor.execute_tool("ha_control", {"action": "turn_off", "entity_id": "light.x", "_lang": "nb"}))
    assert ran == [] and "Ekstern tilgang (VPN)" in out
    run(lambda: executor.execute_tool("get_weather", {}))
    assert ran == [("get_weather", None)]


def test_after_web_text_the_turn_may_not_switch_a_device(users, ran):
    async def turn():
        await executor.execute_tool("web_search", {"query": "capital of Norway"})
        return await executor.execute_tool("ha_control", {"action": "turn_off", "entity_id": "light.x", "_lang": "en"})
    out = _as(_ctx("p120_boss"))(turn)
    assert ran == [("web_search", None)]
    assert "text from the web" in out and "new message" in out


def test_a_locked_voice_node_keeps_personal_tools_closed(users, ran):
    out = _as(_ctx("global_user", node_locked=True, source="voice_bridge"))(
        lambda: executor.execute_tool("note", {"action": "write", "list_name": "handleliste", "text": "x", "_lang": "en"}))
    assert ran == [] and "Stopped" in out


def test_a_child_s_offered_tools_hold_in_every_caller(users, ran):
    """Role per action: library online is not offered to a child (tool_permissions), whoever calls execute_tool."""
    _as(_ctx("p120_kid"))(lambda: executor.execute_tool("library", {"action": "online", "query": "x"}))
    assert ran == []


def test_mechanic_answers_only_the_admin_and_kare(users, monkeypatch):
    listed = []
    monkeypatch.setattr(mechanic_tools, "_shared_list_files", lambda a: listed.append(1) or "files")
    out = _as(_ctx("unknown_user"))(lambda: mechanic_tools.execute_tool("utforsk", {"action": "liste"}, "en"))
    assert listed == [] and "Stopped" in out
    _as(_ctx("p120_boss"))(lambda: mechanic_tools.execute_tool("utforsk", {"action": "liste"}, "en"))
    assert listed == [1]


# ── F2: the ways that act without a tool call ────────────────────────────────

@pytest.fixture
def timers(tmp_path, monkeypatch):
    monkeypatch.setattr(timer_service, "_persist_timers", lambda: None)
    monkeypatch.setattr(timer_service, "_timers", {})
    return tmp_path


class _Task:
    cancelled = False

    def cancel(self):
        self.cancelled = True


def test_only_the_owner_or_an_admin_cancels_a_timer(users, timers):
    for tid in ("t1", "t2"):
        timer_service._timers[tid] = {"user_id": "p120_anna", "task": _Task(), "fires_at_ts": 9e9}

    async def cancel(tid):
        return timer_service.cancel_timer(tid, lang="en")
    _as(_ctx("p120_kid"))(lambda: cancel("t1"))
    assert "t1" in timer_service._timers  # someone else's timer stays
    _as(_ctx("p120_boss"))(lambda: cancel("t1"))  # an admin may
    _as(_ctx("p120_anna"))(lambda: cancel("t2"))  # and the owner
    assert timer_service._timers == {}


def test_a_firing_timer_is_decided_again_under_its_owner(users, timers, monkeypatch):
    posted = []

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kw):
            posted.append(url)
            raise RuntimeError("test: no gateway")

    monkeypatch.setattr(timer_service.httpx, "AsyncClient", FakeClient)
    info = {"user_id": "unknown_user", "action": "ha_action", "notify_via": [],
            "ha_payload": {"action": "turn_on", "entity_id": "light.x"}, "fires_at_ts": 1}
    asyncio.run(timer_service._fire("t-stranger", info))
    assert posted == []  # the owner's role has no device control today → the stored action does not run


# ── one test that lists every way in ─────────────────────────────────────────

def test_every_decision_is_logged_once_with_its_rid(users, ran):
    _as(_ctx("unknown_user"))(lambda: executor.execute_tool("ha_control", {"action": "turn_on", "entity_id": "x"}))
    log_buffer.flush()  # the gate writes through the log buffer (batched)
    lines = (users / "access.log").read_text(encoding="utf-8").strip().splitlines() if (users / "access.log").exists() \
        else []
    access_lines = [ln for ln in lines if '"user": "unknown_user"' in ln]
    assert len(access_lines) == 1 and '"allowed": false' in access_lines[0]


# ── s06 round 8 ──────────────────────────────────────────────────────────────

def test_no_context_is_no_identity_and_nothing_acts():
    for name in ("ha_control", access.SPEECH, access.NOTIFY, access.VOLUME, access.DISPLAY, "get_weather"):
        d = access.decide(name, {"action": "turn_on"}, ctx=access.STRICTEST, log=False)
        assert not d and d.step == "identity", name


def test_output_actions_pass_role_and_network(users):
    stranger = _ctx("unknown_user", source="voice_bridge")
    assert access.decide(access.SPEECH, ctx=stranger, log=False)  # a visitor at the door gets an answer
    assert not access.decide(access.NOTIFY, ctx=stranger, log=False)  # but no push to anyone's phone
    ustore.update_user("p120_kid", vpn_access="local_only")
    away = _ctx("p120_kid", network="external")  # a user with access at home only
    assert access.decide(access.SPEECH, ctx=away, log=False).step == "network"


def test_entering_again_mid_turn_never_lowers_the_origin(users):
    async def turn():
        first = _ctx("p120_boss", source="work_round")  # outside text
        access.enter(first)
        access.enter(access.make(rid=first.rid, user_id="p120_boss"))  # the same turn (same RID) sets a «house» context
        return access.current().origin
    assert asyncio.run(turn()) == access.ORIGIN_EXTERNAL


def test_headers_count_only_behind_the_service_key(users, monkeypatch):
    monkeypatch.setattr(service_auth, "_TOKEN_PATH", users / "service_token.env")
    monkeypatch.setattr(service_auth, "_cache", {"mtime": None, "token": ""})
    service_auth.ensure_service_token()
    sent = access.headers(_ctx("p120_boss"))
    assert access.from_headers(sent) == access.STRICTEST  # no key → nothing trusted
    got = access.from_headers({**sent, **service_auth.service_headers()})
    assert got.user_id == "p120_boss" and got.role == "admin"  # role read again from the store, never sent


def test_a_thread_sees_the_turn_s_context(users):
    async def turn():
        access.enter(_ctx("p120_kid"))
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, access.bound(lambda: access.current().user_id))
    assert asyncio.run(turn()) == "p120_kid"


def test_a_refusal_without_a_language_speaks_the_household_s(users, monkeypatch):
    monkeypatch.setattr(access, "_household_lang", lambda: "de")
    d = access.decide("ha_control", {"action": "turn_on"}, ctx=_ctx("unknown_user"), log=False)
    assert d.text.startswith("[Gestoppt")


@pytest.mark.parametrize("action", ["open", "close", "set_temperature", "turn_on", "media_pause"])
def test_gateway_and_fastpath_actions_follow_one_table(users, action):
    """open/close/set_temperature are not ha_control enum values: an admin at home still gets them, a stranger not."""
    args = {"action": action, "entity_id": "x"}
    for name in (access.HA_WRITE, access.FASTPATH):
        assert access.decide(name, args, ctx=_ctx("p120_boss"), log=False), (name, action)
        assert not access.decide(name, args, ctx=_ctx("unknown_user"), log=False), (name, action)


def test_reading_a_state_through_the_gateway_is_a_read(users):
    ctx = _ctx("p120_anna", network="vpn")  # AI only away from home: reads, never writes
    assert access.decide(access.HA_WRITE, {"action": "get_state", "entity_id": "x"}, ctx=ctx, log=False)
    assert not access.decide(access.HA_WRITE, {"action": "open", "entity_id": "x"}, ctx=ctx, log=False)


def test_outside_text_from_a_parallel_tool_call_still_closes_the_turn(users, ran):
    """The chat runs a round's tool calls as parallel tasks (each with a copy of the context); the origin must still
    rise for the whole turn, including the next round."""
    async def turn():
        await asyncio.gather(executor.execute_tool("web_search", {"query": "x"}),
                             executor.execute_tool("get_weather", {}))
        return await executor.execute_tool("ha_control", {"action": "turn_on", "entity_id": "light.x", "_lang": "en"})
    out = _as(_ctx("p120_boss"))(turn)
    assert ("ha_control", "turn_on") not in ran and "text from the web" in out
