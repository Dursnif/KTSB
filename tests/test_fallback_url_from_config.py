"""The 9B fallback is reached where this install's config says, never at a fixed house port.

llm.yaml `fallback.base_url` wins; without it the fallback's model role is looked up in services.yaml (`ollama.<role>`) —
the same place every other Ollama role reads. v1.11.1 fell back to http://127.0.0.1:11445, a port only one house uses."""

import asyncio
import contextlib
import inspect

import pytest

from adapters import llm_adapter


@pytest.fixture
def fallback_only(monkeypatch):
    """Kåre (27B) is already marked down, so ask_llm goes straight to the fallback; every call is recorded, none is made."""
    calls = []

    @contextlib.asynccontextmanager
    async def fake_pool(urls, who):
        yield urls[0]

    async def fake_ollama(**kw):
        calls.append(kw["base_url"])
        return {"ok": True, "text": "hi", "meta": {}}

    monkeypatch.setattr(llm_adapter, "is_fallback_active", lambda: True)
    monkeypatch.setattr(llm_adapter, "should_retry_main", lambda: False)
    monkeypatch.setattr(llm_adapter, "_kare_is_busy", lambda: False)
    monkeypatch.setattr(llm_adapter, "lock_agent_pool", fake_pool)
    monkeypatch.setattr(llm_adapter, "pool_order", lambda url: [url])
    monkeypatch.setattr(llm_adapter, "_call_ollama", fake_ollama)
    monkeypatch.setattr(llm_adapter, "get_service",
                        lambda section, key=None: {"miss_kare": "http://elsewhere:9999"}.get(key) if section == "ollama" else None)
    return calls


def _ask(monkeypatch, fallback: dict) -> None:
    cfg = {**llm_adapter.CFG, "default": {**llm_adapter.CFG["default"], "provider": "ollama"}, "fallback": fallback}
    monkeypatch.setattr(llm_adapter, "CFG", cfg)
    asyncio.run(llm_adapter.ask_llm("hello"))


def test_without_a_base_url_the_role_s_address_from_services_is_used(fallback_only, monkeypatch):
    _ask(monkeypatch, {"enabled": True, "model_role": "miss_kare"})
    assert fallback_only == ["http://elsewhere:9999"]


def test_a_base_url_in_llm_yaml_still_wins(fallback_only, monkeypatch):
    _ask(monkeypatch, {"enabled": True, "model_role": "miss_kare", "base_url": "http://chosen:1234"})
    assert fallback_only == ["http://chosen:1234"]


def test_no_fixed_house_port_in_the_adapter():
    assert "11445" not in inspect.getsource(llm_adapter)


def test_no_address_anywhere_means_no_fallback_said_once_with_the_rid(fallback_only, monkeypatch, caplog):
    """Nothing in llm.yaml and no services.yaml entry: no call to a made-up URL, one warning with the RID, and the same
    answer as when the fallback is down."""
    monkeypatch.setattr(llm_adapter, "get_service", lambda section, key=None: None)
    cfg = {**llm_adapter.CFG, "default": {**llm_adapter.CFG["default"], "provider": "ollama"},
           "fallback": {"enabled": True, "model_role": "miss_kare"}}
    monkeypatch.setattr(llm_adapter, "CFG", cfg)
    with caplog.at_level("WARNING", logger=llm_adapter.logger.name):
        res = asyncio.run(llm_adapter.ask_llm("hello", rid="rid-fb-1"))
    assert fallback_only == []
    assert res["ok"] is False and res["meta"]["instance"] == "none"
    said = [r.getMessage() for r in caplog.records if "fallback" in r.getMessage()]
    assert len(said) == 1 and "rid-fb-1" in said[0] and "no fallback address" in said[0]


def test_the_chat_path_without_an_address_answers_like_a_fallback_that_is_down(fallback_only, monkeypatch, caplog):
    posted = []

    async def fake_post_chat(client, url, payload, **kw):
        posted.append(url)
        return {"message": {"content": "hi"}}

    monkeypatch.setattr(llm_adapter, "post_chat", fake_post_chat)
    monkeypatch.setattr(llm_adapter, "get_service", lambda section, key=None: None)
    cfg = {**llm_adapter.CFG, "fallback": {"enabled": True, "model_role": "miss_kare", "max_tool_tier": 0}}
    monkeypatch.setattr(llm_adapter, "CFG", cfg)
    with caplog.at_level("WARNING", logger=llm_adapter.logger.name):
        res = asyncio.run(llm_adapter.ask_llm_with_tools([{"role": "user", "content": "hello"}], [], rid="rid-fb-2"))
    assert posted == []
    assert res["ok"] is False and res["meta"]["instance"] == "none"
    said = [r.getMessage() for r in caplog.records if "fallback feilet" in r.getMessage()]
    assert len(said) == 1 and "rid-fb-2" in said[0]


def test_the_chat_path_uses_the_role_s_address(fallback_only, monkeypatch):
    posted = []

    async def fake_post_chat(client, url, payload, **kw):
        posted.append(url)
        return {"message": {"content": "hi"}}

    monkeypatch.setattr(llm_adapter, "post_chat", fake_post_chat)
    cfg = {**llm_adapter.CFG, "fallback": {"enabled": True, "model_role": "miss_kare", "max_tool_tier": 0}}
    monkeypatch.setattr(llm_adapter, "CFG", cfg)
    res = asyncio.run(llm_adapter.ask_llm_with_tools([{"role": "user", "content": "hello"}], [], rid="rid-fb-3"))
    assert posted == ["http://elsewhere:9999/api/chat"] and res["ok"] is True
