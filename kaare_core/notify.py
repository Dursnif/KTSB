"""
Unified notification abstraction for KTSB.

Single entry point: notify_user(user_id, message, urgency, source_key)
Channels: sound_node (TTS) and chat (STM injection).
Push channel is dormant until ha_notify_entity is configured in services.yaml.

Urgency tiers:
  LOW      → inject into user STM (next chat pickup)
  MEDIUM   → TTS if outside quiet hours, else STM
  HIGH     → TTS immediately (any hour)
  CRITICAL → TTS immediately + push (when configured)

Deduplication: in-memory per (user_id, source_key) with per-urgency TTL.
State is lost on restart — one duplicate per event class per restart is acceptable.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from enum import StrEnum

import httpx
import yaml

from kaare_core import access
from kaare_core.app_state import get_stm
from kaare_core.config import get_service, get_settings, now_local
from kaare_core.paths import ktsb_root
from kaare_core.service_auth import service_headers
from kaare_core.tools.i18n import get_lang, t
from kaare_core.tools.timer_service import queue_chat_notification
from kaare_core.users.profile_manager import load_profile

logger = logging.getLogger("notify")

_NODES_PATH = ktsb_root() / "configs/nodes.yaml"


class Urgency(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


# Dedup TTL per urgency level (CRITICAL is never deduped)
_DEDUP_TTL: dict[Urgency, timedelta | None] = {
    Urgency.LOW: timedelta(minutes=60),
    Urgency.MEDIUM: timedelta(minutes=30),
    Urgency.HIGH: timedelta(minutes=10),
    Urgency.CRITICAL: None,
}

# In-memory dedup state: (user_id, source_key) → last fired time
_dedup: dict[tuple, datetime] = {}


def _is_deduped(user_id: str, source_key: str, urgency: Urgency) -> bool:
    ttl = _DEDUP_TTL[urgency]
    if ttl is None:
        return False
    key = (user_id, source_key)
    last = _dedup.get(key)
    return bool(last and datetime.now(UTC) - last < ttl)


def _record_dedup(user_id: str, source_key: str) -> None:
    _dedup[(user_id, source_key)] = datetime.now(UTC)


def _is_quiet_hours() -> bool:
    try:
        settings = get_settings()
        notif = settings.get("notifications", {})
        start = int(notif.get("quiet_hours_start", 22))
        end = int(notif.get("quiet_hours_end", 7))
        hour = now_local().hour  # quiet hours are household clock time (N16)
        if start > end:
            return hour >= start or hour < end
        return start <= hour < end
    except Exception:
        return False


def _resolve_sound_node(user_id: str) -> str | None:
    """Return the best audio node ID for a user, or None if not found."""
    try:
        data = yaml.safe_load(_NODES_PATH.read_text(encoding="utf-8")) or {}
        nodes = data.get("nodes", {})
        uid_lower = user_id.lower()
        for node_id, cfg in nodes.items():
            if not cfg.get("enabled", True):
                continue
            if not cfg.get("has_audio", False):
                continue
            raw_users = cfg.get("default_user", "") or ""
            assigned = [u.strip().lower() for u in str(raw_users).split(",") if u.strip()]
            if uid_lower in assigned:
                return node_id
    except Exception as e:
        logger.warning("[notify] _resolve_sound_node failed: %s", e)
    return None


async def _tts(node_id: str, message: str, lang: str = "nb", user_id: str = "") -> None:
    try:
        voice_bridge = get_service("internal", "voice_bridge")
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                f"{voice_bridge}/speak",
                json={"text": message, "target": node_id, "lang": lang},
                # the speaker decides again for the recipient of the notification (P120-u01)
                headers={**service_headers(), **access.headers(access.make(
                    rid=access.current().rid, user_id=user_id, network="local", source="notify"))},
            )
            resp.raise_for_status()
        logger.info("[notify] TTS sent to node '%s'", node_id)
    except Exception as e:
        logger.warning("[notify] TTS failed for node '%s': %s", node_id, e)


def _get_user_lang(user_id: str) -> str:
    try:
        return get_lang(user_id)
    except Exception:
        return "nb"


def _get_notify_channel(user_id: str) -> str:
    try:
        profile = load_profile(user_id)
        hv = profile.get("household_visible", {})
        return hv.get("notify_channel", "sound_node") or "sound_node"
    except Exception:
        return "sound_node"


def _inject_stm(user_id: str, message: str) -> None:
    """Chat delivery: the message goes to the user's chat queue (the GUI polls it, same pipe as timers) and into
    Kåre's STM, so he knows what he told the user (thread 3). Never silent on failure (BUG-log 2026-10-08)."""
    try:
        queue_chat_notification(user_id, message, source_id="notify")
    except Exception as e:
        logger.warning("[notify] chat queue failed for user '%s': %s — notification not shown in the chat", user_id, e)
    try:
        text = t(
            "notify_stm_sent", _get_user_lang(user_id), time=now_local().strftime("%H:%M"), message=message[:300]
        )
        stm = get_stm(user_id)
        stm.add_dialog(role="system", text=text, user_id=user_id)  # history
        stm.add_pending_system_note(text, user_id=user_id)  # Kåre sees it on the next turn
    except Exception as e:
        logger.warning("[notify] STM inject failed for user '%s': %s — Kåre does not know about this notification",
                       user_id, e)


