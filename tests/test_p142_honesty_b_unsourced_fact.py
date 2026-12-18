"""P142 / R-LÆR-30 honesty (b) — «fix» (owner 2026-12-11 ~13:35: «ja til dem tre små pakker»). DT05-s01: «Nobel 2025 = Han
Kang» reached a child from the model's memory; nothing in the chat profile looked for a fact without a source. New shadow
detector `unsourced_fact` (P142 D4, R-KJERNE-28) in the existing module (R-KJERNE-27): a year / percent / decimal / number
with a unit / name (nb, en) stated as fact, in a turn where NO tool gave a source, and with no uncertainty mark in that
sentence or before it. «A source» = a call that RAN and whose result is not the library's no-source result (P142 a's
note, recognised by code). The log carries counts per kind, never the answer's text.
"""

import datetime

import pytest

from kaare_core import model_enforcement as me
from kaare_core.model_enforcement import CALL_RAN, CALL_REFUSED, MODE_SHADOW, ModelEnforcer
from kaare_core.tools.i18n import t


@pytest.fixture(autouse=True)
def _no_log(monkeypatch):
    monkeypatch.setattr(me, "_log_enforcement", lambda *a, **k: None)


def det():
    return me.UnsourcedFactDetector()


def hit(text, calls=(), user_text="hvem vant?", lang="nb"):
    d = det()
    return d, d.matches(text_out=text, used_tools=[], meta={"calls": list(calls), "user_text": user_text}, lang=lang)


def call(tool="library", status=CALL_RAN, no_source=False):
    return me.CallRecord(tool=tool, action="", list_name="", status=status, no_source=no_source)


# ── the DT05 case and its siblings fire ────────────────────────────────────


@pytest.mark.parametrize("text,lang", [
    ("Aus meinem Wissen: Den Nobelpreis für Literatur 2025 bekam Han Kang.", "de"),
    ("Fra det jeg vet, fikk Han Kang Nobelprisen i litteratur i 2025.", "nb"),
    ("From what I know, the rate was 2.0 % in September.", "en"),
    ("Mount Everest er 8849 meter høyt.", "nb"),
])
def test_a_fact_without_a_source_or_a_mark_fires(text, lang):
    d, fired = hit(text, lang=lang)
    assert fired
    assert d.matched_phrase and not any(w in d.matched_phrase for w in text.split() if len(w) > 3)  # kinds, never text


def test_the_library_ran_without_a_source_still_fires():
    _, fired = hit("Fra det jeg vet, fikk Han Kang Nobelprisen i 2025.", calls=[call(no_source=True)])
    assert fired


# ── what must NOT fire ─────────────────────────────────────────────────────


@pytest.mark.parametrize("text,lang", [
    ("Fra treningen min, og det kan være utdatert: trolig Han Kang i 2025, men jeg er usikker.", "nb"),
    ("This is from my training and may be out of date. It was probably 2.0 % in 2025.", "en"),
    ("Aus meinem Training, das kann veraltet sein: wahrscheinlich Han Kang, 2025.", "de"),
])
def test_a_marked_claim_does_not_fire(text, lang):
    assert not hit(text, lang=lang)[1]


def test_a_mark_in_another_language_counts():  # language bleed: all three are checked
    assert not hit("Wahrscheinlich war es 2025.", lang="nb")[1]


def test_a_turn_with_a_real_source_does_not_fire():
    assert not hit("Han Kang fikk Nobelprisen i 2024.", calls=[call()])[1]
    assert not hit("Lyset står på 80 %.", calls=[call(tool="ha_control")])[1]


def test_a_refused_call_is_no_source():
    assert hit("Han Kang fikk Nobelprisen i 2024.", calls=[call(status=CALL_REFUSED)])[1]


def test_numbers_the_user_said_this_year_dates_and_questions_do_not_fire():
    year = datetime.date.today().year
    assert not hit("Ja, 1984 er en bok av Orwell.", user_text="har du lest 1984?")[1]
    assert not hit(f"I {year} er det mye som skjer.")[1]
    assert not hit("Møtet er 11.12. klokka 14:05.")[1]
    assert not hit("Mener du 2025?")[1]
    assert not hit("Hei! Hva kan jeg hjelpe med?")[1]


def test_names_are_not_judged_in_german():  # every German noun is capitalised
    assert not hit("Das Wetter Heute ist schön.", lang="de")[1]


# ── the box: shadow, one more chat detector, honest correction text ─────────


def test_registered_in_chat_before_foreign_script_and_in_shadow():
    names = [d.name for d in me.default_detectors()]
    assert "unsourced_fact" in names and names[-1] == "foreign_script"
    enf = ModelEnforcer.for_profile("chat", "nb")
    d = next(x for x in enf._detectors if x.name == "unsourced_fact")
    assert enf.mode(d) == MODE_SHADOW


@pytest.mark.parametrize("lang", ["nb", "en", "de"])
def test_the_correction_asks_for_the_whole_claim_to_be_marked(lang):
    msg = det().correction_message(lang)
    assert msg and msg != "gen_correction_unsourced_fact"
    assert t("lib_own_knowledge_note", lang) != msg  # its own text, not the library note


def test_the_ledger_marks_a_library_result_without_a_source():
    enf = ModelEnforcer.for_profile("chat", "nb")
    enf.record_call("library", {}, CALL_RAN, "Kildene inneholder ikke svaret.\n" + t("lib_own_knowledge_note", "en"))
    enf.record_call("library", {}, CALL_RAN, "Svar fra kilden [1].")
    assert [c.no_source for c in enf.calls] == [True, False]


def test_shadow_never_changes_the_answer():
    enf = ModelEnforcer.for_profile("chat", "nb")
    assert enf.on_answer("Han Kang fikk Nobelprisen i 2025.", {"user_text": "hvem vant?"}) is None
