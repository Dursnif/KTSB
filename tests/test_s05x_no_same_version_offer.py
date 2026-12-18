"""DT04-S05x — after a successful update the card still offered «Update KTSB to v1.11.1» while v1.11.1 was running.

The API's check was right (current v1.11.1, available false), but the card kept the answer from BEFORE the update in its
state and never asked again. Now the card asks again when an update or rollback finishes, and never offers the version
that is running. The updater refuses an update to the running version honestly (no second download) — also when
.env holds no readable version, using the version the API's image reports.
"""

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from kaare_core.routers import router_update

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / "frontend" / "src" / "lib" / "updateReport.ts"
UPDATER_PATH = ROOT / "services" / "updater" / "updater.py"
TOKEN = "test-service-token"


def _node(tmp_path, body):
    script = tmp_path / "t.mts"
    script.write_text(f"import * as r from {json.dumps(str(LIB))};\nconsole.log(JSON.stringify({body}));\n")
    out = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(script)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_running_version_is_never_offered(tmp_path):
    chk = {"ok": True, "available": True, "latest": {"version": "v1.11.1"}}
    got = _node(tmp_path, f"""[r.offerVersion({json.dumps(chk)}, "v1.11.1"), r.offerVersion({json.dumps(chk)}, "v1.11.0"),
        r.offerVersion({json.dumps({**chk, "available": False})}, "v1.11.0"), r.offerVersion(null, "v1.11.0")]""")
    assert got == [None, "v1.11.1", None, None]


def test_the_card_uses_offer_version_and_asks_again_after_an_update():
    src = (ROOT / "frontend" / "src" / "pages" / "admin" / "System.tsx").read_text(encoding="utf-8")
    assert src.count("offerVersion(") >= 2  # the «new version» block and the update button
    assert "check.available && check.latest" not in src  # the old condition that ignored the running version
    assert "lastResult" in src and "doCheck(" in src  # a finished update/rollback triggers a fresh check


def _upd(tmp_path, monkeypatch, env_version):
    home = tmp_path / "ktsb"
    for d in ("configs", "state", "logs"):
        (home / d).mkdir(parents=True)
    (home / ".env").write_text(f"KTSB_VERSION={env_version}\n")
    (home / "configs" / "service_token.env").write_text(f"KAARE_SERVICE_TOKEN={TOKEN}\n")
    monkeypatch.setenv("KTSB_HOME", str(home))
    spec = importlib.util.spec_from_file_location(f"ktsb_updater_s05x_{env_version or 'empty'}", UPDATER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "install_problem", lambda: "")
    monkeypatch.setattr(mod, "night_sequence_running", lambda: False)
    monkeypatch.setattr(mod, "list_releases", lambda: [{"version": "v1.11.1", "published": "x", "notes": "", "url": "u"}])
    return mod


@pytest.mark.parametrize("env_version", ["v1.11.1", "dt04-20261117g", ""])
def test_updater_refuses_the_running_version(tmp_path, monkeypatch, env_version):
    upd = _upd(tmp_path, monkeypatch, env_version)
    upd.handle({"cmd": "check", "token": TOKEN, "force": True, "running": "v1.11.1"})  # the API tells what runs
    with pytest.raises(upd.UpdateError, match="not newer"):
        upd.preflight("v1.11.1")


def test_updater_refuses_when_it_cannot_see_the_running_version(tmp_path, monkeypatch):
    upd = _upd(tmp_path, monkeypatch, "dt04-20261117g")
    with pytest.raises(upd.UpdateError, match="cannot see which version"):
        upd.preflight("v1.11.1")


def test_the_api_passes_the_running_version_on_update_too():
    src = (ROOT / "kaare_core" / "routers" / "router_update.py").read_text(encoding="utf-8")
    assert '_ask_updater("update", version=body.version, running=get_version())' in src
    assert router_update.get_version  # the route's version source


# ── «Reload the page» only when the page in the browser is another version than the server (r4) ─────────────

@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_reload_is_asked_only_when_page_and_server_differ(tmp_path):
    got = _node(tmp_path, """[r.needsReload("v1.11.0", "v1.11.1"), r.needsReload("v1.11.1", "v1.11.1"),
        r.needsReload("v1.11.1", "v1.10.3"), r.needsReload("", "v1.11.1"), r.needsReload("v1.11.1", "")]""")
    # older page after an update → reload; same → no; newer page after a rollback → reload; unknown → no
    assert got == [True, False, True, False, False]


def test_the_page_knows_its_own_version():
    assert "ARG KTSB_VERSION" in (ROOT / "Dockerfile.frontend").read_text(encoding="utf-8")
    assert "VITE_KTSB_VERSION" in (ROOT / "Dockerfile.frontend").read_text(encoding="utf-8")
    wf = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    block = wf[wf.index("Build and push kaare-frontend"):]
    block = block[:block.index("- name:", 10)]
    assert "KTSB_VERSION=${{ steps.meta-frontend.outputs.version }}" in block


def test_the_card_uses_needs_reload_for_the_reload_button():
    src = (ROOT / "frontend" / "src" / "pages" / "admin" / "System.tsx").read_text(encoding="utf-8")
    assert "needsReload(" in src and "VITE_KTSB_VERSION" in src


def test_readme_explains_the_old_versions_wording_after_going_back():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "that is the old version's wording; nothing failed" in readme
