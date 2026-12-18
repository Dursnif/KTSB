"""P153-s06 (with the per-node sudo fix, DT05-s02 text): Forklaringer → Verktøy → SSH «Tillat sudo» says what the switch now
does — OFF means no sudo on the node even if its list has commands, and only whole listed commands run (no extra
arguments). The text may only ship together with that fix (one change: switch + exact match)."""

import json
from pathlib import Path

import pytest

LOC = Path(__file__).resolve().parents[1] / "frontend/src/locales"
MUST = {
    "nb": ("Er bryteren AV, kjøres ingen sudo på noden", "ingen ekstra argumenter"),
    "en": ("With the switch OFF no sudo runs on the node", "no extra arguments"),
    "de": ("Ist der Schalter AUS, läuft kein sudo auf dem Knoten", "keine zusätzlichen Argumente"),
}


@pytest.mark.parametrize("lang", sorted(MUST))
def test_item_2_says_what_the_switch_does(lang):
    text = json.loads((LOC / f"{lang}.json").read_text(encoding="utf-8"))["forklaringer"]["verktoy_ssh"]["item_2"]
    for phrase in MUST[lang]:
        assert phrase in text, f"{lang}: {phrase!r}"
