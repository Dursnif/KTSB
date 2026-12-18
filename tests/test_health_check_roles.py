"""scripts/health_check.py (BUG-log 2026-12-06 «/api/health_check says ok=false for two OLDER causes»):
(1) `kaare_core.voice.providers.wyoming` imports `wyoming` (only in the voice venv) and was missing from VOICE_VENV;
(2) the model endpoints came from services.yaml `ollama.*` — «Ollama miss_kare» probed 11445 while llm.yaml says Miss
    Kåre is on 11447. Endpoints now come from llm.yaml (the one source, rule 25), one per address, named by its roles;
(3) an instance stopped on purpose (its container exited normally, exit code 0 — `docker stop`) is reported as
    «stopped on purpose», not as an error; a crash (non-zero) or no container stays an error.
"""

import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("health_check_under_test", ROOT / "scripts" / "health_check.py")
hc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hc)

LLM = {
    "default": {"provider": "vllm", "base_url": "http://127.0.0.1:11440"},
    "miss_kare": {"provider": "ollama", "base_url": "http://127.0.0.1:11447", "container": "agents_b", "enabled": True},
    "library": {"provider": "ollama", "base_url": "http://127.0.0.1:11447/", "container": "agents_b"},
    "fallback": {"provider": "ollama", "base_url": "http://127.0.0.1:11445", "container": "agents_a", "enabled": True},
    "off_role": {"provider": "ollama", "base_url": "http://127.0.0.1:11999", "enabled": False},
    "cloud": {"provider": "huggingface", "base_url": "https://router.invalid/v1", "enabled": True},
}
SERVICES = {"ollama": {"miss_kare": "http://127.0.0.1:11445", "kare": "http://127.0.0.1:11440",
                       "library": "http://127.0.0.1:11447"}}


@pytest.fixture
def configs(tmp_path, monkeypatch):
    (tmp_path / "llm.yaml").write_text(yaml.safe_dump(LLM), encoding="utf-8")
    (tmp_path / "services.yaml").write_text(yaml.safe_dump(SERVICES), encoding="utf-8")
    monkeypatch.setattr(hc, "CONFIG_DIR", tmp_path)
    return tmp_path


def test_the_wyoming_provider_is_a_voice_venv_module():
    assert "kaare_core.voice.providers.wyoming" in hc.VOICE_VENV


def test_model_endpoints_come_from_llm_yaml_one_per_address_named_by_roles(configs):
    services = {name: url for name, url, _c in hc._model_endpoints()}
    assert services == {"Ollama (library, miss_kare)": "http://127.0.0.1:11447/",
                        "Ollama (fallback)": "http://127.0.0.1:11445/"}
    names = [name for name, _url in hc._build_services()]
    assert "Ollama miss_kare" not in names and "Ollama (main)" not in names  # nothing read from services.yaml `ollama`


def _check(monkeypatch, reachable: set[str], states: dict[str, dict | None]):
    monkeypatch.setattr(hc, "_check_url", lambda url: (url in reachable, "HTTP 200" if url in reachable else "refused"))
    monkeypatch.setattr(hc, "_container_state", lambda name: states.get(name))
    monkeypatch.setattr(hc, "_build_services", list)
    return hc.check_services()


def test_an_instance_stopped_on_purpose_is_said_so_and_is_no_error(configs, monkeypatch):
    _passed, failed, results = _check(monkeypatch, {"http://127.0.0.1:11447/"},
                                     {"agents_a": {"Status": "exited", "ExitCode": 0}})
    row = next(r for r in results if r["name"] == "Ollama (fallback)")
    assert row["ok"] is True and row["stopped"] is True and "stopped on purpose" in row["detail"]
    assert failed == 0


@pytest.mark.parametrize("state", [{"Status": "exited", "ExitCode": 137}, {"Status": "restarting", "ExitCode": 0},
                                   None])
def test_a_crash_or_no_container_stays_an_error(configs, monkeypatch, state):
    _passed, failed, results = _check(monkeypatch, {"http://127.0.0.1:11447/"}, {"agents_a": state})
    row = next(r for r in results if r["name"] == "Ollama (fallback)")
    assert row["ok"] is False and not row.get("stopped") and failed == 1


def test_the_json_counts_stopped_apart(configs, monkeypatch):
    monkeypatch.setattr(hc, "check_imports", lambda: (1, 0, 0, []))
    monkeypatch.setattr(hc, "check_configs", lambda: (1, 0, []))
    monkeypatch.setattr(hc, "_check_url", lambda url: (url != "http://127.0.0.1:11445/", "x"))
    monkeypatch.setattr(hc, "_container_state", lambda name: {"Status": "exited", "ExitCode": 0})
    monkeypatch.setattr(hc, "_build_services", list)
    out = hc._json_output(no_live=False)
    assert out["ok"] is True and out["total_errors"] == 0 and out["services"]["stopped"] == 1


def test_the_gui_shows_stopped_instances_in_three_languages():
    src = (ROOT / "frontend/src/pages/admin/System.tsx").read_text(encoding="utf-8")
    assert "stopped_on_purpose" in src and "r.stopped" in src
    for lang in ("nb", "en", "de"):
        data = json.loads((ROOT / "frontend/src/locales" / f"{lang}.json").read_text(encoding="utf-8"))
        assert data["system"]["health_check"]["stopped_on_purpose"]
