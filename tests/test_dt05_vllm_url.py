"""DT05 fix (dt05_fix_vllm_url; DT05-s01, proven — rid-1796940389056): the GUI's hint for every API role says «…/v1»; for
vLLM the adapter adds «/v1/chat/completions» itself, so a user who follows the hint got «…/v1/v1/chat/completions» → 404
→ fallback → «Jeg får ikke kontakt …». Now (R-KJERNE-42, assume the user does not think twice): every vLLM address is
built by ONE helper that takes off a trailing «/» and one trailing «/v1» first — and the GUI's hint for provider vllm says
«without /v1». The house's own address (no /v1) gives exactly the same URL as before (shown below).
"""

import asyncio
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from adapters import llm_adapter as la
from kaare_core import llm_url

SRC = Path(__file__).resolve().parents[1] / "frontend" / "src"


@pytest.mark.parametrize("base", ["http://h:8000", "http://h:8000/", "http://h:8000/v1", "http://h:8000/v1/"])
def test_one_helper_builds_the_vllm_address_whatever_the_user_typed(base):
    assert la._vllm_url(base, "/v1/chat/completions") == "http://h:8000/v1/chat/completions"


def test_the_houses_own_address_is_unchanged():
    assert la._vllm_url("http://127.0.0.1:11440", "/v1/chat/completions") == "http://127.0.0.1:11440/v1/chat/completions"


def test_the_chat_call_posts_to_the_normalised_address(monkeypatch):
    seen = {}

    class Resp:
        status_code = 200
        text = ""

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}

    class Client:
        async def post(self, url, **_kw):
            seen["url"] = url
            return Resp()

    @asynccontextmanager
    async def fake_client(*_a, **_k):
        yield Client()

    # January routes the call through `_limited_client`; a build without it (December, v1.11.1) opens httpx.AsyncClient
    # directly — the fake stands in for whichever the build uses, and the posted address is checked the same way
    if hasattr(la, "_limited_client"):
        monkeypatch.setattr(la, "_limited_client", fake_client)
    else:
        monkeypatch.setattr(la.httpx, "AsyncClient", fake_client)
    asyncio.run(la._call_vllm_chat(role="default", base_url="http://h:8000/v1/", model="m",
                                   messages=[{"role": "user", "content": "hei"}]))
    assert seen["url"] == "http://h:8000/v1/chat/completions"


def test_the_gui_hint_for_vllm_says_without_v1():
    card = (SRC / "pages/admin/settings/llm/LlmRoleCard.tsx").read_text(encoding="utf-8")
    assert 'isVllm ? t("settings.llm.base_url_hint_vllm")' in card
    for lang in ("nb", "en", "de"):
        hint = json.loads((SRC / f"locales/{lang}.json").read_text(encoding="utf-8"))["settings"]["llm"]["base_url_hint_vllm"]
        assert "/v1" in hint and "/v1/" not in hint.replace("/v1 ", "").replace("/v1)", ""), lang


# ── the same bug at every vLLM call site (R-SAMARB-19; the main session 2026-12-10 ~23:35) — ONE helper, imported ──
ROOT = Path(__file__).resolve().parents[1]

# file → the line that must build the vLLM address through the helper
SITES = {
    "adapters/llm_adapter.py": '_vllm_url(base_url, "/v1/chat/completions")',
    "kaare_core/tools/executor_library.py": 'vllm_url(base_url, "/v1/chat/completions")',
    "kaare_reflection.py": 'vllm_url(_proxy_base, _kare_chat_path) if _KARE_PROVIDER == "vllm"',
    "kaare_core/routers/router_settings.py": 'vllm_url(base_url, "/v1/models")',
    "scripts/health_check.py": 'vllm_url(vllm_base, "/v1/models")',
    "kaare_core/system_overview.py": 'vllm_url(base, path) if cfg.get("provider") == "vllm"',
}
RAW = re.compile(r'\{base_url\}/v1/|base_url\.rstrip\("/"\) \+ "/v1/|vllm_url \+ "/v1/')


def test_no_python_file_builds_a_raw_vllm_address():
    # Whatever the build: no code file outside the tests glues «/v1/» on by hand — a site missing from SITES (or one a
    # build has that another lacks) is caught here too
    hits = [str(p.relative_to(ROOT)) for d in ("adapters", "kaare_core", "scripts") for p in (ROOT / d).rglob("*.py")
            if RAW.search(p.read_text(encoding="utf-8", errors="replace"))]
    hits += [p.name for p in ROOT.glob("kaare_*.py") if RAW.search(p.read_text(encoding="utf-8", errors="replace"))]
    assert hits == []


def test_the_adapter_uses_the_one_helper_no_copy():
    assert la._vllm_url is llm_url.vllm_url


@pytest.mark.parametrize("rel", sorted(SITES))
def test_every_vllm_call_site_builds_its_address_through_the_helper(rel):
    if rel == "kaare_core/system_overview.py" and not (ROOT / rel).exists():
        pytest.skip("no system overview in this build (January) — no vLLM call site there to check")
    src = (ROOT / rel).read_text(encoding="utf-8")
    assert "from kaare_core.llm_url import vllm_url" in src
    assert SITES[rel] in src
    assert not RAW.search(src), RAW.search(src)


@pytest.mark.skipif(not (ROOT / "kaare_core/system_overview.py").exists(),
                    reason="no system overview in this build (January) — its probe is checked there")
def test_the_overview_probe_of_a_vllm_role_typed_with_v1_reaches_its_health(monkeypatch):
    # PLC0415: a heavy module, only this test needs it
    from kaare_core import system_overview as so  # noqa: PLC0415

    seen = []

    class R:
        status_code = 200

        def json(self):
            return {}

    async def get(url, headers):
        seen.append(url)
        return R()

    monkeypatch.setattr(so, "llm_roles", lambda: ({}, {"default": {"provider": "vllm", "base_url": "http://h:8000/v1/"}}))
    monkeypatch.setattr(so, "_role_api_key", lambda role, cfg: "")
    monkeypatch.setattr(so, "_get", get)
    asyncio.run(so._probe_role("default"))
    assert seen == ["http://h:8000/health"]
