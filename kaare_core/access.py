"""One way in (P120-u01, R-KJERNE-44): every action KTSB takes for someone passes ONE decision function, with ONE context
set once where the request enters, and every decision is logged once with its RID — so KTSB can trace itself.

`ToolContext` — who acts (user, role), from where (network level, VPN access), on which node (locked?), started by what
(source) and fed by what (origin: house → camera text → outside text; it only rises within a turn). It rides in a
contextvar like the RID, so a task spawned during the turn sees the same context. Missing context = the strictest one
(an unknown person, off the home network, local-only access, outside text): nothing is let through by accident.

`decide(name, args)` — the one decision, first «no» wins:
  1. identity   — known person, system identity (household / stranger) or KTSB's own job (kare, frigate)
  2. role       — the tool and its action are offered to the role (Settings → Tools); KTSB's own jobs: a fixed list
  3. network    — off the home network: «local only» → nothing; «AI only» → no device writes (Users → VPN access)
  4. node lock  — a locked voice node: no personal tools (unlock with the voice PIN)
  5. origin     — after outside text (web, library, work round) only reads and a marked note; after camera text
                  nothing leaves the house (P157 F, hard: no GUI mode, never «fire once», fails closed)
The chat turn's soft detectors (Model Enforcer) run after this, only where an enforcer exists.
Actions without a tool call use the same function with a name of their own (FASTPATH, CLOUD, TIMER_FIRE, …) that maps to
the tool permission they stand for — one policy, no second rule set.

Every refusal is a `Decision` with a plain-words text: what was stopped and where it can be opened (never a raw error).
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import threading
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from kaare_core import log_buffer
from kaare_core.paths import ktsb_root

_log = logging.getLogger(__name__)

ACCESS_LOG = ktsb_root() / "logs" / "access.log"

# ── origin ───────────────────────────────────────────────────────────────────
ORIGIN_HOUSE = "house"
ORIGIN_MACHINE_MADE = "machine_made"  # camera descriptions
ORIGIN_EXTERNAL = "external"  # web, Miss Library, wiki, work round
_ORIGIN_RANK = {ORIGIN_HOUSE: 0, ORIGIN_MACHINE_MADE: 1, ORIGIN_EXTERNAL: 2}
TOOL_ORIGIN: dict[str, str] = {  # a result of these tools raises the turn's origin
    "web_search": ORIGIN_EXTERNAL,
    "søk_nett": ORIGIN_EXTERNAL,
    "nettsøk": ORIGIN_EXTERNAL,  # Mechanic's web search
    "library": ORIGIN_EXTERNAL,
    "spør_miss_library_online": ORIGIN_EXTERNAL,
    "camera": ORIGIN_MACHINE_MADE,
    "kamera": ORIGIN_MACHINE_MADE,
}
SOURCE_ORIGIN: dict[str, str] = {"work_round": ORIGIN_EXTERNAL}  # content that arrives as the prompt itself


def stricter(a: str, b: str) -> str:
    """The stricter of two origins (unknown counts as outside text — fail closed)."""
    return a if _ORIGIN_RANK.get(a, 2) >= _ORIGIN_RANK.get(b, 2) else b


# ── identities ───────────────────────────────────────────────────────────────
KARE = "kare"  # KTSB's own jobs: reflection, dev meeting, dev slot
FRIGATE = "frigate"  # the camera user's own pipe
SYSTEM_JOBS = {KARE: "kare", FRIGATE: "kare"}  # identity → role
NETWORKS = ("local", "vpn", "external")


@dataclass(frozen=True)
class ToolContext:
    rid: str = ""
    user_id: str = ""  # "" = nobody known (no context): the identity step refuses everything
    role: str = "stranger"
    network: str = "external"
    vpn_access: str = "local_only"
    node_locked: bool = False
    source: str = "unknown"
    origin: str = ORIGIN_EXTERNAL


STRICTEST = ToolContext()
_CTX: contextvars.ContextVar[ToolContext | None] = contextvars.ContextVar("ktsb_tool_context", default=None)


_ROLE_ERROR_SAID = False


def _role_of(user_id: str) -> tuple[str, str]:
    """(role, vpn_access) for a user id — from the user store; unknown → stranger, local only (fail closed)."""
    if user_id in SYSTEM_JOBS:
        return SYSTEM_JOBS[user_id], "full_access"
    try:
        from kaare_core.users import store  # noqa: PLC0415 — pulls in crypto

        uid = store.resolve_request_user(user_id)
        if store.is_system_identity(uid):
            return store.SYSTEM_IDENTITIES[uid]["role"], "full_access"
        rec = store.get_user(uid) or {}
        role = rec.get("role") or "stranger"
        return role, rec.get("vpn_access") or "local_only"
    except Exception as e:  # the store unreadable → the strictest answer, said once in the log
        global _ROLE_ERROR_SAID
        if not _ROLE_ERROR_SAID:
            _ROLE_ERROR_SAID = True
            _log.error("[ACCESS] user store unreadable in this process (%s) — every request is a stranger here", e)
        return "stranger", "local_only"


def make(*, rid: str, user_id: str, network: str = "local", node_locked: bool = False, source: str = "user",
         origin: str | None = None, test_role: str | None = None, test_vpn_access: str | None = None) -> ToolContext:
    """A context for one request. Role and VPN access always come from the user store — `test_*` exist for tests only
    and are never passed by product code."""
    if test_role:
        r, v = test_role, "full_access"
    else:
        r, v = _role_of(user_id) if user_id else ("stranger", "local_only")
    return ToolContext(
        rid=rid or "", user_id=user_id or "", role=test_role or r,
        network=network if network in NETWORKS else "external", vpn_access=test_vpn_access or v,
        node_locked=bool(node_locked), source=source or "unknown",
        origin=origin or SOURCE_ORIGIN.get(source or "", ORIGIN_HOUSE),
    )


def enter(ctx: ToolContext) -> contextvars.Token:
    """Set the context where a request enters. Keep the token and `leave(token)` when the request ends. Entered again
    within the same turn, the origin never goes down (the stricter one stays)."""
    before = current() if _CTX.get() is not None else None
    if before is not None and before.rid == ctx.rid and stricter(before.origin, ctx.origin) != ctx.origin:
        ctx = replace(ctx, origin=before.origin)  # the same turn (same RID) never goes down; a new RID starts fresh
    return _CTX.set(ctx)


@contextlib.contextmanager
def scope():
    """Whatever context is entered inside, the task gets its own back on exit — a long-lived task (Jang's loop, the
    night sequence, the timer loop) runs each cycle in its own scope, so one cycle's outside text never reaches the next."""
    tok = _CTX.set(_CTX.get())
    try:
        yield
    finally:
        _CTX.reset(tok)


