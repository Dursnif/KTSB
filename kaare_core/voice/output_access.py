"""The voice bridge's way into the one decision (P120-u01 E4, R-KJERNE-44): speech and volume out of a speaker pass
`kaare_core.access.decide` with the caller's context before anything plays. No rule lives here — this module only
builds the context where a request enters the bridge and asks the gate; it exists as a plain module because the bridge
itself loads speech models and cannot be imported in a test.

Two entrances:
  - `for_request(headers, volume=…)` — POST /speak from another KTSB service (announce, timers, notify): the context
    comes in the X-KTSB-* headers, counted only behind the service key (`access.from_headers`); none = the strictest.
  - `for_voice_turn(rid=…, user_id=…, node_locked=…)` — the bridge's own voice turn: the reply goes back to the person
    who spoke at this node, on the home network.
Ducking (lowering other players while the reply plays) is part of a speech that was decided — not a decision of its own.
"""

from __future__ import annotations

from typing import Any

from kaare_core import access


def _first_no(ctx: access.ToolContext, volume: float | None, lang: str | None) -> access.Decision:
    d = access.decide(access.SPEECH, {}, ctx=ctx, lang=lang)
    if d and volume is not None:
        d = access.decide(access.VOLUME, {"volume": volume}, ctx=ctx, lang=lang)
    return d


def for_request(headers: Any, *, volume: float | None = None, lang: str | None = None
                ) -> tuple[access.ToolContext, access.Decision]:
    """The context of a /speak call and the gate's answer for speech (and the volume, when one is asked for)."""
    ctx = access.from_headers(headers)
    return ctx, _first_no(ctx, volume, lang)


def for_voice_turn(*, rid: str, user_id: str, node_locked: bool = False, lang: str | None = None
                   ) -> tuple[access.ToolContext, access.Decision]:
    """The bridge's own voice turn: the speaker as identified (or the node's system identity), at home."""
    ctx = access.make(rid=rid, user_id=user_id, network="local", node_locked=node_locked, source="voice")
    return ctx, _first_no(ctx, None, lang)


def refusal(d: access.Decision) -> dict:
    """The reply for a refused speech — the same shape as the HA gateway's (a reply with plain words, not an error)."""
    return {"status": "refused", "step": d.step, "text": d.text}
