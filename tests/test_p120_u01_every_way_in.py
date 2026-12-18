"""P120-u01 — every way in passes the one gate (R-KJERNE-44). A scan of the shipped code for every place that ACTS
(a tool call, a Home Assistant write, a speaker, the paid cloud, MQTT): each one consults `kaare_core.access` itself, or
is listed below with why it is already behind the gate. A new place that acts and is in neither fails this test — the
way to fix it is the gate, not a line in the list. And every way in sets the request's context."""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ACTS = re.compile(r'execute_tool\(|/api/ha_apply|/api/nl_apply|/api/exec_intent|/speak"|ask_llm_cloud\(|api_ask_cloud\('
                  r'|publish_mqtt\(|call_ha_service\(|/api/services/')

# file:function → why it is already behind the gate (it calls a dispatcher or runs inside a tool that decides first)
BEHIND_THE_GATE = {
    "kaare_core/routers/router_generate.py:_run_tc": "calls execute_tool, which decides",
    "kaare_core/dev_slot/tools.py:execute": "calls execute_tool / Mechanic's execute_tool, which decide",
    "kaare_core/dev_slot/tools.py:_delegate": "calls Mechanic's execute_tool, which decides",
    "kaare_core/agents/mechanic/tools.py:ask_with_tools": "calls Mechanic's execute_tool, which decides",
    "kaare_dev_meeting.py:_kare_dev_execute_tool": "calls execute_tool / Mechanic's execute_tool, which decide",
    "kaare_dev_meeting.py:_kare_investigate": "calls _kare_dev_execute_tool (above)",
    "kaare_dev_meeting.py:_ask_kare": "calls _kare_dev_execute_tool (above)",
    "kaare_core/tools/executor_library.py:_ask_library_online": "inside the library tool (action «online»), decided first",
    "kaare_api.py:exec_ha_direct": "dead: no caller (checked below)",
}
# The HA gateway (second wall) and the speaker/display output (DT05-s09, P120-u01 F3/E4): the ENTRANCES decide — the
# gateway's write routes through `_gated`, the bridge's /speak, its own voice turn and the Wyoming reply through
# `kaare_core.voice.output_access` — and the functions below run only after one of them (or after a tool / route that
# decided). They do not decide again: one action, one decision, one log line (E9). Checked in
# test_the_gateway_and_the_speakers_decide_at_their_entrances.
BEHIND_THE_GATE.update({
    "kaare_ha_gateway.py:call_ha_service": "reached via execute_ha_command ← _gated (decides), and notify._push_notify "
                                           "(decides NOTIFY first)",
    "kaare_ha_gateway.py:call_ha_service_slow_ok": "reached via execute_ha_command ← _gated (decides)",
    "kaare_ha_gateway.py:<module>": "route decorators (the path strings); every write route calls _gated (checked below)",
    "kaare_core/voice/providers/ha.py:speak": "a speaker provider: used only by the bridge's /speak and voice turns, "
                                              "which decide SPEECH first",
    "kaare_core/voice/providers/ha.py:set_volume": "a speaker provider: only inside a /speak that decided VOLUME",
    "adapters/display/ha.py:send": "reached only via send_display ← the announce / camera tools (execute_tool decides) "
                                   "and the admin display test route (require_admin)",
    "services/voice/voice_bridge.py:_ha_set_volume": "ducking inside a speech that was decided (not an action of its own)",
    "services/voice/voice_bridge.py:<module>": "route decorators (the path strings); /speak decides (checked below)",
    "kaare_core/tools/executor_media.py:_play_media_via_ha": "inside the media tool, decided by execute_tool",
})
S09_ENTRANCES = {  # file:function → the call that decides there
    "kaare_ha_gateway.py:_gated": "access.decide(",
    "services/voice/voice_bridge.py:speak_endpoint": "output_access.for_request(",
    "services/voice/voice_bridge.py:_run_pipeline": "output_access.for_voice_turn(",
    "services/voice/voice_bridge.py:_wyoming_route": "output_access.for_voice_turn(",
}