def bound(fn):
    """`fn` bound to the current context — for `loop.run_in_executor`, which (unlike asyncio.to_thread) does not
    carry contextvars into the thread."""
    snapshot = contextvars.copy_context()
    return lambda *a, **kw: snapshot.run(fn, *a, **kw)


def leave(token: contextvars.Token) -> None:
    try:
        _CTX.reset(token)
    except ValueError:  # another task's token — the context dies with that task anyway
        pass


def system(identity: str = KARE, *, rid: str = "", source: str = "") -> contextvars.Token:
    """Context for one of KTSB's own jobs (reflection, dev meeting, dev slot, the camera user)."""
    return enter(make(rid=rid, user_id=identity, network="local", source=source or identity))


# A turn's tool calls run as parallel tasks, each with a COPY of the context: a raise inside one copy would not reach
# the rest of the turn. So the raised origin is kept per RID here (bounded, oldest out), and every copy reads it.
_RAISED: OrderedDict[str, str] = OrderedDict()
_RAISED_MAX = 4096
_raised_lock = threading.Lock()


def _raised(rid: str) -> str:
    with _raised_lock:
        return _RAISED.get(rid, ORIGIN_HOUSE) if rid else ORIGIN_HOUSE


def current() -> ToolContext:
    """The request's context, with its origin as raised anywhere in the turn; none set = the strictest one."""
    ctx = _CTX.get()
    if ctx is None:
        return STRICTEST
    o = stricter(ctx.origin, _raised(ctx.rid))
    return ctx if o == ctx.origin else replace(ctx, origin=o)


