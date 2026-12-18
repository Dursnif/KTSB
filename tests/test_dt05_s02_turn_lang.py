"""DT05-s02 (P142, fix) — the turn's language is the WHOLE turn's language.

Before: the language switch (P142, 13.12) set only the system prompt and the «reply in X» line. The rest of the turn kept
the house's language: KTSB block markers and turn notes, the tool descriptions, the tool results (executors read the
user's setting), the P172 waiting phrase and the enforcer's own retry note («Svaret ditt var på feil språk …» in an
English turn, rid-1797173802473). A short message («Who won Eurovision 2026?») gave no language at all → house language.
Now (main session's go, proposal A–D):
  A. one turn language, decided once (`kaare_core.turn_lang.turn_language`): the message's own language → the user's
     recent messages' language when it differs from the house's → the user's own language setting → None (the house);
  B. tool descriptions in that language (`config.get_tools_for_role(..., lang=)`);
  C. tool results: `run_tool_call` sets the code-only `args["_lang"]` like `_rid`; executors read `turn_lang.of_args`;
     `_lang` never reaches tool_calls.log, the tool trace or the model;
  (D, the P172 waiting ladder, is not in this release — left out.)
A Norwegian user in a Norwegian house gets a byte-identical prompt (prefix cache): checked by running the same full turn
with the new resolution and with the old formula (message_lang or the user's setting).
Full turns run with every socket refused (no test reaches a house service, R-TEST-16); the model call is captured.
"""

import asyncio
import builtins
import io
import re
import socket
from pathlib import Path

import pytest

from kaare_core import config, rooms, turn_lang
from kaare_core.memory import long_term, semantic_memory_file
from kaare_core.memory.short_term import ShortTermMemory
from kaare_core.routers import router_generate as rg
from kaare_core.tools import executor, i18n, lister
from kaare_core.tools.definitions import get_tools
from kaare_core.users import store as ustore

ROOT = Path(__file__).resolve().parent.parent
_LIVE_STATE = "/kaare/state"
EXECUTORS = ["executor.py", "executor_library.py", "executor_memory.py", "executor_agents.py", "executor_media.py",
             "executor_world.py", "executor_ha.py", "executor_camera.py"]


# ── A. one turn language ─────────────────────────────────────────────────────────────────────────

@pytest.fixture
def house(monkeypatch):
    state = {"house": "nb", "override": None}
    monkeypatch.setattr(turn_lang, "household_lang", lambda: state["house"])
    monkeypatch.setattr(turn_lang, "get_user_lang_override", lambda uid: state["override"])
    return state


def test_the_message_wins(house):
    house["override"] = "de"
    assert turn_lang.turn_language("u", "Please tell me what time it is now.", ["Hva er klokka nå, og hva står på lista?"]) == "en"


def test_a_short_message_takes_the_users_recent_language(house):
    assert i18n.message_lang("Eurovision 2026?") is None
    assert turn_lang.turn_language("u", "Eurovision 2026?", ["Who won the Ballon d'Or in 2025, please?"]) == "en"


def test_recent_messages_are_read_newest_first(house):
    recent = ["Wie spät ist es jetzt und was steht auf meiner Liste?", "Please tell me what is on the list."]
    assert turn_lang.turn_language("u", "Rome?", recent) == "de"


def test_recent_language_equal_to_the_house_changes_nothing(house):
    # a Norwegian history in a Norwegian house: exactly as before (the user's setting, else None) — no new reply line
    assert turn_lang.turn_language("u", "Rome?", ["Hva er klokka nå, og hva står på lista?"]) is None
    house["override"] = "en"
    assert turn_lang.turn_language("u", "Rome?", ["Hva er klokka nå, og hva står på lista?"]) == "en"


def test_nothing_known_falls_back_to_the_setting_then_none(house):
    assert turn_lang.turn_language("u", "Rome?", []) is None
    house["override"] = "de"
    assert turn_lang.turn_language("u", "Rome?", []) == "de"


def test_of_args_reads_the_code_set_language_else_the_users(monkeypatch):
    monkeypatch.setattr(turn_lang, "get_lang", lambda uid="global": "nb")
    assert turn_lang.of_args({"_lang": "en", "_user_id": "u"}) == "en"
    assert turn_lang.of_args({"_user_id": "u"}) == "nb"
    assert turn_lang.of_args({"_lang": "", "_user_id": "u"}) == "nb"


