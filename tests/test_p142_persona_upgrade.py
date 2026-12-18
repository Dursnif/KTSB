"""P142 honesty (d), for those who upgrade (owner decision 2026-12-13: «oppdaterer personlighetsteksten for dem som
oppgraderer.. ja»).

(d) changed the persona templates (`configs_default/personalities/standard{,_en,_de}.md`), but Kåre reads
`configs/personalities/`, and a missing-file copy never overwrites. The config migration already refreshes a file that is
byte-equal (line endings aside) to a version KTSB shipped earlier (`config_shipped_versions.json`, step 2b — no new
numbered step): so the v1.11.1 persona templates are listed there. An upgraded install whose persona is still the v1.11.1
template gets the new text; a persona the user edited never matches and is never touched; a persona that already is the
new template is left alone (the house). One line per refreshed file in the migration report. Placeholders only; tmp dirs.
"""

import json
import shutil
from pathlib import Path

import pytest

from kaare_core import config_migrations as cm

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = ROOT / "configs_default"
# sha256 (CRLF → LF) of the persona templates shipped in v1.11.1 (= the house's own files before 13.12)
V1_11_1 = {
    "personalities/standard.md":
        "8ca037cc38faf6375766bc30f10d8a53a43500d458c972982be554d029cfeabe",
    "personalities/standard_en.md":
        "acd756ea27c7b06cbefccccf1a78c98f2fd832f57f82b219f59baa904a8bd039",
    "personalities/standard_de.md":
        "c51fd1e3525a0ab6aa3a7b1bde35ef409abeccedc241407b4b0bd8f33f2d4fe9",
}
PERSONAS = sorted(V1_11_1)


def test_the_v1_11_1_persona_templates_are_listed_as_shipped_versions():
    versions = json.loads(cm.SHIPPED_VERSIONS_FILE.read_text(encoding="utf-8"))["versions"]
    for rel, old in V1_11_1.items():
        assert old in versions.get(rel, []), rel


def test_the_current_persona_templates_are_not_listed():
    versions = json.loads(cm.SHIPPED_VERSIONS_FILE.read_text(encoding="utf-8"))["versions"]
    for rel in PERSONAS:
        assert cm._norm_hash((DEFAULTS / rel).read_bytes()) not in versions.get(rel, []), rel


@pytest.fixture
def install(tmp_path, monkeypatch):
    d = tmp_path / "defaults"
    shutil.copytree(DEFAULTS, d)
    c = tmp_path / "configs"
    c.mkdir()
    shipped = tmp_path / "shipped.json"
    old = {rel: f"Gammel mal for {rel} (v1.11.1-plassholder).\n" for rel in PERSONAS}
    shipped.write_text(json.dumps({"versions": {rel: [cm._norm_hash(t.encode())] for rel, t in old.items()}}))
    monkeypatch.setattr(cm, "SHIPPED_VERSIONS_FILE", shipped)
    cm.run(c, d)  # a fresh install
    (c / ".config_version").write_text("steps: 0\ntemplates: ''\n")  # as after an upgrade: the templates changed
    return c, d, old


def test_an_untouched_old_persona_gets_the_new_text_with_one_line_each(install):
    c, d, old = install
    for rel, text in old.items():
        (c / rel).write_text(text, encoding="utf-8")
    rep = cm.run(c, d)
    for rel in PERSONAS:
        assert (c / rel).read_bytes() == (d / rel).read_bytes(), rel
        assert sum(rel in ch and ch.startswith("refresh ") for ch in rep.changes) == 1, rep.changes


def test_an_edited_persona_is_never_touched(install):
    c, d, old = install
    for rel, text in old.items():
        (c / rel).write_text(text + "Min egen linje.\n", encoding="utf-8")
    rep = cm.run(c, d)
    for rel, text in old.items():
        assert (c / rel).read_text(encoding="utf-8") == text + "Min egen linje.\n", rel
    assert not any(ch.startswith("refresh personalities/") for ch in rep.changes)


def test_a_persona_that_already_is_the_new_text_is_left_alone(install):
    c, d, _old = install
    before = {rel: (c / rel).read_bytes() for rel in PERSONAS}
    assert all(before[rel] == (d / rel).read_bytes() for rel in PERSONAS)  # the house: already the new template
    rep = cm.run(c, d)
    assert {rel: (c / rel).read_bytes() for rel in PERSONAS} == before
    assert not any(ch.startswith("refresh personalities/") for ch in rep.changes)
