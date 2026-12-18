"""P120-u01 E6 (DT05), GUI side: the unseen-source choice is explained in nb/en/de without jargon, shown only where
KTSB has met such a connection, and an upgraded install's admin gets one closable Dashboard card (same style as the
onboarding banner). Reads the source files only — a source check, it renders nothing."""

import json
from pathlib import Path

import pytest

FE = Path(__file__).resolve().parent.parent / "frontend" / "src"


@pytest.mark.parametrize("lang", ["nb", "en", "de"])
def test_the_texts_exist_in_every_language_without_jargon(lang):
    d = json.loads((FE / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
    card = d["settings"]["generelt"]["network_unseen"]
    dash = d["dashboard"]["net_unseen"]
    assert set(card) == {"title", "description", "label", "hint", "not_home", "home"}
    assert set(dash) == {"title", "body", "choose", "close"}
    words = " ".join([*card.values(), *dash.values()])
    for jargon in ("NAT", "gateway", "IP", "subnet", "X-Forwarded", "172."):
        assert jargon not in words, jargon


def test_the_choice_is_shown_only_where_kt_sb_met_an_unseen_connection():
    tab = (FE / "pages" / "admin" / "settings" / "TabGenerelt.tsx").read_text(encoding="utf-8")
    assert "{unseenSeen && (" in tab and "network_unseen.title" in tab
    i, j = tab.index("{unseenSeen && ("), tab.index("<ExpertOnly>")
    assert i < j  # outside Expert: a normal admin must see it


def test_the_dashboard_card_only_for_an_upgraded_install_until_closed_or_chosen():
    dash = (FE / "pages" / "admin" / "Dashboard.tsx").read_text(encoding="utf-8")
    assert 'n.unseen_seen && n.unseen_sources === "home" && !n.unseen_ack' in dash
    assert "apiPutNetwork({ unseen_ack: true })" in dash