# ── B. tool descriptions ─────────────────────────────────────────────────────────────────────────

def _desc(tools):
    return {t["function"]["name"]: t["function"].get("description", "") for t in tools}


def test_tools_for_role_follow_the_given_language(monkeypatch):
    en = _desc(config.get_tools_for_role("admin", "u", lang="en"))
    nb = _desc(config.get_tools_for_role("admin", "u", lang="nb"))
    monkeypatch.setattr(config, "get_lang", lambda uid="global": "en", raising=False)
    ref = _desc(config.get_tools_for_role("admin", "u"))  # what an English user got before: the same per-role list
    assert en and en != nb and en == ref


# ── C. tool results: _lang is code-set, never seen or logged ─────────────────────────────────────

class _Enf:
    turn_origin = "user"

    def check_origin(self, *a):
        return None

    def check_tool_call(self, *a):
        return None


def test_run_tool_call_hands_the_turn_language_on_and_never_logs_it(monkeypatch):
    if not hasattr(rg, "run_tool_call"):
        pytest.skip("this copy runs tool calls inline (no run_tool_call) — covered by the whole-turn tool test below")
    seen = {}

    async def fake_exec(name, args):
        seen.update(args)
        return "ok"
    monkeypatch.setattr(rg, "execute_tool", fake_exec)
    monkeypatch.setattr(rg, "refuse_unoffered_call", lambda *a, **k: None)
    model_args = {"query": "Ballon d'Or 2025"}
    name, args, res, status = asyncio.run(rg.run_tool_call(
        "library", model_args, user_id="u", rid="rid-x", block_ha_write=False, source_node="", node_locked=False,
        source="", enforcer=_Enf(), offered={}, lang="en", role="adult", user_text="Who won the Ballon d'Or 2025?"))
    assert seen["_lang"] == "en"
    assert "_lang" not in model_args  # the model's own call is untouched
    entry = rg.tool_trace_entry(1, name, args, res, status, "en")
    assert "_lang" not in entry["args"]


@pytest.mark.parametrize("fname", EXECUTORS)
def test_executors_read_the_turn_language(fname):
    src = (ROOT / "kaare_core" / "tools" / fname).read_text(encoding="utf-8")
    assert 'get_lang(arguments.get("_user_id"' not in src, f"{fname} still reads the user's setting per call"
    assert "turn_lang.of_args(arguments, get_lang)" in src


# ── the whole turn (captured model call; every socket refused) ───────────────────────────────────

@pytest.fixture
def no_network(monkeypatch, tmp_path):
    monkeypatch.setattr(long_term, "DB_PATH", tmp_path / "interactions.db")  # never the house's LTM (conftest guard)
    monkeypatch.setattr(long_term, "_ltm", None, raising=False)
    monkeypatch.setattr(ustore, "DB_PATH", tmp_path / "users.db")
    ustore.init_db()
    ustore.create_user(username="dt05_turn_user", display_name="Turn User", role="adult", pin="739148")
    ustore.create_user(username="dt05_tool_user", display_name="Tool User", role="adult", pin="739148")
    tried = []
    real = socket.socket.connect

    def refuse(self, addr, *a):
        if self.family == socket.AF_UNIX:
            return real(self, addr, *a)
        tried.append(addr)
        raise OSError(f"test: no network ({addr})")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", lambda self, addr: (tried.append(addr), 111)[1])

    # the model's size decides whether tools are offered at all (< 9 B → none). With Ollama (the shipped default) the
    # size is asked over the network, which is refused here → 7 B → no tools. These tests are about language, so the
    # size is fixed to «no filtering» (as vLLM/cloud give) — the same on every install.
    async def no_size_filter(*a, **kw):
        return 999.0
    monkeypatch.setattr(rg, "get_model_size_b", no_size_filter)
    # and no file under the house's state/ (memory, lists, profiles …): a test turn must never read house data
    monkeypatch.setattr(semantic_memory_file, "_FALLBACK_PATH", tmp_path / "semantic_memory_fallback.jsonl")
    if hasattr(rooms, "HA_CACHE_PATH"):
        monkeypatch.setattr(rooms, "HA_CACHE_PATH", tmp_path / "ha_registry.json")
        # get_register binds its paths as defaults when defined — point the default at tmp too
        monkeypatch.setattr(rooms.get_register, "__defaults__", (rooms.ROOMS_PATH, tmp_path / "ha_registry.json"))
    real_open = builtins.open
    state_hits: list[str] = []

    def guarded_open(file, *a, **kw):
        if isinstance(file, (str, Path)) and str(Path(file)).startswith(_LIVE_STATE):
            state_hits.append(str(file))  # recorded: the caller may swallow the error
            raise AssertionError(f"test turn opened house state: {file}")
        return real_open(file, *a, **kw)
    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_open)
    yield tried
    assert not state_hits, f"the turn read house state: {sorted(set(state_hits))}"