def observe(tool_name: str) -> None:
    """A tool result entered the turn: raise the origin by what the tool brings in (never lowers it)."""
    ctx = _CTX.get()
    o = TOOL_ORIGIN.get(tool_name)
    if ctx is None or not o:
        return
    if ctx.rid:
        with _raised_lock:
            _RAISED[ctx.rid] = stricter(_RAISED.get(ctx.rid, ORIGIN_HOUSE), o)
            _RAISED.move_to_end(ctx.rid)
            while len(_RAISED) > _RAISED_MAX:
                _RAISED.popitem(last=False)
    if stricter(ctx.origin, o) != ctx.origin:
        _CTX.set(replace(ctx, origin=o))


HEADERS = ("X-KTSB-RID", "X-KTSB-User", "X-KTSB-Network", "X-KTSB-Node-Locked", "X-KTSB-Source", "X-KTSB-Origin")


def headers(ctx: ToolContext | None = None) -> dict[str, str]:
    """The context for a call to another KTSB service (the HA gateway). The receiver re-reads role and VPN access
    from the user store; it never trusts a role sent along."""
    c = ctx or current()
    return {"X-KTSB-RID": c.rid, "X-KTSB-User": c.user_id, "X-KTSB-Network": c.network,
            "X-KTSB-Node-Locked": "1" if c.node_locked else "0", "X-KTSB-Source": c.source, "X-KTSB-Origin": c.origin}


def origin_from_headers(h: Any) -> str | None:
    """The origin a KTSB service sends along (X-KTSB-Origin) — only behind the service key; None when nothing is sent.
    An unknown value counts as outside text. The caller only ever RAISES its origin with it (`stricter`)."""
    try:
        from kaare_core import service_auth  # noqa: PLC0415 — reads the key file

        if h is None or not service_auth.is_service_request(h):
            return None
    except Exception:
        return None
    o = h.get("X-KTSB-Origin") or h.get("x-ktsb-origin") or ""
    if not o:
        return None
    return o if o in _ORIGIN_RANK else ORIGIN_EXTERNAL


def from_headers(h: Any) -> ToolContext:
    """The receiving side of `headers()`. Counts only behind KTSB's service key (checked here, so no caller can forget
    it); no key or no user header = the strictest context."""
    try:
        from kaare_core import service_auth  # noqa: PLC0415 — reads the key file

        if h is None or not service_auth.is_service_request(h):
            return STRICTEST
    except Exception as e:
        _log.error("[ACCESS] service key check failed: %s — strictest", e)
        return STRICTEST
    get = lambda k: h.get(k) or h.get(k.lower()) or ""  # noqa: E731
    user = get("X-KTSB-User")
    if not user:
        return STRICTEST
    return make(rid=get("X-KTSB-RID"), user_id=user, network=get("X-KTSB-Network") or "external",
                node_locked=get("X-KTSB-Node-Locked") == "1", source=get("X-KTSB-Source") or "unknown",
                origin=stricter(get("X-KTSB-Origin") or ORIGIN_EXTERNAL, ORIGIN_HOUSE))


