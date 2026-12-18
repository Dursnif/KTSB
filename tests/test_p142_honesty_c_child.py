"""P142 / R-LÆR-30 honesty (c) — «fix» (owner 2026-12-11 ~13:35: «ja til dem tre små pakker»). DT05-s01: a child got a
confident wrong date fact from the model's own memory; the child role told the model «short, simple, clear» and nothing
about uncertainty. The child block now also says that «I'm not sure» is allowed, and that the local wiki is a snapshot
that may be out of date — said when it matters. NO year (the model does not know the dump's date — that comes later,
read from the dump itself) and no example question/answer (R-MODELL-11). One prompt change (R-MODELL-22).
Through `_build_role_age_block` — the function the system prompt is built with.
"""

import re

import pytest

from adapters import llm_adapter as la

NOT_SURE = {"nb": "jeg er ikke sikker", "en": "i'm not sure", "de": "ich bin mir nicht sicher"}
SNAPSHOT = {"nb": ("wiki", "øyeblikksbilde", "utdatert"), "en": ("wiki", "snapshot", "out of date"),
            "de": ("wiki", "momentaufnahme", "veraltet")}
KEPT = {"nb": "Svar bør ikke være lengre enn 3–4 setninger.", "en": "Replies should be no longer than 3–4 sentences.",
        "de": "Antworten sollten nicht länger als 3–4 Sätze sein."}


@pytest.mark.parametrize("lang", ["nb", "en", "de"])
def test_the_child_block_allows_uncertainty_and_names_the_wiki_as_a_dated_snapshot(lang):
    block = la._build_role_age_block("child", lang)
    low = block.lower()
    assert NOT_SURE[lang] in low
    assert all(w in low for w in SNAPSHOT[lang])
    assert KEPT[lang] in block  # the rest of the block stands


@pytest.mark.parametrize("lang", ["nb", "en", "de"])
def test_no_year_and_no_example_in_the_child_block(lang):
    block = la._build_role_age_block("child", lang)
    assert not re.search(r"\b(19|20)\d\d\b", block)  # the model does not know the wiki's date — no year to copy
    assert "?" not in block  # no example question for the model to imitate


def test_only_the_child_block_changes():
    assert la._build_role_age_block("adult", "nb") == ""
    assert "ikke sikker" not in la._build_role_age_block("teen", "nb").lower()
