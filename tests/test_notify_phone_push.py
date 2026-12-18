"""A push to the phone (Settings → Notifications: «notify.mobile_app_my_phone») reaches Home Assistant's notify service.
v1.11.1 called the gateway's call_ha_service(domain, service, data) with two arguments: a TypeError every time, swallowed
by the except — no phone push ever went out on this path. Home Assistant is never contacted here: the gateway module is a
stub with the real signature."""

import asyncio
import logging
import sys
import types

import pytest

from kaare_core import notify
from kaare_core.users import store as ustore


@pytest.fixture(autouse=True)
def a_person(tmp_path, monkeypatch):
    """The push goes to a real person (the gate gives no phone push to a stranger)."""
    monkeypatch.setattr(ustore, "DB_PATH", tmp_path / "users.db")
    ustore.init_db()
    ustore.create_user(username="push_anna", display_name="Anna", role="adult", pin="739148", must_change_pin=False)


@pytest.fixture
def gateway(monkeypatch):
    calls = []

    def call_ha_service(domain, service, data, timeout=None):  # the real signature (kaare_ha_gateway.py)
        calls.append((domain, service, data))
        return {}

    monkeypatch.setitem(sys.modules, "kaare_ha_gateway", types.SimpleNamespace(call_ha_service=call_ha_service))
    return calls


def _set_entity(monkeypatch, entity):
    monkeypatch.setattr(notify, "get_service", lambda section, key=None: {"ha_notify_entity": entity}
                        if section == "home_assistant" else {})


@pytest.mark.parametrize("entity, service", [("notify.mobile_app_my_phone", "mobile_app_my_phone"),
                                             ("mobile_app_my_phone", "mobile_app_my_phone")])
def test_the_push_reaches_ha_s_notify_service(gateway, monkeypatch, entity, service):
    _set_entity(monkeypatch, entity)
    asyncio.run(notify._push_notify("push_anna", "The door is open"))
    assert gateway == [("notify", service, {"message": "The door is open", "title": "Kåre"})]


def test_a_failed_push_is_said_with_the_rid(monkeypatch, caplog):
    def broken(domain, service, data, timeout=None):
        raise RuntimeError("HA said no")

    monkeypatch.setitem(sys.modules, "kaare_ha_gateway", types.SimpleNamespace(call_ha_service=broken))
    _set_entity(monkeypatch, "notify.mobile_app_my_phone")
    with caplog.at_level(logging.WARNING, logger=notify.logger.name):
        asyncio.run(notify._push_notify("push_anna", "x"))
    said = [r.getMessage() for r in caplog.records if "Push failed" in r.getMessage()]
    assert len(said) == 1 and "rid=rid-test-" in said[0] and "HA said no" in said[0]
