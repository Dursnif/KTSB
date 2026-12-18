"""P142 / R-LÆR-30 honesty (a) — «fix» (owner 2026-12-11 ~13:35: «ja til dem tre små pakker»). DT05-s01: after the library
gave nothing, the model answered a child from its own memory with a confident wrong date fact. Every library result that
carries NO source (nothing found, not verifiable, unavailable, switched off) now ends with one short reminder: answering
from own knowledge covers the WHOLE claim — numbers, dates and names too — say it is from training, may be out of date,
and how sure (the core's four words). Marking only part does not count (R-MODELL-11: say what does not count, no
example). A result WITH sources gets no reminder; an input error (empty query) is not a «no source» result.
"""

import asyncio
import re

import pytest

from kaare_core.tools import executor_library as lib
from kaare_core.tools.i18n import t

LANGS = ["nb", "en", "de"]
WHOLE = {"nb": ("tall", "datoer", "navn"), "en": ("numbers", "dates", "names"), "de": ("zahlen", "daten", "namen")}
FOUR = {"nb": ("høyst sannsynlig", "sannsynlig", "usikkert", "lite sannsynlig"),
        "en": ("highly likely", "likely", "uncertain", "unlikely"),
        "de": ("höchst wahrscheinlich", "wahrscheinlich", "unsicher", "unwahrscheinlich")}
TRAINING = {"nb": "trening", "en": "training", "de": "training"}
OUTDATED = {"nb": "utdatert", "en": "out of date", "de": "veraltet"}
PART = {"nb": "bare deler", "en": "only part", "de": "nur einen teil"}


def note(lang):
    return t("lib_own_knowledge_note", lang)


def _set_lib_cfg(monkeypatch, cfg):
    """The library's own config: read per call in January (`_lib_cfg()`, P153-s01 A5), a module-level dict in a build
    without that (December, v1.11.1) — set it in the shape the build has, so the same behaviour is checked in both."""
    monkeypatch.setattr(lib, "_lib_cfg", (lambda: cfg) if callable(lib._lib_cfg) else cfg)


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize("lang", LANGS)
def test_the_note_covers_the_whole_claim_and_says_what_does_not_count(lang):
    low = note(lang).lower()
    assert low and low != "lib_own_knowledge_note"
    assert all(w in low for w in WHOLE[lang])
    assert all(w in low for w in FOUR[lang])
    assert TRAINING[lang] in low and OUTDATED[lang] in low and PART[lang] in low
    assert not re.search(r"\b(19|20)\d\d\b", low) and "?" not in low  # no year, no example question


@pytest.mark.parametrize("lang", LANGS)
def test_sources_without_the_answer_end_with_the_note(lang):
    out = lib._render_grounded({"not_found": True, "claims": []}, lang)
    assert out.startswith(t("lib_grounded_not_found", lang))
    assert out.endswith(note(lang))


@pytest.mark.parametrize("lang", LANGS)
def test_no_wiki_selected_ends_with_the_note(monkeypatch, lang):
    monkeypatch.setattr(lib, "is_agent_tool_enabled", lambda *a, **k: False)
    out = run(lib._ask_library_wiki("q", lang))
    assert t("lib_grounded_not_found", lang) in out and out.endswith(note(lang))


@pytest.mark.parametrize("lang", LANGS)
def test_the_library_empty_unavailable_or_off_ends_with_the_note(monkeypatch, lang):
    _set_lib_cfg(monkeypatch, {"enabled": True})
    monkeypatch.setattr(lib, "_selected_wikis", lambda a, lg: (None, ""))

    async def empty(*a, **k):
        return ""

    async def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(lib, "_ask_library_wiki", empty)
    assert run(lib._ask_library("q", {}, lang)).endswith(note(lang))
    monkeypatch.setattr(lib, "_ask_library_wiki", boom)
    assert run(lib._ask_library("q", {}, lang)).endswith(note(lang))
    _set_lib_cfg(monkeypatch, {"enabled": False})
    out = run(lib._ask_library("q", {}, lang))
    assert out.startswith(t("lib_library_disabled", lang)) and out.endswith(note(lang))


@pytest.mark.parametrize("lang", LANGS)
def test_online_off_failing_or_empty_ends_with_the_note(monkeypatch, lang):
    monkeypatch.setattr(lib, "_llm_cfg", lambda role: {"enabled": False})
    assert run(lib._ask_library_online("q", {}, lang)).endswith(note(lang))
    monkeypatch.setattr(lib, "_llm_cfg", lambda role: {"enabled": True})
    monkeypatch.setattr(lib, "_library_system", lambda lang: "s")
    monkeypatch.setattr(lib, "spawn", lambda c: c.close())

    async def no(prompt):
        return {"ok": False}

    async def boom(prompt):
        raise RuntimeError("down")

    monkeypatch.setattr(lib, "ask_llm_cloud", no)
    out = run(lib._ask_library_online("q", {}, lang))
    assert out.startswith(t("lib_online_no_answer", lang)) and out.endswith(note(lang))
    monkeypatch.setattr(lib, "ask_llm_cloud", boom)
    assert run(lib._ask_library_online("q", {}, lang)).endswith(note(lang))


@pytest.mark.parametrize("lang", LANGS)
def test_no_web_sources_and_unverifiable_answers_end_with_the_note(monkeypatch, lang):
    assert run(lib.synthesize_web_results("q", [], lang)).endswith(note(lang))

    async def broken(messages, fmt=None):
        return {"error": "down"}

    monkeypatch.setattr(lib, "_library_chat", broken)
    assert run(lib._grounded_answer("s", "src", "u", lang)).endswith(note(lang))


def test_an_answer_with_sources_and_an_input_error_get_no_note(monkeypatch):
    _set_lib_cfg(monkeypatch, {"enabled": True})
    monkeypatch.setattr(lib, "_selected_wikis", lambda a, lg: (None, ""))
    monkeypatch.setattr(lib, "spawn", lambda c: c.close())

    async def found(*a, **k):
        return "Svar fra kilden [1]."

    monkeypatch.setattr(lib, "_ask_library_wiki", found)
    assert run(lib._ask_library("q", {}, "nb")) == "Svar fra kilden [1]."
    assert note("nb") not in run(lib._ask_library("  ", {}, "nb"))