def _turn(monkeypatch, text, history=(), user="dt05_turn_user"):
    got: list[dict] = []
    built: list[str] = []

    async def capture(*a, **kw):
        got.append(dict(kw))
        raise RuntimeError("captured")
    monkeypatch.setattr(rg, "ask_llm_with_tools", capture)
    real_for_profile = rg.ModelEnforcer.for_profile

    def spy(profile, lang, **kw):
        built.append(lang)
        return real_for_profile(profile, lang, **kw)
    monkeypatch.setattr(rg.ModelEnforcer, "for_profile", staticmethod(spy))
    mem = ShortTermMemory()
    for u, a in history:
        mem.add_dialog(role="user", text=u, user_id=user)
        mem.add_dialog(role="assistant", text=a, user_id=user)
    asyncio.run(rg.handle_generate(prompt=text, user_id=user, memory=mem, rid="rid-dt05", source="gui"))
    assert got, "the turn never reached the model"
    return got[0], built


def _last_user(kw):
    msgs = kw.get("messages") or []
    return str(msgs[-1].get("content", "")) if msgs else ""


@pytest.fixture
def nb_house(monkeypatch):
    monkeypatch.setattr(turn_lang, "household_lang", lambda: "nb")
    monkeypatch.setattr(rg, "_get_lang", lambda uid="global": "nb")
    monkeypatch.setattr(config, "get_lang", lambda uid="global": "nb", raising=False)
    monkeypatch.setattr(turn_lang, "get_user_lang_override", lambda uid: None)


def test_an_english_turn_is_english_through(no_network, nb_house, monkeypatch):
    kw, built = _turn(monkeypatch, "Who won the Ballon d'Or in 2025, please?")
    content = _last_user(kw)
    assert i18n.t("gen_network_local", "en") in content and i18n.t("gen_network_local", "nb") not in content
    if "gen_ktsb_block_open" in i18n._T:  # the block marker (not in every release)
        assert i18n.t("gen_ktsb_block_open", "en") in content
        assert i18n.t("gen_ktsb_block_open", "nb") not in content
    assert i18n.t("stm_header", "nb") not in content  # the short-term memory heading too
    assert kw.get("reply_lang") == "en" and built and built[0] == "en"
    tools = _desc(kw.get("tools") or [])
    en_ref = _desc(get_tools("en"))
    nb_ref = _desc(get_tools("nb"))
    shared = [n for n in tools if n in en_ref and en_ref[n] != nb_ref.get(n)]
    assert shared and all(tools[n] != nb_ref[n] for n in shared)  # not one Norwegian tool description


def test_a_short_message_after_english_turns_is_english(no_network, nb_house, monkeypatch):
    kw, _ = _turn(monkeypatch, "Eurovision 2026?",
                  history=[("Who won the Ballon d'Or in 2025, please?", "Ousmane Dembélé won it.")])
    assert kw.get("reply_lang") == "en"
    assert i18n.t("gen_network_local", "en") in _last_user(kw)


def test_a_tool_call_in_a_whole_turn_carries_the_turn_language(no_network, nb_house, monkeypatch):
    calls, seen = [], []

    async def model(*a, **kw):
        calls.append(kw)
        if len(calls) == 1:
            tc = [{"function": {"name": "note", "arguments": {"list_name": "handle", "action": "write", "text": "bread"}}}]
            return {"ok": True, "text": "", "meta": {}, "tool_calls": tc,
                    "message": {"role": "assistant", "content": "", "tool_calls": tc}}
        text = "Added bread to the shopping list."
        return {"ok": True, "text": text, "meta": {}, "message": {"role": "assistant", "content": text}}

    async def fake_exec(name, args):
        seen.append(dict(args))
        return "ok"
    monkeypatch.setattr(rg, "ask_llm_with_tools", model)
    monkeypatch.setattr(rg, "execute_tool", fake_exec)
    mem = ShortTermMemory()
    # its own user: a finished turn leaves a one-shot «previous request id» note for the next turn of the same user
    asyncio.run(rg.handle_generate(prompt="Please add bread to the shopping list.", user_id="dt05_tool_user",
                                   memory=mem, rid="rid-dt05t", source="gui"))
    assert seen and seen[0].get("_lang") == "en"
    model_args = calls[0].get("messages") or []
    assert all("_lang" not in str(m) for m in model_args)


