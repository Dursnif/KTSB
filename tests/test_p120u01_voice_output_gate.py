"""P120-u01 E4 — speech and volume out of a speaker pass the one decision (kaare_core.access) with the caller's context.

The bridge needs the voice venv and loads speech models, so (as test_n54/test_p151 do) its wiring is checked in the
source: both entrances ask the gate BEFORE anything is scheduled or played. The decision itself is exercised on
`kaare_core.voice.output_access`, the plain module the bridge calls — through `access`, never a rule of its own.
"""

import ast
from pathlib import Path

import pytest

from kaare_core import access, service_auth
from kaare_core.voice import output_access

BRIDGE = Path(__file__).resolve().parent.parent / "services" / "voice" / "voice_bridge.py"


def _func(name: str) -> ast.AsyncFunctionDef:
    for node in ast.walk(ast.parse(BRIDGE.read_text(encoding="utf-8"))):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found in the bridge")


def _first_line(fn: ast.AST, pred) -> int | None:
    lines = [n.lineno for n in ast.walk(fn) if isinstance(n, ast.Call) and pred(ast.unparse(n.func))]
    return min(lines) if lines else None


# ── wiring (source) ──────────────────────────────────────────────────────────
def test_speak_route_asks_the_gate_before_it_schedules_or_plays():
    fn = _func("speak_endpoint")
    gate = _first_line(fn, lambda f: f == "output_access.for_request")
    play = _first_line(fn, lambda f: f in ("_speak_as", "_speak_background", "background_tasks.add_task"))
    assert gate is not None, "POST /speak plays without asking the gate"
    assert play is not None and gate < play


def test_the_voice_turn_asks_the_gate_before_the_reply_is_played():
    fn = _func("_run_pipeline")
    gate = _first_line(fn, lambda f: f == "output_access.for_voice_turn")
    play = _first_line(fn, lambda f: f in ("_play_on_nodes", "_play_local"))
    assert gate is not None, "the voice turn plays its reply without asking the gate"
    assert play is not None and gate < play


def test_the_wyoming_reply_asks_the_gate_before_it_is_played():
    fn = _func("_wyoming_route")
    gate = _first_line(fn, lambda f: f == "output_access.for_voice_turn")
    play = _first_line(fn, lambda f: f in ("_play_on_nodes", "_play_local", "loop.run_in_executor"))
    assert gate is not None, "a Wyoming satellite's reply plays without asking the gate"
    assert play is not None and gate < play
    # the reply is decided for the same person the question was asked for
    assert "_wyoming_identity(" in ast.unparse(_func("_wyoming_ask_kaare"))


def test_the_speech_runs_under_the_callers_context():
    """The speech runs after the reply (background task / confirm): it must carry the context it was decided with,
    so every later check and log line has the same user and RID."""
    src = ast.unparse(_func("_speak_as"))
    assert "_speak_background(" in src
    assert "access.enter(" in src and "access.leave(" in src


# ── the decision (behaviour) ─────────────────────────────────────────────────
@pytest.fixture
def env(tmp_path, monkeypatch):
    pytest.importorskip("bcrypt")  # the behaviour tests build users.db with the API's store (main venv)
    from kaare_core.users import store  # noqa: PLC0415 — needs bcrypt (main venv)

    monkeypatch.setattr(store, "DB_PATH", tmp_path / "users.db")
    store.init_db()
    store.create_user(username="anna", display_name="Anna", role="admin", pin="482915", must_change_pin=False)
    store.create_user(username="lokal", display_name="Lokal", role="adult", pin="583716", must_change_pin=False)
    store.update_user("lokal", vpn_access="local_only")
    monkeypatch.setattr(service_auth, "_TOKEN_PATH", tmp_path / "service_token.env")
    monkeypatch.setattr(service_auth, "_cache", {"mtime": None, "token": ""})
    service_auth.ensure_service_token()
    monkeypatch.setattr(access, "ACCESS_LOG", tmp_path / "access.log")


def _h(user, network="local", rid="rid-v-1", token=True):
    h = access.headers(access.ToolContext(rid=rid, user_id=user, network=network, source="announce", origin="house"))
    return {**h, **(service_auth.service_headers() if token else {})}


def test_a_known_user_at_home_may_speak_and_set_the_volume(env):
    ctx, d = output_access.for_request(_h("anna"), volume=0.3)
    assert d and ctx.user_id == "anna" and ctx.rid == "rid-v-1"


def test_no_context_speaks_nothing(env):
    _, d = output_access.for_request(service_auth.service_headers())
    assert not d and d.step == "identity"


def test_a_forged_context_without_the_service_key_speaks_nothing(env):
    _, d = output_access.for_request(_h("anna", token=False))
    assert not d


def test_local_only_off_the_home_network_speaks_nothing(env):
    """A «local only» user reaching KTSB from outside makes no speaker talk."""
    _, d = output_access.for_request(_h("lokal", network="external"))
    assert not d and d.step == "network" and d.text
    assert output_access.refusal(d)["status"] == "refused"


def test_the_voice_turn_speaks_to_the_person_at_the_node(env):
    ctx, d = output_access.for_voice_turn(rid="rid-stt-1", user_id="unknown_user")
    assert d and ctx.source == "voice" and ctx.network == "local"
