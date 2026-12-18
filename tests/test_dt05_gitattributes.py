"""DT05 fix (dt05_fix_gitattributes; proven on a Windows pc 2026-12-10 by DT05-s01): with git's default on Windows
(`core.autocrlf=true`) a clone gets CRLF line ends in the shell scripts — `docker/searxng/ktsb_secret.sh` then fails in the
container («set: line 5: illegal option -») and SearXNG restarts forever (web search dead). `.gitattributes` at the root
(the home of every repo-wide git rule, like `.gitignore` — R-REL-24) keeps LF for every shell script and every Dockerfile,
on every checkout (R-KJERNE-01: unchanged for a stranger on Windows). Dockerfiles: a cheap insurance (a `\\` line
continuation before CRLF in a RUN line is not something to find out on a stranger's machine) — said.
"""

from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {"venv", ".venv", "node_modules", "__pycache__", "backups", "state", "logs", "data", "runtime", "local",
        "firmware", ".git", "frontend"}


def _lf_patterns() -> list[str]:
    path = ROOT / ".gitattributes"
    assert path.exists(), ".gitattributes is missing at the repo root"
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split("#", 1)[0].split()
        if len(parts) >= 2 and "eol=lf" in parts[1:] and "text" in parts[1:]:
            out.append(parts[0])
    return out


def _covered(rel: str, patterns: list[str]) -> bool:
    name = rel.rsplit("/", 1)[-1]
    # git: a pattern without a slash matches the name at any depth; with a slash, the path from the root
    return any(fnmatch(rel, p.lstrip("/")) if "/" in p else fnmatch(name, p) for p in patterns)


def _files(pred) -> list[str]:
    out = []
    for p in ROOT.rglob("*"):
        rel = p.relative_to(ROOT).as_posix()
        if p.is_file() and not (set(rel.split("/")) & SKIP) and pred(p):
            out.append(rel)
    return sorted(out)


def test_every_shell_script_keeps_lf_on_every_checkout():
    patterns = _lf_patterns()
    scripts = _files(lambda p: p.suffix == ".sh")
    assert "docker/searxng/ktsb_secret.sh" in scripts and "scripts/docker_entrypoint.sh" in scripts
    assert [s for s in scripts if not _covered(s, patterns)] == []


def test_every_dockerfile_keeps_lf():
    patterns = _lf_patterns()
    dockerfiles = _files(lambda p: p.name.startswith("Dockerfile"))
    assert dockerfiles and [d for d in dockerfiles if not _covered(d, patterns)] == []


def test_nothing_else_is_forced():
    """Only line ends for what a Linux shell / Docker reads — no `* text=auto` that would renormalise the whole repo."""
    lines = [ln.split("#", 1)[0].strip() for ln in (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()]
    assert sorted(ln for ln in lines if ln) == ["*.sh text eol=lf", "Dockerfile* text eol=lf"]
