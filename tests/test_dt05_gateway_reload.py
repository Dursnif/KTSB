"""DT05 fix (dt05_fix_gateway_reload; DT05-s01, proven on a Windows pc and in v1.11.1): a Home Assistant URL set in the
GUI did not reach the HA gateway before a restart — POST /api/reload answered 200, but /health stayed «degraded» and
ha_status 503 «HA API ikke konfigurert». Cause: `gateway_reload` re-read the address through `get_service`, whose cache
(`kaare_core.config._SERVICES`) is filled once at import and was never reloaded. Now the reload refreshes that cache
first (`kaare_core.config.reload_config()`), so the new URL and `verify_seconds` are in use at once — R-GUI-03 (a GUI
change works without a restart, or the GUI says so; PUT /api/settings/services/ha answers «now» and falls back to
«restart the gateway» only when the reload fails) and R-KODE-05 (one source, one accessor). Through the app's own route
(R-TEST-53).
"""

from fastapi.testclient import TestClient

import kaare_ha_gateway as gw
from kaare_core import config


def test_a_reload_takes_the_new_ha_address_and_verify_seconds_from_the_gui(tmp_path, monkeypatch):
    (tmp_path / "services.yaml").write_text(
        "home_assistant:\n  url: http://new-ha.invalid:8123/\n  verify_seconds: 4.5\n", encoding="utf-8")
    (tmp_path / "ha_token.env").write_text("HA_TOKEN=tok-new\n", encoding="utf-8")
    (tmp_path / "kare_ha.env").write_text("", encoding="utf-8")
    (tmp_path / "aliases.yaml").write_text("{}\n", encoding="utf-8")
    # every cache the reload touches is put back after the test (monkeypatch restores the original objects)
    # _TOOL_PERMISSIONS too: reload_config() re-reads tool_permissions.yaml from tmp_path (absent → {}), which left every
    # later test on this worker without roles (test_offered_to_admin failed by order — P178 D6 suite, 13.12)
    for name in ("MODELS", "_LLM_CFG", "_SERVICES", "_SETTINGS", "_TOOL_PERMISSIONS"):
        monkeypatch.setattr(config, name, getattr(config, name))
    for name in ("ALIASES", "HA_API_URL", "HA_TOKEN", "VERIFY_SECONDS", "KARE_LOG_URL", "KARE_HA_TIMEOUT",
                 "ALLOWED_ACTIONS", "OFFERED_ACTIONS"):
        monkeypatch.setattr(gw, name, getattr(gw, name))
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(gw, "TOKEN_PATH", str(tmp_path / "ha_token.env"))
    monkeypatch.setattr(gw, "ENV_PATH", str(tmp_path / "kare_ha.env"))
    monkeypatch.setattr(gw, "ALIASES_PATH", str(tmp_path / "aliases.yaml"))
    gw.app.dependency_overrides[gw._require_service] = lambda: None
    try:
        r = TestClient(gw.app).post("/api/reload")
    finally:
        gw.app.dependency_overrides.pop(gw._require_service, None)
    assert r.status_code == 200 and r.json()["errors"] == []
    assert gw.HA_API_URL == "http://new-ha.invalid:8123"  # the GUI's address, not the one from the gateway's start
    assert gw.HA_TOKEN == "tok-new"
    assert gw.VERIFY_SECONDS == 4.5