# ── non-tool actions: the tool permission each one stands for ─────────────────
HA_WRITE = "ha_write"  # a Home Assistant action through the gateway (args: action, entity_id) — see _ha_equivalent
FASTPATH = "fastpath"  # the fastpath's HA action: the same mapping as HA_WRITE
MQTT = "fastpath_mqtt"  # a device command over MQTT → ha_control turn_on
CLOUD = "cloud"  # the paid cloud model (trigger words, Miss Library online) → library online
TIMER_FIRE = "timer_fire"  # args: the stored tool call → that tool, under the owner's context of today
NOTIFY = "notify"  # a push to the user's own phone
SPEECH = "speech_out"  # the reply spoken on a speaker
VOLUME = "volume"  # speaker volume for the reply
DISPLAY = "display"  # a picture/card sent to a screen (the tool that chose it was decided already)
_OUTPUT_ACTIONS = frozenset({NOTIFY, SPEECH, VOLUME, DISPLAY})
_NO_PHONE_ROLES = frozenset({"stranger", "household"})  # system identities: nobody's phone to push to


_HA_READS = frozenset({"get_state", "get_temperature"})
_HA_CONTROL_LIKE = frozenset({"open", "close", "set_temperature"})  # gateway actions without their own enum value


def _ha_equivalent(args: dict) -> tuple[str, dict]:
    """A gateway / fastpath HA action → the tool permission it stands for: reads → ha_read; open/close/temperature →
    «may control devices» (ha_control turn_on); light and media actions → ha_control <action>, as offered."""
    action = str(args.get("action") or "")
    if action in _HA_READS:
        return "ha_read", {}
    if action in _HA_CONTROL_LIKE:
        return "ha_control", {"action": "turn_on", "entity_id": args.get("entity_id", "")}
    return "ha_control", {"action": action or "turn_on", "entity_id": args.get("entity_id", "")}


# Action aliases the dispatcher accepts beside the enum value it offers (executor: note «add» = «write»). The gate
# decides on the value the dispatcher will run, so an alias is never stricter or looser than its enum value.
ACTION_ALIASES: dict[str, dict[str, str]] = {"note": {"add": "write"}, "notat": {"add": "write"}}


def _equivalent(name: str, args: dict) -> tuple[str, dict]:
    alias = ACTION_ALIASES.get(name, {}).get(str(args.get("action") or ""))
    if alias:
        return name, {**args, "action": alias}
    if name in (HA_WRITE, FASTPATH):
        return _ha_equivalent(args)
    if name == MQTT:
        return "ha_control", {"action": "turn_on"}
    if name == CLOUD:
        return "library", {"action": "online"}
    if name == TIMER_FIRE:
        return str(args.get("tool") or "ha_control"), dict(args.get("args") or {"action": args.get("action", "")})
    return name, args


# ── step 2: role ─────────────────────────────────────────────────────────────
_ANY = "*"
# KTSB's own jobs (role «kare»): reading, thinking, Kåre's own notes and proposals — never a device, the cloud, a
# speaker, a timer or a restart. Tool → actions (`*` = every action).
KARE_TOOLS: dict[str, frozenset[str]] = {
    "ha_read": frozenset({_ANY}), "ha_control": frozenset({"ha_history"}), "get_weather": frozenset({_ANY}),
    "web_search": frozenset({_ANY}), "nettsøk": frozenset({_ANY}),
    "library": frozenset({"search", "fetch_article", "fetch_table", "law", "fetch_url", "recipe"}),
    "memory": frozenset({_ANY}), "hukommelse": frozenset({_ANY}), "search_argus": frozenset({_ANY}),
    "søk_argus": frozenset({_ANY}), "inner_thoughts": frozenset({_ANY}), "thought_history": frozenset({_ANY}),
    "read_meeting": frozenset({_ANY}), "reason_freely": frozenset({_ANY}), "self_trace": frozenset({_ANY}),
    "self_image": frozenset({_ANY}), "selvbilde": frozenset({_ANY}), "note": frozenset({_ANY}),
    "notat": frozenset({_ANY}), "world": frozenset({_ANY}), "user_profile": frozenset({"read"}),
    "household": frozenset({"get_status"}), "view_images": frozenset({_ANY}), "kare_image": frozenset({_ANY}),
    "dev_proposals": frozenset({_ANY}), "write_reflex": frozenset({"list"}),
    "camera": frozenset({"snapshot", "events", "frigate", "list", "analyze", "show_event", "last_seen", "episodes",
                         "episode", "stationary"}),
    "media": frozenset({"plex_sessions", "plex_history", "plex_search", "plex_library", "plex_episodes", "plex_clients",
                        "plex_skipped", "radio_status"}),
    "timer": frozenset({"clock", "list"}), "announce": frozenset({"list_display"}),
    "mechanic": frozenset({_ANY}),
    # Mechanic's own read-only tools (its shell guard keeps them read-only, R-SIKK-06)
    "shell": frozenset({_ANY}), "utforsk": frozenset({_ANY}), "inspiser": frozenset({_ANY}),
    "sandkasse": frozenset({_ANY}),
}
MECHANIC_TOOLS = frozenset({"shell", "utforsk", "inspiser", "sandkasse", "hukommelse", "søk_argus", "nettsøk"})
MECHANIC_ROLES = frozenset({"admin", "kare"})  # plus every role given the «mechanic» tool under Tools