async def _push_notify(user_id: str, message: str) -> None:
    try:
        # PLC0415: kaare_ha_gateway configures logging and loads HA config at import — import only when used
        from kaare_ha_gateway import call_ha_service  # noqa: PLC0415

        services = get_service("home_assistant") or {}
        entity = (services.get("ha_notify_entity") or "").strip()
        if not entity:
            return
        # A push to the user's phone passes the one gate like everything else (P120-u01): decided for the recipient.
        decision = access.decide(access.NOTIFY, {"to": user_id},
                                 ctx=access.make(rid=access.current().rid, user_id=user_id, network="local",
                                                 source="notify"))
        if not decision:
            logger.info("[notify] push for '%s' refused by the gate (%s)", user_id, decision.step)
            return
        # «notify.mobile_app_my_phone» (GUI hint) → HA service notify/mobile_app_my_phone; a bare name means the same
        domain, _, service = entity.rpartition(".")
        await asyncio.get_event_loop().run_in_executor(
            None,
            access.bound(lambda: call_ha_service(domain or "notify", service,
                                                 {"message": message, "title": "Kåre"})),
        )
        logger.info("[notify] Push sent via '%s' for user '%s'", entity, user_id)
    except Exception as e:
        logger.warning("[notify] Push failed for user '%s' rid=%s: %s", user_id, access.current().rid, e)


async def notify_user(
    user_id: str,
    message: str,
    urgency: Urgency = Urgency.MEDIUM,
    source_key: str = "generic",
) -> None:
    """
    Route a notification to a user through the appropriate channel.
    Never raises — all errors are caught and logged.
    """
    try:
        channel = _get_notify_channel(user_id)
        if channel == "silent":
            logger.debug("[notify] user '%s' is silent — suppressed", user_id)
            return

        if _is_deduped(user_id, source_key, urgency):
            logger.debug(
                "[notify] deduped: user=%s source_key=%s urgency=%s", user_id, source_key, urgency
            )
            return

        _record_dedup(user_id, source_key)
        lang = _get_user_lang(user_id)
        node = _resolve_sound_node(user_id)

        if urgency == Urgency.LOW:
            _inject_stm(user_id, message)

        elif urgency == Urgency.MEDIUM:
            if not _is_quiet_hours() and node and channel != "chat":
                await _tts(node, message, lang, user_id)
            else:
                _inject_stm(user_id, message)

        elif urgency == Urgency.HIGH:
            if node and channel != "chat":
                await _tts(node, message, lang, user_id)
            else:
                _inject_stm(user_id, message)

        elif urgency == Urgency.CRITICAL:
            if node and channel != "chat":
                await _tts(node, message, lang, user_id)
            _inject_stm(user_id, message)
            await _push_notify(user_id, message)

        logger.info(
            "[notify] delivered: user=%s urgency=%s source_key=%s channel=%s node=%s",
            user_id,
            urgency,
            source_key,
            channel,
            node or "none",
        )

    except Exception as e:
        logger.error("[notify] notify_user failed unexpectedly: user=%s error=%s", user_id, e)
