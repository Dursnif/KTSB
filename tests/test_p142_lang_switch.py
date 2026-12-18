"""P142 language switch — «fix» (owner 2026-12-11 ~14:15 «ja», BUG-log 2026-10-06 + 2026-12-11). With a history in one
language and a message in another, Kåre answered in the history's language (DT03 2.17; DT05-s01 `dt05en` first turn; the
house's `testengelsk`, 6 of 6 Norwegian — every turn on the chat path, `source: gui`). Now:
- code reads the language of THIS message (function words nb/en/de, R-KJERNE-30 — code matches, no model); short or unsure
  → nothing;
- X = that language, else the user's own language, else the house's (`kare_language`, any of the GUI languages);
- one code-built line «reply to this message in X» right before the message, in the same note as the time (P105 6b);
- the same X decides the core, the behaviour text and the language block of that turn's system prompt (when known).
"""

import ast
import inspect
from pathlib import Path

import pytest

from adapters import llm_adapter as la
from kaare_core import turn_lang
from kaare_core.routers import router_generate as rg
from kaare_core.tools import i18n

# ── code reads the message's language ─────────────────────────────────────


@pytest.mark.parametrize("text,lang", [
    ("What time is it now?", "en"),
    ("Please add eggs to the shopping list and tell me what is on it.", "en"),
    ("Hva er klokka nå, og hva står på handlelista mi?", "nb"),
    ("Kan du skru av lyset på kjøkkenet?", "nb"),
    ("Wie spät ist es jetzt und was steht auf meiner Liste?", "de"),
    ("Kannst du bitte das Licht ausschalten?", "de"),
])
def test_code_reads_the_language_of_the_message(text, lang):
    assert i18n.message_lang(text) == lang


@pytest.mark.parametrize("text", ["Rome?", "ok", "Takk!", "", "   ", "12:30", "Spotify"])
def test_short_or_unsure_gives_nothing(text):
    assert i18n.message_lang(text) is None


# ── X: the message, else the user, else the house ─────────────────────────


def test_the_message_wins_over_user_and_house(monkeypatch):
    # DT05-s02: the language is resolved in turn_lang
    monkeypatch.setattr(turn_lang, "get_user_lang_override", lambda uid: "de")
    assert rg._reply_lang("u1", "What time is it now?") == "en"


def test_unsure_message_falls_back_to_the_users_language_then_none(monkeypatch):
    # DT05-s02: the language is resolved in turn_lang
    monkeypatch.setattr(turn_lang, "get_user_lang_override", lambda uid: "de")
    assert rg._reply_lang("u1", "Rome?") == "de"
    monkeypatch.setattr(turn_lang, "get_user_lang_override", lambda uid: None)
    assert rg._reply_lang("u1", "Rome?") is None  # None = the house's language, as today


# ── the line before the message ───────────────────────────────────────────


@pytest.mark.parametrize("code,word", [("nb", "norsk"), ("en", "English"), ("de", "Deutsch")])
def test_the_line_names_the_language_in_that_language(code, word):
    line = la.reply_language_line(code)
    assert word in line and "?" not in line


def test_the_line_for_another_gui_language_uses_its_own_sentence():
    assert la.reply_language_line("sv") == la._KARE_LANGUAGE_MAP["sv"]


def test_no_language_known_means_the_houses(monkeypatch):
    monkeypatch.setattr(la, "get_speech_lang", lambda *a: "en")
    assert la.reply_language_line(None) == la.reply_language_line("en")


def test_the_turn_note_carries_the_line_after_the_time():
    note = rg._turn_note("nb", "en", None, 0)
    lines = note.splitlines()
    assert la.reply_language_line("en") == lines[-1]
    assert la.time_block("nb").splitlines()[0] in note


# ── the system prompt of that turn follows X ──────────────────────────────


@pytest.fixture
def house_nb(monkeypatch):
    monkeypatch.setattr(la, "get_lang", lambda *a: "nb")
    monkeypatch.setattr(la, "get_user_lang_override", lambda *a: None)
    monkeypatch.setattr(la, "_PERSONALITY_MODE", "komplett")
    monkeypatch.setattr(la, "_PERSONALITY_CORE", la._PERSONALITY_CORES["nb"])
    monkeypatch.setattr(la, "_LANGUAGE_BLOKK", la._kare_lang_instruction("nb"))
    monkeypatch.setattr(la, "is_stranger", lambda *a: True)  # no household parts — only what the language decides


def test_reply_lang_puts_core_behaviour_and_language_block_in_that_language(house_nb):
    en = la._build_system("", user_id="u1", include_time=False, reply_lang="en")
    assert la._PERSONALITY_CORES["en"].strip()[:60] in en
    assert la._get_personality_variant("standard", "en").strip()[:60] in en
    assert la._KARE_LANGUAGE_MAP["en"] in en
    assert la._KARE_LANGUAGE_MAP["nb"] not in en


def test_without_reply_lang_the_prompt_is_as_today(house_nb):
    nb = la._build_system("", user_id="u1", include_time=False)
    assert nb == la._build_system("", user_id="u1", include_time=False, reply_lang=None)
    assert la._PERSONALITY_CORES["nb"].strip()[:60] in nb and la._KARE_LANGUAGE_MAP["nb"] in nb


def test_every_chat_call_hands_the_turns_language_on():
    """Every ask_llm_with_tools call in the chat turn passes reply_lang (a structural check — the turn itself needs the
    whole house to run; the parts it is built from are tested above)."""
    tree = ast.parse(Path(rg.__file__).read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "ask_llm_with_tools"]
    assert len(calls) >= 3
    assert all(any(k.arg == "reply_lang" for k in c.keywords) for c in calls)


def test_ask_llm_with_tools_accepts_reply_lang():
    assert "reply_lang" in inspect.signature(la.ask_llm_with_tools).parameters
