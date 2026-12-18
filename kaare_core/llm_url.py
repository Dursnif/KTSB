"""DT05 fix (dt05_fix_vllm_url, 2026-12-10): the ONE builder of a vLLM address. The GUI's old hint said «…/v1» for every
API role, while every vLLM call adds its own «/v1/…» — a user who followed the hint got «…/v1/v1/…» (404). A trailing
«/» and one trailing «/v1» come off first (R-KJERNE-42: assume the user does not think twice). A neutral module so the
adapter, the tools, the routers, the reflection and the health check all import the same helper (R-KODE-05/37)."""


def vllm_url(base_url: str, path: str) -> str:
    """`base_url` as typed in the GUI + `path` (which brings its own leading «/v1…» or «/health»)."""
    base = (base_url or "").rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    return base + path
