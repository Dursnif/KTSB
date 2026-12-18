"""P142 honesty (d) part 2 (owner 13.12 ~16:30 «1-4 JA», point 4): the example sentences are gone from Kåre's standard
personality text (nb/en/de) — leading examples get copied word for word (R-MODELL-11); the rule to say it is training
knowledge and may have changed stays. The offer to search now comes from the code-built `search_offer` part (part 1), and
only for a role that can search."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "configs_default" / "personalities"
RULE = {"": "kommer fra min treningskunnskap og kan ha endret seg",
        "_en": "comes from my training knowledge and may have changed",
        "_de": "aus meinem Trainingswissen stammt und sich geändert haben könnte"}
GONE = {"": ("Formelen er enkel", "IMDb", "slår opp live"),
        "_en": ("The formula is simple", "IMDb", "look it up live"),
        "_de": ("Die Formel ist einfach", "IMDb", "live nachschlagen")}


@pytest.mark.parametrize("suf", ["", "_en", "_de"])
def test_the_examples_are_gone_and_the_rule_stays(suf):
    text = (ROOT / f"standard{suf}.md").read_text(encoding="utf-8")
    assert RULE[suf] in text
    assert not any(g in text for g in GONE[suf])
    start = text.index(RULE[suf])
    section = text[start:text.index("\n---", start)]  # the training-knowledge section, up to the next divider
    assert "❌" not in section and "✅" not in section