def offered_tool_actions(tools: list) -> dict[str, set[str] | None]:
    """Tool name → allowed action values (None = the tool has no action enum) for exactly the tools offered."""
    offered: dict[str, set[str] | None] = {}
    for tool in tools or []:
        fn = tool.get("function", {})
        action = fn.get("parameters", {}).get("properties", {}).get("action", {})
        offered[fn.get("name", "")] = set(action["enum"]) if "enum" in action else None
    return offered


def _role_allows(ctx: ToolContext, name: str, args: dict) -> bool:
    action = args.get("action")
    if ctx.role == "kare":
        acts = KARE_TOOLS.get(name)
        return bool(acts) and (_ANY in acts or action is None or str(action) in acts)
    from kaare_core import config  # noqa: PLC0415 — import cycle

    offered = offered_tool_actions(config.get_tools_for_role(ctx.role))
    if name in MECHANIC_TOOLS:
        return ctx.role in MECHANIC_ROLES or "mechanic" in offered
    if name not in offered:
        return False
    allowed = offered[name]
    return allowed is None or action is None or str(action) in allowed


def _goes_to_cloud(name: str, args: dict) -> bool:
    return (name == "library" and str(args.get("action") or "") == "online") or name == "spør_miss_library_online"


def _cloud_enabled() -> bool:
    """Settings → LLM / Models → Cloud LLM (llm.yaml cloud.enabled), through the existing accessor."""
    from kaare_core import config  # noqa: PLC0415 — import cycle

    return bool(config.get_llm_config("cloud").get("enabled", True))


# ── step 3: network ──────────────────────────────────────────────────────────
DEVICE_WRITE: dict[str, frozenset[str]] = {  # what «AI only» VPN access may not do off the home network
    "ha_control": frozenset({_ANY}),  # every action but the history (_DEVICE_READ)
    "media": frozenset({_ANY}), "announce": frozenset({_ANY}), "restart_docker_container": frozenset({_ANY}),
    "timer": frozenset({"set"}),
}
_DEVICE_READ = {"ha_control": frozenset({"ha_history"}), "media": KARE_TOOLS["media"],
                "announce": frozenset({"list_display"})}


def _is_device_write(name: str, args: dict) -> bool:
    acts = DEVICE_WRITE.get(name)
    if not acts:
        return False
    action = str(args.get("action") or "")
    if action in _DEVICE_READ.get(name, frozenset()):
        return False
    if name == "timer" and action == "set":
        return bool(args.get("ha_payload") or args.get("ha_action"))
    return _ANY in acts or action in acts


# ── step 4: node lock ────────────────────────────────────────────────────────
LOCKED_TOOLS: frozenset[str] = frozenset()  # filled by kaare_core.tools.executor at import (its own list)
GLOBAL_LIST_TOOLS: frozenset[str] = frozenset({"note", "notat"})


def register_locked_tools(names: frozenset[str]) -> None:
    global LOCKED_TOOLS
    LOCKED_TOOLS = frozenset(names)


