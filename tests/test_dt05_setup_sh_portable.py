"""DT05 (README check s07): setup.sh must run on macOS — its /bin/bash is 3.2 (no `${var,,}` / `${var^^}`, no
`declare -A`/`mapfile`) and its sed is BSD (`sed -i` without a suffix takes the script as the suffix and fails).
Reads the script only. scripts/setup_permissions.sh is Linux/systemd-only and is not checked here."""

import re
from pathlib import Path

SETUP = (Path(__file__).resolve().parent.parent / "setup.sh").read_text(encoding="utf-8")
CODE = "\n".join(ln for ln in SETUP.splitlines() if not ln.lstrip().startswith("#"))


def test_no_bash4_only_syntax():
    for pat in (r"\$\{[A-Za-z_][A-Za-z_0-9]*,,\}", r"\$\{[A-Za-z_][A-Za-z_0-9]*\^\^\}", r"\bdeclare -A\b",
                r"\bmapfile\b", r"\breadarray\b", r"&>>"):
        assert not re.search(pat, CODE), pat


def test_no_in_place_sed():
    assert not re.search(r"\bsed\s+-i\b", CODE), "sed -i differs between GNU and BSD — write to a temp file"


def test_the_yes_answers_still_count_in_any_case():
    # the lowercase comparison is still there, done with tr
    assert "tr '[:upper:]' '[:lower:]'" in CODE
