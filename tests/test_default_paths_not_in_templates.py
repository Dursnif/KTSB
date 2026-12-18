"""The shipped config templates hold no path into /kaare: a path the user never chose comes from the code, under the KTSB
root. A blank value means the default too — the embedding card used to store "" and the service then looked for its model
in `/openvino_model.xml`."""

import re
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kaare_core import config, config_migrations, config_store
from kaare_core.paths import ktsb_root
from kaare_core.routers import router_settings
from kaare_core.tools import executor_memory, shared_tools

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "configs_default"
MOVED_OUT = {  # template file → the dotted keys whose default now lives in code (or that nothing reads)
    "settings.yaml": ["ha_token_file", "stm.snapshot_path", "stm.history_dir", "think_cache.path", "git_repo_path",
                      "voice_enrollment.dir", "models_dir"],
    "services.yaml": ["embedding.model_path", "voice.stt.backup_model"],
}


def _get(data, dotted):
    for k in dotted.split("."):
        if not isinstance(data, dict) or k not in data:
            return None
        data = data[k]
    return data


def _set(data, dotted, value):
    *parents, last = dotted.split(".")
    for k in parents:
        data = data.setdefault(k, {})
    data[last] = value


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)


@pytest.mark.parametrize("path", sorted(TEMPLATES.glob("*.yaml")), ids=lambda p: p.name)
def test_no_template_value_points_into_kaare(path):
    bad = [s for s in _strings(yaml.safe_load(path.read_text(encoding="utf-8"))) if re.match(r"/kaare(/|$)", s)]
    assert bad == []


