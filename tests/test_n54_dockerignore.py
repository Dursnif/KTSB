"""N54 A1: a locally built image must never bake in secrets.

`Dockerfile` does `COPY . .`, so `.dockerignore` is the only thing between a live install directory and the image.
The GUI change history (`configs/.history/`, with pre-migrate snapshots of every `.env` and `settings.yaml`) and any
`.env` below `configs/` must stay out. Matching follows Docker's rules (Go filepath.Match + `**`, root-relative,
a match on a directory excludes everything below it).
"""

import re
from pathlib import Path

import pytest

DOCKERIGNORE = Path(__file__).resolve().parent.parent / ".dockerignore"


def _to_regex(pattern: str) -> re.Pattern:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
            if i < len(pattern) and pattern[i] == "/":
                i += 1
                out += "/?" if out.endswith(".*") else "/"
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out)


def _rules() -> list[tuple[bool, re.Pattern]]:
    rules = []
    for raw in DOCKERIGNORE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        line = line.lstrip("!").strip("/")
        rules.append((negate, _to_regex(line)))
    return rules


def _excluded(path: str) -> bool:
    parts = path.split("/")
    prefixes = ["/".join(parts[: n + 1]) for n in range(len(parts))]
    excluded = False
    for negate, rx in _rules():
        if any(rx.fullmatch(p) for p in prefixes):
            excluded = not negate
    return excluded


@pytest.mark.parametrize("path", [
    "configs/.history/settings.yaml/20261124T101010.yaml",
    "configs/.history/_snapshots/pre-migrate-v12/ha_token.env",
    "configs/.history/_snapshots/pre-migrate-v12/settings.yaml",
    "configs/llm_keys.env",
    "configs/sub/extra.env",
])
def test_secret_paths_are_excluded(path):
    assert _excluded(path), f"{path} would be copied into a locally built image"


@pytest.mark.parametrize("path", ["configs/llm.yaml", "configs_default/settings.yaml", "kaare_core/cors.py"])
def test_product_files_stay_in(path):
    assert not _excluded(path)
