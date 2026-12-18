"""DT05 (seen live on Docker Desktop, 2026-12-18) — pressing «Update KTSB» gives feedback at once.

The API takes a save point before it hands over to the updater (about 35 s on the test machine). During that time the
status still held the PREVIOUS attempt, so the card showed the old «the update failed» and looked frozen; a page reload
read the same old state once and then stopped asking; and a second press started a second save point.
"""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException

import kaare_core.routers.router_update as ru

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / "frontend" / "src" / "lib" / "updateReport.ts"
CARD = ROOT / "frontend" / "src" / "pages" / "admin" / "System.tsx"
LOCALES = ROOT / "frontend" / "src" / "locales"
ADMIN = {"sub": "admin", "role": "admin"}
OLD = {"phase": "failed", "result": "rollback_failed", "error": "port is already allocated", "target": "v1.12.0-rc1",
       "from_version": "v1.11.1", "failed_step": "start", "steps": [{"ts": "x", "phase": "start", "message": "old"}]}


class _Request:
    client = None


@pytest.fixture
def api(monkeypatch):
    """The real routes with a fake updater and a save point that waits until the test lets it finish."""
    seen = {"updates": 0, "points": 0, "busy": False, "problem": ""}
    gate = asyncio.Event()

    async def ask(cmd, **_fields):
        await asyncio.sleep(0)
        if cmd == "status":
            return {"ok": True, "busy": seen["busy"], "current": "v1.11.1", "problem": seen["problem"], "state": dict(OLD)}
        if cmd == "update":
            seen["updates"] += 1
            seen["busy"] = True
            return {"ok": True}
        return {"ok": True}

    async def point(_version):
        seen["points"] += 1
        await gate.wait()
        if seen.get("fail"):
            raise OSError("disk full")
        return "20261218-130012"

    monkeypatch.setattr(ru, "_IN_DOCKER", True)
    monkeypatch.setattr(ru, "_ask_updater", ask)
    monkeypatch.setattr(ru, "create_pre_update_point", point)
    monkeypatch.setattr(ru.config_store, "snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(ru, "is_sequence_running", lambda: False)
    monkeypatch.setattr(ru, "_MEETING_LOCK", ROOT / "no-such-lock")
    monkeypatch.setattr(ru, "audit_log", lambda *_a, **_k: None)
    seen["gate"] = gate
    return seen


def _press(version="v1.12.0"):
    return ru.api_update_start(ru.UpdateRequest(version=version), _Request(), ADMIN)


async def _until(cond):
    for _ in range(2000):
        if cond():
            return
        await asyncio.sleep(0.001)
    raise AssertionError("never happened")


def test_the_status_shows_the_save_point_not_the_old_failure(api):
    async def go():
        job = asyncio.create_task(_press())
        await _until(lambda: api["points"] == 1)
        during = await ru.api_update_status(ADMIN)  # what a reloaded page asks for
        api["gate"].set()
        await job
        return during

    st = asyncio.run(go())
    assert st["busy"] is True
    assert st["state"]["phase"] == "save_point"
    assert st["state"]["target"] == "v1.12.0"
    assert [s["phase"] for s in st["state"]["steps"]] == ["save_point"]
    assert not st["state"].get("error") and not st["state"].get("result") and not st["state"].get("failed_step")


def test_a_second_press_is_refused_at_once_and_makes_no_second_save_point(api):
    async def go():
        job = asyncio.create_task(_press())
        await _until(lambda: api["points"] == 1)
        second = asyncio.create_task(_press())
        done, _ = await asyncio.wait({second}, timeout=1)
        api["gate"].set()
        await job
        assert done, "the second press waited for the first save point"
        with pytest.raises(HTTPException) as e:
            second.result()
        return e.value

    err = asyncio.run(go())
    assert (err.status_code, err.detail) == (409, "busy")
    assert (api["points"], api["updates"]) == (1, 1)


def test_two_presses_in_the_same_moment_start_one_update(api):
    async def go():
        api["gate"].set()
        return await asyncio.gather(_press(), _press(), return_exceptions=True)

    got = asyncio.run(go())
    assert sum(isinstance(r, dict) for r in got) == 1
    assert (api["points"], api["updates"]) == (1, 1)


@pytest.mark.parametrize("how", ["save_point", "problem"])
def test_a_refused_start_never_leaves_the_card_working_forever(api, how):
    async def go():
        api["gate"].set()
        if how == "save_point":
            api["fail"] = True
        else:
            api["problem"] = "moved_install"
        with pytest.raises(HTTPException):
            await _press()
        after = await ru.api_update_status(ADMIN)
        api["fail"], api["problem"] = False, ""
        return after, await _press()

    after, again = asyncio.run(go())
    assert after["busy"] is False
    assert after["state"]["phase"] == "failed"  # the updater's own last word is back
    assert again["ok"] is True  # and the button works again


# ── the card ─────────────────────────────────────────────────────────────────
def _node(tmp_path, body):
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    script = tmp_path / "t.mts"
    script.write_text(f"import * as r from {json.dumps(str(LIB))};\nconsole.log(JSON.stringify({body}));\n")
    out = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(script)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_the_press_replaces_the_old_failure_before_the_server_answers(tmp_path):
    got = _node(tmp_path, f"r.shownState({json.dumps(OLD)}, false, {{phase: 'save_point', version: 'v1.12.0'}})")
    assert got["phase"] == "save_point" and got["target"] == "v1.12.0"
    assert [s["phase"] for s in got["steps"]] == ["save_point"]
    assert not got.get("error") and not got.get("result")


def test_the_servers_own_progress_wins_as_soon_as_there_is_any(tmp_path):
    live = {"phase": "pull", "target": "v1.12.0", "steps": [{"ts": "x", "phase": "pull", "message": ""}]}
    press = "{phase: 'save_point', version: 'v1.12.0'}"
    assert _node(tmp_path, f"r.shownState({json.dumps(live)}, true, {press})") == live
    assert _node(tmp_path, f"r.shownState({json.dumps(OLD)}, false, null)") == OLD


def test_the_card_uses_it_and_never_says_restarting_during_the_save_point():
    src = CARD.read_text(encoding="utf-8")
    card = src[src.index("function UpdateCard()"):src.index("// ── BackupRestoreCard")]
    assert "shownState(" in card and "setPressed(kind ===" in card and "setPressed(null)" in card
    assert "pressed !== null ||" in card  # active from the press itself, so the old result is hidden and polling starts
    assert 'lostContact && shown?.phase !== "save_point"' in card
    active = src[src.index("const UPDATE_ACTIVE"):]
    assert '"save_point"' in active[:active.index(";")]


@pytest.mark.parametrize("lang", ["nb", "en", "de"])
def test_the_save_point_step_has_a_text(lang):
    phase = json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))["system"]["update"]["phase"]
    assert len(phase.get("save_point", "")) > 10
