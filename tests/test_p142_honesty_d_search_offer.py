"""P142 honesty (d) part 1 — «fix» (owner 13.12, via the main session: «Kåre skal tilby treningskunskap, men på den ærlige
måten som i dag.. at det er treningsdata.. så skal kåre sammtidig spørre bruker om bruker ønsker at Kåre skal verifisere det
med med søk»). A code-built system-prompt part `search_offer`: only for a user whose role has `web_search` (the child has
only the local wiki and cannot verify on the web — (c) stands alone there); in the turn's language; no example (R-MODELL-11),
says what does not count (no offer after a search); byte-stable per role and language so the prefix cache holds between turns.
"""

import pytest

from adapters import llm_adapter as la
from kaare_core.tools.i18n import t

WEB = [{"type": "function", "function": {"name": "web_search", "parameters": {}}}]
WIKI_ONLY = [{"type": "function", "function": {"name": "library", "parameters": {"properties": {"action": {
    "enum": ["search", "fetch_article", "fetch_table", "fetch_url", "law"]}}}}}]
WITH_ONLINE = [{"type": "function", "function": {"name": "library", "parameters": {"properties": {"action": {
    "enum": ["search", "online"]}}}}}]


@pytest.fixture
def tools(monkeypatch):
    box = {"role": "adult", "tools": WEB}
    monkeypatch.setattr(la, "_get_user_role", lambda _u: box["role"])
    monkeypatch.setattr(la, "_tools_for_role", lambda role, uid: box["tools"])
    return box


@pytest.mark.parametrize("lang", ["nb", "en", "de"])
def test_a_role_with_web_search_gets_the_offer_in_its_language(tools, lang):
    block = la._search_offer_block("u1", lang)
    assert block == t("llm_search_offer", lang) and block != "llm_search_offer"


def test_no_web_search_means_no_offer(tools):
    tools["tools"] = WIKI_ONLY            # the child: the local wiki only
    assert la._search_offer_block("kid", "nb") == ""
    tools["tools"] = WITH_ONLINE          # «online» asks a cloud model — no source, not a search
    assert la._search_offer_block("u1", "nb") == ""
    tools["tools"] = []
    assert la._search_offer_block("u1", "nb") == ""


@pytest.mark.parametrize("lang", ["nb", "en", "de"])
def test_the_text_has_no_example_no_year_and_says_what_does_not_count(lang):
    text = t("llm_search_offer", lang)
    assert "«" not in text and '"' not in text and "e.g." not in text and "f.eks" not in text  # no quoted example phrase
    assert not any(ch.isdigit() for ch in text)
    words = {"nb": ("trening", "søk", "samme svar"), "en": ("training", "search", "same answer"),
             "de": ("training", "such", "derselben antwort")}[lang]
    assert all(w in text.lower() for w in words)


def test_the_block_is_byte_stable_between_turns(tools):
    a = la._search_offer_block("u1", "en")
    b = la._search_offer_block("u1", "en")
    assert a == b and a.encode() == b.encode()


@pytest.fixture
def stranger_off(monkeypatch):
    monkeypatch.setattr(la, "get_lang", lambda *a: "nb")
    monkeypatch.setattr(la, "get_user_lang_override", lambda *a: None)
    monkeypatch.setattr(la, "is_stranger", lambda *a: False)


def test_it_is_a_named_part_of_the_system_prompt_and_follows_the_turns_language(tools, stranger_off, monkeypatch):
    monkeypatch.setattr(la, "_build_situational_context", lambda *a: "")
    nb = la._build_system("", user_id="u1", include_time=False)
    en = la._build_system("", user_id="u1", include_time=False, reply_lang="en")
    assert t("llm_search_offer", "nb") in nb and t("llm_search_offer", "en") in en
    assert t("llm_search_offer", "nb") not in en
    assert nb == la._build_system("", user_id="u1", include_time=False)  # two builds, the same bytes
    tools["role"], tools["tools"] = "child", WIKI_ONLY
    kid = la._build_system("", user_id="kid", include_time=False)
    assert t("llm_search_offer", "nb") not in kid


@pytest.mark.skipif(not hasattr(la, "_GLOBAL_FIRST_ORDER"),
                    reason="no global-first prompt order in this build (P174, January) — the part's place is checked there")
def test_the_part_has_a_place_in_the_global_first_order():
    assert "search_offer" in la._GLOBAL_FIRST_ORDER
    assert la._GLOBAL_FIRST_ORDER.index("search_offer") == la._GLOBAL_FIRST_ORDER.index("role") + 1
