"""The turn's language (P142, DT05-s02): decided once per turn, used by everything in it.

The language switch set only the system prompt and the «reply in X» line; the rest of the turn — KTSB's block markers and
notes, the tool descriptions, the tool results, the waiting phrase, the enforcer's retry note — kept the house's language,
and the model followed the bulk (an English question answered in Norwegian). Now one resolution, by code (R-KJERNE-30):

  1. the message's own language, when code is sure (`i18n.message_lang`);
  2. the user's recent messages (newest first) — a short follow-up («Eurovision 2026?») keeps the conversation's
     language — but only when that differs from the house's: a Norwegian history in a Norwegian house changes nothing, so
     a Norwegian user's prompt stays byte-identical (prefix cache);
  3. the user's own language setting;
  4. None = the house's language, as before.

Tool calls carry the result as the code-set `_lang` argument (like `_rid`); executors read it with `of_args`. Keys
starting with «_» never reach tool_calls.log, the tool trace or the model.
"""

from __future__ import annotations

from collections.abc import Iterable

from kaare_core.tools.i18n import get_lang, get_user_lang_override, message_lang

_SCAFFOLD_LANGS = ("nb", "en", "de")  # the languages KTSB's own texts (t()) exist in


def household_lang() -> str:
    """The installation's language (Settings → kare_language), as the scaffolding uses it."""
    return get_lang("global")


def turn_language(user_id: str, text: str, recent_user_texts: Iterable[str] = ()) -> str | None:
    """This turn's language, or None for «the house's». Never raises."""
    try:
        sure = message_lang(text)
        if sure:
            return sure
        for prev in recent_user_texts or ():
            found = message_lang(prev)
            if found:
                if found != household_lang():
                    return found
                break  # the conversation is in the house's language: as before
        return get_user_lang_override(user_id)
    except Exception:
        return None


def recent_texts(stm, user_id: str, n: int = 4) -> list[str]:
    """The user's last n messages from the STM, newest first ([] on any failure)."""
    try:
        return [p[0] for p in reversed(stm.get_dialog_pairs(user_id=user_id, n=n))]
    except Exception:
        return []


def of_args(arguments: dict, fallback=None) -> str:
    """The language a tool answers in: the turn's (code-set `_lang`), else the user's setting — read through the
    caller's own `get_lang` when it passes it (`fallback`), so a module's lookup stays the one place it is read."""
    lang = str((arguments or {}).get("_lang") or "")
    if lang in _SCAFFOLD_LANGS:
        return lang
    return (fallback or get_lang)((arguments or {}).get("_user_id", "global"))