def _node_lock_allows(ctx: ToolContext, name: str, args: dict) -> bool:
    if not ctx.node_locked:
        return True
    if name in LOCKED_TOOLS:
        return False
    if name in GLOBAL_LIST_TOOLS:
        try:
            from kaare_core.users.profile_manager import get_unlock_config  # noqa: PLC0415

            return bool(get_unlock_config(ctx.user_id).get("global_lists", False))
        except Exception:
            return False
    return True


# ── step 5: origin (P157 F) ──────────────────────────────────────────────────
# EXTERNAL (web, Miss Library, wiki, work round): an ALLOW list — read actions + a marked note.
EXTERNAL_ALLOW: dict[str, frozenset[str]] = {
    "ha_read": frozenset({_ANY}), "ha_control": frozenset({"ha_history"}), "web_search": frozenset({_ANY}),
    "get_weather": frozenset({_ANY}),
    "library": frozenset({"search", "fetch_article", "fetch_table", "law", "fetch_url", "recipe"}),
    "timer": frozenset({"clock", "list", "cancel", "ack"}), "read_meeting": frozenset({_ANY}),
    "memory": frozenset({"search", "fetch_unverified", "fetch_stm", "count_turns"}), "search_argus": frozenset({_ANY}),
    "inner_thoughts": frozenset({_ANY}), "self_image": frozenset({"read"}),
    "world": frozenset({"read", "read_var", "list_vars"}), "user_profile": frozenset({"read"}),
    "note": frozenset({"read", "write"}), "reason_freely": frozenset({_ANY}), "thought_history": frozenset({_ANY}),
    "self_trace": frozenset({_ANY}), "camera": KARE_TOOLS["camera"], "view_images": frozenset({_ANY}),
    "media": KARE_TOOLS["media"], "announce": frozenset({"list_display"}), "write_reflex": frozenset({"list"}),
    "dev_proposals": frozenset({"list"}), "household": frozenset({"get_status"}),
    # Mechanic's own tools are read-only by its guard; Kåre's «mechanic» tool is refused after outside text.
    "shell": frozenset({_ANY}), "utforsk": frozenset({_ANY}), "inspiser": frozenset({_ANY}),
    "hukommelse": frozenset({_ANY}), "søk_argus": frozenset({_ANY}), "nettsøk": frozenset({_ANY}),
}
# MACHINE-MADE (camera text): a DENY list — what would send data out or write the profile / self-image / world / verdicts.
MACHINE_MADE_DENY: dict[str, frozenset[str]] = {
    "library": frozenset({"online"}),
    "user_profile": frozenset({"update", "update_house", "set_field", "edit", "delete", "curiosity"}),
    "self_image": frozenset({"update", "edit", "delete"}),
    "world": frozenset({"update_field", "add", "delete", "edit", "set_var", "delete_var"}),
    "memory": frozenset({"confirm"}), "kare_image": frozenset({_ANY}), "web_search": frozenset({_ANY}),
    "nettsøk": frozenset({_ANY}),
    "timer": frozenset({"set"}),  # its stored prompt would come back later as a turn of its own (s06 R12-1)
}


def _origin_allows(ctx: ToolContext, name: str, args: dict) -> bool:
    if ctx.origin == ORIGIN_HOUSE:
        return True
    action = str(args.get("action") or "")
    if ctx.origin == ORIGIN_MACHINE_MADE:
        denied = MACHINE_MADE_DENY.get(name, frozenset())
        return not (_ANY in denied or action in denied)
    allowed = EXTERNAL_ALLOW.get(name)  # external, or an unknown origin (fail closed)
    if not allowed or not (_ANY in allowed or action in allowed or not action):
        return False
    if name in ("note", "notat") and action == "write":
        listname = str(args.get("list_name") or args.get("liste") or "")
        return listname.strip().lower() == "kare"  # only Kåre's own list, stored as outside text
    return True