@pytest.mark.parametrize("chosen", [None, ""])
def test_missing_or_blank_means_the_default_under_the_root(chosen, tmp_path, monkeypatch):
    settings = {"stm": {"history_dir": chosen}, "git_repo_path": chosen, "models_dir": chosen} if chosen is not None else {}
    (tmp_path / "settings.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(shared_tools, "_SETTINGS_PATH", tmp_path / "settings.yaml")
    monkeypatch.setattr(executor_memory, "_SETTINGS_PATH", tmp_path / "settings.yaml")
    monkeypatch.setenv("KTSB_HOME", str(tmp_path / "home"))
    day = tmp_path / "home" / "state" / "stm_history" / "2026-10-03"
    day.mkdir(parents=True)
    assert config.get_models_dir() == Path(config.DEFAULT_MODELS_DIR)
    assert shared_tools._git_repo_path() == tmp_path / "home"
    assert executor_memory._stm_history_dir() == tmp_path / "home" / "state" / "stm_history"
    block = {} if chosen is None else {"model_path": chosen}
    assert config.embedding_model_path(block) == f"{tmp_path}/home/models/bge-m3"


def test_a_chosen_path_is_kept():
    assert config.embedding_model_path({"model_path": "/data/bge"}) == "/data/bge"


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "services.yaml"
    shutil.copy(TEMPLATES / "services.yaml", path)
    monkeypatch.setattr(router_settings, "_SERVICES_PATH", path)
    app = FastAPI()
    app.include_router(router_settings.router)
    for need in (router_settings._require_admin, router_settings._require_auth):
        app.dependency_overrides[need] = lambda: {"username": "boss", "role": "admin"}
    c = TestClient(app)
    c.services = path
    return c


def _stored(client):
    return yaml.safe_load(client.services.read_text(encoding="utf-8"))["embedding"]


def _shown(client):
    return client.get("/api/settings/services").json()["embedding"]["model_path"]


def test_the_card_shows_the_default_and_saving_it_writes_no_path(client):
    default = f"{ktsb_root()}/models/bge-m3"
    assert _shown(client) == default
    for sent in (default, "", "  "):
        r = client.put("/api/settings/services/embedding", json={"device": "torch", "hf_model": "BAAI/bge-m3", "model_path": sent})
        assert r.status_code == 200
        assert "model_path" not in _stored(client)
    assert _shown(client) == default


def test_a_path_from_the_card_is_stored_and_clearing_it_gives_the_default_back(client):
    client.put("/api/settings/services/embedding", json={"model_path": "/data/bge"})
    assert _stored(client)["model_path"] == "/data/bge" and _shown(client) == "/data/bge"
    r = client.put("/api/settings/services/embedding", json={"model_path": ""})
    assert "model_path" not in _stored(client) and "restart" in str(r.json()["applies"])  # the service reads it at start


@pytest.mark.parametrize("name", sorted(MOVED_OUT))
def test_an_upgrade_never_changes_a_path_the_install_has(name, tmp_path):
    """An install from before: its own values stay, byte for byte the same paths, also when they equal the old default."""
    cfg = tmp_path / "configs"
    shutil.copytree(TEMPLATES, cfg)
    data = yaml.safe_load((cfg / name).read_text(encoding="utf-8"))
    for i, key in enumerate(MOVED_OUT[name]):
        _set(data, key, f"/kaare/old/{key}" if i % 2 else f"/srv/own/{key}")
    data["a_key_of_the_users_own"] = 1  # the user changed the file, so it is not an unchanged copy of a template
    (cfg / name).write_text(yaml.safe_dump(data), encoding="utf-8")
    config_migrations.run(cfg, TEMPLATES)
    after = yaml.safe_load((cfg / name).read_text(encoding="utf-8"))
    assert {k: _get(after, k) for k in MOVED_OUT[name]} == {k: _get(data, k) for k in MOVED_OUT[name]}


def test_an_unchanged_old_template_is_replaced_and_its_paths_stay_the_same(tmp_path, monkeypatch):
    """A file the user never touched becomes the new template (existing rule): the lines go, the default is the same path."""
    cfg = tmp_path / "configs"
    shutil.copytree(TEMPLATES, cfg)
    old = (TEMPLATES / "settings.yaml").read_bytes() + f"models_dir: {ktsb_root()}/models\n".encode()
    (cfg / "settings.yaml").write_bytes(old)
    monkeypatch.setattr(config_migrations, "_shipped_versions",
                        lambda: {"settings.yaml": {config_migrations._norm_hash(old)}})
    monkeypatch.setattr(config, "CONFIG_DIR", cfg)
    before = config.get_models_dir()
    config_migrations.run(cfg, TEMPLATES)
    assert "models_dir" not in config_store.read_yaml(cfg / "settings.yaml")
    assert config.get_models_dir() == before


# The nine values exactly as the v1.11.1 templates shipped them. In Docker the root is /kaare (WORKDIR /kaare, the package
# folder; compose gives KTSB_HOME only to the updater, which does not import kaare_core), so an install on those templates
# and an install on the new ones must read and write the very same places.
V1_11_1_SETTINGS = {"stm": {"history_dir": "/kaare/state/stm_history"}, "think_cache": {"path": "/kaare/state/think_cache.jsonl"},
                    "git_repo_path": "/kaare", "voice_enrollment": {"dir": "/kaare/state/users"}, "models_dir": "/kaare/models"}
V1_11_1_EMBEDDING = {"model_path": "/kaare/models/bge-m3"}


def _resolved(settings: dict, embedding: dict, tmp_path, monkeypatch) -> dict:
    (tmp_path / "settings.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(shared_tools, "_SETTINGS_PATH", tmp_path / "settings.yaml")
    monkeypatch.setattr(executor_memory, "_SETTINGS_PATH", tmp_path / "settings.yaml")
    root = ktsb_root()
    return {
        "models_dir": str(config.get_models_dir()),
        "git_repo_path": str(shared_tools._git_repo_path()),
        "stm.history_dir": str(executor_memory._stm_history_dir()),
        "embedding.model_path": config.embedding_model_path(embedding),
        # the same expressions the start-up readers use (kaare_api, think_cache, voice_bridge read them at import)
        "kaare_api stm.history_dir": str(Path((settings.get("stm") or {}).get("history_dir") or f"{root}/state/stm_history")),
        "think_cache.path": str(Path((settings.get("think_cache") or {}).get("path") or f"{root}/state/think_cache.jsonl")),
        "voice_enrollment.dir": str(Path((settings.get("voice_enrollment") or {}).get("dir") or f"{root}/state/users")),
    }


def test_docker_reads_the_same_paths_as_v1_11_1(tmp_path, monkeypatch):
    monkeypatch.setenv("KTSB_HOME", "/kaare")  # only computes paths, opens nothing under /kaare
    monkeypatch.setattr(config, "DEFAULT_MODELS_DIR", f"{ktsb_root()}/models")  # set at import; in Docker that import sees /kaare
    old = _resolved(V1_11_1_SETTINGS, V1_11_1_EMBEDDING, tmp_path, monkeypatch)
    new_settings = yaml.safe_load((TEMPLATES / "settings.yaml").read_text(encoding="utf-8"))
    new_embedding = yaml.safe_load((TEMPLATES / "services.yaml").read_text(encoding="utf-8"))["embedding"]
    new = _resolved(new_settings, new_embedding, tmp_path, monkeypatch)
    assert new == old
    assert set(old.values()) == {"/kaare/models", "/kaare", "/kaare/state/stm_history", "/kaare/models/bge-m3",
                                 "/kaare/state/think_cache.jsonl", "/kaare/state/users"}