_TS = re.compile(r"\d{4}-\d{2}-\d{2}T[\d:.+]+|\d{1,2}:\d{2}(:\d{2})?|\d{1,2}\.\s?\w+\s\d{4}|rid-\d+")


def _norm(kw) -> str:
    keep = {k: kw.get(k) for k in ("messages", "tools", "reply_lang", "personality", "time_in_messages")}
    return _TS.sub("#", repr(keep))


@pytest.mark.parametrize("text,history", [
    ("Hva er klokka nå, og hva står på handlelista mi?", ()),
    ("Roma?", [("Hva er hovedstaden i Italia, og hva er klokka der?", "Roma.")]),
    ("Kan du skru av lyset på kjøkkenet?", [("Hva er klokka nå?", "Den er 12.")]),
])
def test_a_norwegian_turn_is_byte_identical_to_the_old_resolution(no_network, nb_house, monkeypatch, text, history):
    new, _ = _turn(monkeypatch, text, history)
    monkeypatch.setattr(turn_lang, "turn_language",
                        lambda uid, t, recent=(): i18n.message_lang(t) or turn_lang.get_user_lang_override(uid))
    old, _ = _turn(monkeypatch, text, history)
    assert _norm(new) == _norm(old)


# ── the list receipt follows the turn (DT05 picture C: «Add bread …» → «Lagt til på handlelisten: bread») ─────────────
# Why the German user got German and the English one Norwegian: the executor read the USER's setting (the German test
# user has «de»; the English one has none → the house's nb), never the turn's.

@pytest.fixture
def lists(tmp_path, monkeypatch):
    monkeypatch.setattr(lister, "_KARE_PATH", tmp_path / "kare_huske.json")
    monkeypatch.setattr(lister, "_SHOPPING_PATH", tmp_path / "handle.json")
    monkeypatch.setattr(lister, "_reminder_path", lambda uid: tmp_path / f"huske_{uid}.json")
    monkeypatch.setattr(lister, "_get_settings", lambda: {"kare_reminders": {}})
    monkeypatch.setattr(turn_lang, "get_lang", lambda uid="global": "nb")  # the user has no own language: the house's
    return lister


@pytest.mark.parametrize("lang,item", [("en", "bread"), ("de", "Brot")])
def test_shopping_receipt_follows_the_turn_language(lists, lang, item):
    out = asyncio.run(executor.execute_tool(
        "note", {"_user_id": "user_x", "_lang": lang, "list_name": "handle", "action": "add", "text": item}))
    assert out.startswith(i18n.t("list_added", lang, text=item, amount="", id="")[:12]), out
    assert i18n.t("list_added", "nb", text=item, amount="", id="")[:12] not in out


def test_shopping_receipt_without_a_turn_language_is_the_users(lists):
    out = asyncio.run(executor.execute_tool(
        "note", {"_user_id": "user_x", "list_name": "handle", "action": "add", "text": "brød"}))
    assert out.startswith(i18n.t("list_added", "nb", text="brød", amount="", id="")[:12]), out


def test_the_turn_language_never_reaches_tool_calls_log(lists, monkeypatch):
    logged = []
    # the real executor and tool_calls.log writer run; only the file write is captured
    monkeypatch.setattr("kaare_core.log_buffer.write", lambda path, rec: logged.append((str(path), dict(rec))))
    asyncio.run(executor.execute_tool(
        "note", {"_user_id": "user_x", "_lang": "en", "_rid": "rid-x", "list_name": "handle", "action": "add",
                 "text": "bread"}))
    tool_lines = [rec for path, rec in logged if path.endswith("tool_calls.log")]
    assert tool_lines, "no tool_calls.log line written"
    assert all("_lang" not in str(rec) for rec in tool_lines)