WAYS_IN = {  # file:function → sets the request's context
    "kaare_api.py:generate", "kaare_core/routers/router_generate.py:handle_generate", "kaare_night_sequence.py:_step",
    "kaare_core/dev_slot/run.py:_main_scoped", "kaare_dev_meeting.py:_main_scoped",
    "kaare_core/reflection_loop.py:_jang_cycle", "kaare_core/tools/timer_service.py:_fire_as_owner",
}


def _files():
    for top in (".", "kaare_core", "adapters", "services"):
        it = ROOT.glob("*.py") if top == "." else (ROOT / top).rglob("*.py")
        for f in it:
            if not ({"venv", "tests", "__pycache__"} & set(f.relative_to(ROOT).parts)):
                yield f


def _sites() -> dict[str, bool]:
    """file:function → does that function consult the gate itself."""
    out: dict[str, bool] = {}
    for f in _files():
        src = f.read_text(encoding="utf-8", errors="replace")
        if not ACTS.search(src):
            continue
        tree = ast.parse(src)
        docs = {n.value.lineno for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
        doc_lines = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and n.value.lineno in docs:
                doc_lines.update(range(n.value.lineno, (n.value.end_lineno or n.value.lineno) + 1))
        funcs = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
        lines = src.splitlines()
        for i, line in enumerate(lines, 1):
            if i in doc_lines or not ACTS.search(line) or line.strip().startswith(("#", "def ", "async def ")):
                continue
            enc = [fn for fn in funcs if fn.lineno <= i <= fn.end_lineno]
            fn = min(enc, key=lambda n: n.end_lineno - n.lineno) if enc else None
            key = f"{f.relative_to(ROOT).as_posix()}:{fn.name if fn else '<module>'}"
            body = "\n".join(lines[fn.lineno - 1:fn.end_lineno]) if fn else ""
            out[key] = out.get(key, False) or "access." in body
    return out


def test_every_place_that_acts_passes_the_gate():
    unexplained = sorted(k for k, gated in _sites().items() if not gated and k not in BEHIND_THE_GATE)
    assert unexplained == [], "acts without the one gate — route it through kaare_core.access"


def test_the_list_holds_no_stale_entries():
    sites = _sites()
    assert sorted(set(BEHIND_THE_GATE) - set(sites)) == []


def test_the_dead_direct_ha_call_has_no_caller():
    callers = [f for f in _files() if "exec_ha_direct(" in f.read_text(encoding="utf-8", errors="replace")
               and f.name != "kaare_api.py"]
    api = (ROOT / "kaare_api.py").read_text(encoding="utf-8")
    assert callers == [] and api.count("exec_ha_direct(") == 1  # its own def only (passed by name, never called)


def _fn(rel: str, name: str):
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == name)


@pytest.mark.parametrize("entrance", sorted(S09_ENTRANCES))
def test_the_gateway_and_the_speakers_decide_at_their_entrances(entrance):
    rel, func = entrance.split(":")
    assert S09_ENTRANCES[entrance] in ast.unparse(_fn(rel, func)), entrance


def test_no_gateway_route_reaches_ha_around_the_wall():
    """Every write route of the gateway goes through `_gated`; `execute_ha_command` is called nowhere else."""
    tree = ast.parse((ROOT / "kaare_ha_gateway.py").read_text(encoding="utf-8"))
    callers = {fn.name for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef)
               for n in ast.walk(fn) if isinstance(n, ast.Call) and ast.unparse(n.func) == "execute_ha_command"}
    assert callers == {"_gated"}
    for route in ("ha_apply", "exec_intent", "nl_apply"):
        assert "_gated(" in ast.unparse(_fn("kaare_ha_gateway.py", route)), route


@pytest.mark.parametrize("way", sorted(WAYS_IN))
def test_every_way_in_sets_the_context(way):
    rel, func = way.split(":")
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == func)
    body = ast.unparse(fn)
    assert re.search(r"access\.(enter|system)\(", body), way
