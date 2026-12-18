"""KTSB finds its files from ONE root (`kaare_core.paths.ktsb_root()`), never from a literal "/kaare".

A copy of the code (another clone, a test tree) read the live configs and wrote to the live logs, because the paths were
literals. Two checks: (1) the code is imported with another root (`KTSB_HOME`) in a child process that refuses every
connection and every write to the real install — no path it holds or opens may point there; (2) no product file holds a
path literal that starts with /kaare, except the files listed in PENDING.
"""

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Not converted yet. A file leaves this list when it is converted (the test fails if it stays after that).
PENDING: set[str] = set()
SCANNED = ("adapters", "kaare_core", "scripts", "semantic_embed", "services")
SKIPPED_DIRS = {"venv", "convert_venv", "node_modules", "__pycache__", "models", "ov_cache", "cache", "tests"}
LITERAL = re.compile(r"^/kaare(/\S*)?$")

CHILD = r'''
import importlib, json, os, sys
from pathlib import Path
real, mods, pending = Path(sys.argv[1]), sys.argv[2].split(","), tuple(filter(None, sys.argv[4].split(",")))
DATA = ("configs", "state", "logs", "runtime", "data", "argus_inbox")
FORBIDDEN = tuple(f"{r}/{d}" for r in {str(real), "/kaare"} for d in DATA)
touched = []

def hit(p):
    if not isinstance(p, (str, bytes, os.PathLike)):
        return False
    s = os.path.abspath(os.fsdecode(p).removeprefix("file:").split("?")[0])
    return any(s == f or s.startswith(f + "/") for f in FORBIDDEN)

def hook(event, args):
    if event in ("socket.connect", "socket.sendto"):
        raise ConnectionRefusedError("no network in this test")
    if event in ("open", "os.mkdir", "os.listdir", "os.scandir", "os.remove", "sqlite3.connect", "glob.glob") and hit(args[0]):
        f, files = sys._getframe(1), []
        while f:
            files.append(f.f_code.co_filename)
            f = f.f_back
        if not (pending and any(x.endswith(pending) for x in files)):  # opened by a file that is not converted yet
            touched.append(f"{event} {os.fsdecode(args[0])}")
        raise PermissionError(f"the real install was reached: {event} {args[0]}")

sys.addaudithook(hook)
failed = {}
for m in mods:
    try:
        importlib.import_module(m)
    except BaseException as e:
        failed[m] = f"{type(e).__name__}: {e}"[:900]

def walk(v, depth=0):
    if isinstance(v, (str, Path)):
        if hit(v) and str(v).startswith("/") and "\n" not in str(v):
            yield str(v)
    elif depth < 3 and isinstance(v, dict):
        for x in list(v.values()):
            yield from walk(x, depth + 1)
    elif depth < 3 and isinstance(v, (list, tuple, set, frozenset)):
        for x in list(v):
            yield from walk(x, depth + 1)

held = {}
for name, mod in list(sys.modules.items()):
    if name.split(".")[0] in ("kaare_core", "adapters") or name.startswith("kaare_"):
        for k, v in list(vars(mod).items()):
            if not k.startswith("__"):
                for p in walk(v):
                    held.setdefault(name, []).append(f"{k}={p}")
Path(sys.argv[3]).write_text(json.dumps({"touched": touched, "failed": failed, "held": held}))
os._exit(0)
'''


def _product_files():
    files = list(ROOT.glob("*.py"))
    for top in SCANNED:
        for dirpath, dirs, names in os.walk(ROOT / top):
            dirs[:] = [d for d in dirs if d not in SKIPPED_DIRS and not d.startswith(".")]
            files += [Path(dirpath) / n for n in names if n.endswith(".py")]
    return sorted(files)


def _path_literals(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
    return [
        n.lineno
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and LITERAL.match(n.value)
    ]


def _install(tmp_path: Path) -> Path:
    """A fresh install folder: the shipped templates as its configs, empty data folders."""
    home = tmp_path / "other_home"
    for d in ("configs", "configs_default"):
        shutil.copytree(ROOT / "configs_default", home / d)
    for d in ("state", "logs", "runtime", "argus_inbox"):
        (home / d).mkdir()
    return home


def _run(home: Path, mods: list[str], tmp_path: Path) -> dict:
    out = tmp_path / "child.json"
    inherited = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and Path(p) != ROOT]
    env = {**os.environ, "KTSB_HOME": str(home), "PYTHONPATH": os.pathsep.join([*inherited, str(ROOT)])}
    r = subprocess.run(
        [sys.executable, "-B", "-c", CHILD, str(ROOT), ",".join(mods), str(out), ",".join(sorted(PENDING))],
        cwd=home, env=env, capture_output=True, text=True, timeout=180, check=False,
    )
    assert out.exists(), r.stderr[-2000:]
    return json.loads(out.read_text())


def _converted_modules() -> list[str]:
    mods = []
    for f in _product_files():
        rel = f.relative_to(ROOT).as_posix()
        top = rel.split("/")[0]
        if rel in PENDING or not (top in ("kaare_core", "adapters") or ("/" not in rel and top.startswith("kaare_"))):
            continue
        if "ktsb_root" in f.read_text(encoding="utf-8"):
            mods.append(rel.removesuffix(".py").removesuffix("/__init__").replace("/", "."))
    return mods


CORE = ["kaare_core.config", "kaare_core.config_store", "kaare_core.storage.rawlog", "kaare_core.storage.budget",
        "kaare_core.receipts", "kaare_core.audit"]


def test_the_code_lives_in_the_root_it_is_given(tmp_path):
    res = _run(_install(tmp_path), sorted({*CORE, *_converted_modules()}), tmp_path)
    assert res["touched"] == []
    pending = {p.removesuffix(".py").replace("/", ".") for p in PENDING}
    assert {m: v for m, v in res["held"].items() if m not in pending} == {}
    # a package only the voice venv has (async_upnp_client) is no finding; a missing KTSB module is
    other_venv = re.compile(r"^ModuleNotFoundError: No module named '(?!kaare_|adapters)")
    assert {m: e for m, e in res["failed"].items() if not other_venv.match(e)} == {}


def test_a_path_built_inside_a_function_follows_the_root(tmp_path, monkeypatch):
    from kaare_core import config  # noqa: PLC0415

    (tmp_path / "logs").mkdir()
    monkeypatch.setenv("KTSB_HOME", str(tmp_path))
    config._report_tool_consistency_alert(["made-up mismatch"])
    assert "made-up mismatch" in (tmp_path / "logs" / "route_decisions.log").read_text(encoding="utf-8")


def test_a_missing_config_folder_says_what_to_do(tmp_path):
    (tmp_path / "configs").mkdir()
    res = _run(tmp_path, ["kaare_core.config"], tmp_path)
    msg = res["failed"]["kaare_core.config"]
    assert str(tmp_path / "configs") in msg and "configs_default" in msg and "KTSB_HOME" in msg


@pytest.mark.parametrize("rel", sorted(f.relative_to(ROOT).as_posix() for f in _product_files()))
def test_no_path_literal_starts_with_kaare(rel):
    lines = _path_literals(ROOT / rel)
    if rel in PENDING:
        assert lines, f"{rel} is converted — take it off PENDING"
    else:
        assert lines == [], f"{rel}: use kaare_core.paths.ktsb_root(), lines {lines}"