# ── the decision ─────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Decision:
    allowed: bool
    step: str  # "" when allowed; identity | role | network | node_lock | origin | error
    text: str = ""  # plain words for the user (refusals only)

    def __bool__(self) -> bool:
        return self.allowed


def _label(name: str, args: dict) -> str:
    action = args.get("action") if isinstance(args, dict) else None
    return f"{name} {action}" if action else name


def _refusal(step: str, ctx: ToolContext, name: str, args: dict, lang: str) -> str:
    from kaare_core.tools.i18n import t  # noqa: PLC0415 — i18n is large; only a refusal needs it

    what = _label(name, args)
    if step == "origin":
        src = t("gate_src_camera" if ctx.origin == ORIGIN_MACHINE_MADE else "gate_src_web", lang)
        key = "gate_origin_background" if ctx.role == "kare" or ctx.source in _BACKGROUND else "gate_origin_ask"
        return t(key, lang, action=what, src=src)
    if step == "role" and ctx.role == "kare":
        return t("gate_role_kare", lang, action=what)
    if step == "network" and ctx.vpn_access == "local_only":
        return t("gate_network_local_only", lang, action=what)
    return t(f"gate_{step}", lang, action=what, role=ctx.role)


def _household_lang() -> str:
    """A refusal without a turn language speaks the household's language."""
    from kaare_core.tools.i18n import get_lang  # noqa: PLC0415

    return get_lang("global")


_BACKGROUND = frozenset({"work_round", "reflection", "dev_meeting", "dev_slot", "self_timer", "timer", "jing", "jang",
                         "inner_voice", "nightjob"})


def _write(ctx: ToolContext, name: str, args: dict, d: Decision) -> None:
    try:
        log_buffer.write(ACCESS_LOG, {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"), "rid": ctx.rid, "user": ctx.user_id, "role": ctx.role,
            "network": ctx.network, "source": ctx.source, "origin": ctx.origin, "action": _label(name, args),
            "allowed": d.allowed, "step": d.step,
        })
    except Exception as e:  # logging never decides anything (R-KODE-03)
        _log.error("[ACCESS] log failed: %s", e)


def decide(name: str, args: dict | None = None, *, ctx: ToolContext | None = None, lang: str | None = None,
           log: bool = True) -> Decision:
    """The one decision. `name` = a tool name or one of the non-tool actions above; `args` = the call's arguments
    (`action` is what matters). Never raises: an error is a refusal («error»)."""
    c = ctx or current()
    a = args if isinstance(args, dict) else {}
    try:
        tool, targs = _equivalent(name, a)
        step = ""
        if not c.user_id:
            step = "identity"
        elif name in _OUTPUT_ACTIONS:  # the reply of a request that was decided: speech/volume/display for every role
            if name == NOTIFY and c.role in _NO_PHONE_ROLES:
                step = "role"
            elif c.network != "local" and c.vpn_access == "local_only":
                step = "network"
        else:
            if _goes_to_cloud(tool, targs) and not _cloud_enabled():
                step = "cloud_off"  # switched off by the admin: closed for every role, said as such (D5)
            elif not _role_allows(c, tool, targs):
                step = "role"
            elif c.network != "local" and (c.vpn_access == "local_only" or (
                    c.vpn_access == "ai_only" and _is_device_write(tool, targs))):
                step = "network"
            elif not _node_lock_allows(c, tool, targs):
                step = "node_lock"
            elif not _origin_allows(c, tool, targs):
                step = "origin"
        d = Decision(not step, step)
    except Exception as e:  # the gate never lets a call through on its own error
        _log.error("[ACCESS] rid=%s decide(%s) failed: %s — refused", c.rid, name, e)
        d = Decision(False, "error")
    if not d.allowed:
        try:
            lng = lang or a.get("_lang") or _household_lang()
            d = Decision(False, d.step, _refusal(d.step, c, name, a, lng))
        except Exception:
            d = Decision(False, d.step, f"[{_label(name, a)}: not allowed ({d.step})]")
    if log:
        _write(c, name, a, d)
    return d
