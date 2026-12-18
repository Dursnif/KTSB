# /kaare/adapters/llm_adapter.py

import asyncio
import base64
import contextlib
import contextvars
import fcntl
import glob as _glob
import io
import json
import logging
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import yaml
from PIL import Image

from kaare_core import log_buffer
from kaare_core.config import apply_agent_pool, get_service, pool_call_options
from kaare_core.config import filter_tools_by_tier_ceiling as _filter_tools_by_tier_ceiling
from kaare_core.config import get_capability_map as _get_capability_map
from kaare_core.config import get_local_tz as _get_local_tz
from kaare_core.config import get_model as _get_model
from kaare_core.config import get_tool_permissions as _get_tool_permissions
from kaare_core.context_builder import build_situational_context as _build_situational_context
from kaare_core.llm_fallback import (
    activate_fallback,
    deactivate_fallback,
    increment_turn,
    is_fallback_active,
    should_retry_main,
    update_last_failure,
)
from kaare_core.llm_url import vllm_url as _vllm_url  # DT05 fix: the one vLLM address builder
from kaare_core.memory import knowledge_store as _ks
from kaare_core.memory import memory_prompt as _memory_prompt
from kaare_core.model_lock import lock_agent_pool, pool_order
from kaare_core.ollama_tool_rescue import post_chat
from kaare_core.paths import ktsb_root
from kaare_core.think_strip import strip_think_block
from kaare_core.tools.agenda import agenda_prompt_line as _agenda_prompt_line
from kaare_core.tools.household_state import household_mode_block as _household_mode_block
from kaare_core.tools.i18n import get_lang, get_speech_lang, get_user_lang_override, t
from kaare_core.tools.think_cache import extract_conclusion, log_think
from kaare_core.users import store as _store
from kaare_core.users import user_knowledge as _user_knowledge
from kaare_core.users.profile_manager import (
    format_household_block,
    get_all_household_visible,
    get_display_name,
    get_profile_prompt_top,
    get_recent_observations,
)

logger = logging.getLogger(__name__)

_LLM_CALLS_LOG = f"{ktsb_root()}/logs/llm_calls.log"
GPU_LOCK_PATH = f"{ktsb_root()}/runtime/gpu.lock"

# Serializes concurrent ask_llm / ask_llm_with_tools calls to vLLM.
# Lazy-initialized because asyncio.Lock() requires a running event loop.
_kare_lock: asyncio.Lock | None = None


def _get_kare_lock() -> asyncio.Lock:
    global _kare_lock
    if _kare_lock is None:
        _kare_lock = asyncio.Lock()
    return _kare_lock


# Background work on the main model that must not hold _kare_lock (a user never waits for the camera — P144-s06c), but
# that low-priority callers (the reflection, source="jang") must wait for: a whole camera episode analysis, or one camera
# call to a role that runs on the main model. Order: user > camera > reflection (2026-11-05). One event loop, so a
# plain counter is enough.
_main_model_background = 0


@contextlib.contextmanager
def main_model_background_work():
    """Mark background work on the main model while the block runs. Never blocks; nests."""
    global _main_model_background
    _main_model_background += 1
    try:
        yield
    finally:
        _main_model_background -= 1


def main_model_background_busy() -> bool:
    """True while camera work runs on the main model; the reflection then defers to its next tick."""
    return _main_model_background > 0


def _runs_on_main_model(cfg: dict) -> bool:
    main = (CFG.get("default") or {}).get("base_url") or ""
    return bool(main) and (cfg.get("base_url") or "").rstrip("/") == main.rstrip("/")


async def _try_acquire_kare_lock_nowait() -> bool:
    """
    Attempts to acquire _kare_lock without waiting. Returns True if acquired.

    Safe under asyncio's single-threaded cooperative scheduling: nothing else can run
    between the .locked() check and the acquire() call below (no `await` in between),
    so there is no TOCTOU race even though this isn't a true atomic try-lock primitive.

    Used only for low-priority background callers (source="jang", see P93) that must
    back off instead of queueing behind a live user request.
    """
    lock = _get_kare_lock()
    if lock.locked():
        return False
    await lock.acquire()
    return True


_current_rid: contextvars.ContextVar[str] = contextvars.ContextVar("current_rid", default="")
_current_source: contextvars.ContextVar[str] = contextvars.ContextVar("current_source", default="")


def _kare_is_busy() -> bool:
    """
    Sjekker om GPU-gate-låsen er holdt av proxyen.
    Bruker ikke-blokkerende flock — returnerer umiddelbart.
    Fanger opp alle requests som går gjennom proxyen (inkl. Frigate via proxy).
    """
    try:
        with open(GPU_LOCK_PATH) as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False  # Låsen var fri → kare er ledig
    except FileNotFoundError:
        return False  # Ingen lås-fil = ingen proxy kjører (f.eks. Docker) → ledig
    except OSError:
        return True  # Låsen holdes → kare er opptatt


# -------------------------------------------------
# Config
# -------------------------------------------------

CFG_PATH = f"{ktsb_root()}/configs/llm.yaml"
CFG = apply_agent_pool(yaml.safe_load(Path(CFG_PATH).read_text(encoding="utf-8")))


# -------------------------------------------------
# Personlighet
# Laster personality_core.md (kjerne) og alle varianter i configs/personalities/
# ved oppstart — ingen disk-I/O per request, kun dict-lookup.
# Rekkefølge: kjerne → adferd → lokasjon → tid → tekniske instruksjoner.
# -------------------------------------------------


def _load_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as _f:
            return _f.read().strip()
    except Exception:
        return ""


_PERSONALITY_CORES: dict[str, str] = {
    "nb": _load_text(f"{ktsb_root()}/configs/personality_core.md"),
    "en": _load_text(f"{ktsb_root()}/configs/personality_core_en.md"),
    "de": _load_text(f"{ktsb_root()}/configs/personality_core_de.md"),
}
_PERSONALITY_CORES_LETVEKT: dict[str, str] = {
    "nb": _load_text(f"{ktsb_root()}/configs/personality_core_letvekt.md"),
    "en": _load_text(f"{ktsb_root()}/configs/personality_core_letvekt_en.md"),
    "de": _load_text(f"{ktsb_root()}/configs/personality_core_letvekt_de.md"),
}
_PERSONALITY_CORES_MINIMAL: dict[str, str] = {
    "nb": _load_text(f"{ktsb_root()}/configs/personality_core_minimal.md"),
    "en": _load_text(f"{ktsb_root()}/configs/personality_core_minimal_en.md"),
    "de": _load_text(f"{ktsb_root()}/configs/personality_core_minimal_de.md"),
}


def _get_personality_core(lang: str, mode: str) -> str:
    lang_key = lang if lang in ("nb", "en", "de") else "en"
    if mode == "minimal":
        return _PERSONALITY_CORES_MINIMAL.get(lang_key) or _PERSONALITY_CORES_MINIMAL["en"]
    if mode == "letvekt":
        return _PERSONALITY_CORES_LETVEKT.get(lang_key) or _PERSONALITY_CORES_LETVEKT["en"]
    return _PERSONALITY_CORES.get(lang_key) or _PERSONALITY_CORES["en"]


_PERSONALITY_MODE = "standard"
_PERSONALITY_CORE = _PERSONALITY_CORES["nb"]

# Laster alle adferds-varianter fra configs/personalities/*.md ved oppstart
_PERSONALITIES: dict[str, str] = {}
for _p in _glob.glob(f"{ktsb_root()}/configs/personalities/*.md"):
    _key = os.path.splitext(os.path.basename(_p))[0]
    _text = _load_text(_p)
    if _text:
        _PERSONALITIES[_key] = _text

# Fallback: gammel personality_behavior.md hvis ingen varianter finnes
_PERSONALITY_BEHAVIOR_FALLBACK = _load_text(f"{ktsb_root()}/configs/personality_behavior.md")
if not _PERSONALITIES and _PERSONALITY_BEHAVIOR_FALLBACK:
    _PERSONALITIES["standard"] = _PERSONALITY_BEHAVIOR_FALLBACK

# Language-specific personality variants — loaded at startup, no disk I/O per request
_PERSONALITIES_EN: dict[str, str] = {}
_PERSONALITIES_DE: dict[str, str] = {}
for _name in ("standard", "barnevennlig", "detaljert", "formell"):
    _t = _load_text(f"{ktsb_root()}/configs/personalities/{_name}_en.md")
    if _t:
        _PERSONALITIES_EN[_name] = _t
    _t = _load_text(f"{ktsb_root()}/configs/personalities/{_name}_de.md")
    if _t:
        _PERSONALITIES_DE[_name] = _t


def _get_personality_variant(variant: str, lang: str) -> str:
    """Return personality variant content in the given language, falling back to Norwegian."""
    lang_key = lang if lang in ("nb", "en", "de") else "nb"
    if lang_key == "en":
        return _PERSONALITIES_EN.get(variant) or _PERSONALITIES.get(variant, "")
    if lang_key == "de":
        return _PERSONALITIES_DE.get(variant) or _PERSONALITIES.get(variant, "")
    return _PERSONALITIES.get(variant, "")


_SETTINGS_PATH = f"{ktsb_root()}/configs/settings.yaml"
_LOKASJON_BLOKK: dict[str, str] = {"nb": "", "en": "", "de": ""}
_ASSISTANT_NAME_BLOKK: dict[str, str] = {"nb": "", "en": "", "de": ""}
_LANGUAGE_BLOKK = ""
_KARE_REMINDERS_MAX_CHARS = 2000  # fail-closed default if settings.yaml is missing/invalid

_KARE_LANGUAGE_MAP = {
    "nb": "Svar alltid på norsk.",
    "en": "Always reply in English.",
    "de": "Antworte immer auf Deutsch.",
    "fr": "Réponds toujours en français.",
    "es": "Responde siempre en español.",
    "sv": "Svara alltid på svenska.",
    "da": "Svar altid på dansk.",
    "nl": "Antwoord altijd in het Nederlands.",
    "fi": "Vastaa aina suomeksi.",
    "it": "Rispondi sempre in italiano.",
    "pl": "Odpowiadaj zawsze po polsku.",
    "pt": "Responde sempre em português.",
    "ru": "Всегда отвечай по-русски.",
    "zh": "始终用中文回答。",
    "ja": "常に日本語で返答してください。",
    "ar": "أجب دائماً باللغة العربية.",
}

_LANG_TAG_INSTRUCTION = (
    " End every reply with a tag on its own new line: [LANG:xx] where xx is the ISO code "
    "of the language you just replied in (e.g. [LANG:nb]). Never mention or explain this "
    "tag — it is stripped before the user sees your reply."
)


def _kare_lang_instruction(lang: str) -> str:
    base = _KARE_LANGUAGE_MAP.get(lang.lower().strip(), f"Always reply in {lang}.")
    return base + _LANG_TAG_INSTRUCTION


def _language_block_for(user_id: str = "", reply_lang: str | None = None) -> str:
    """Reply-language instruction: this turn's language when known (P142 language switch), else the user's own language
    if set, else the installation's kare_language (_LANGUAGE_BLOKK, any of the GUI languages)."""
    override = reply_lang or get_user_lang_override(user_id)
    return _kare_lang_instruction(override) if override else _LANGUAGE_BLOKK


def reply_language_line(code: str | None) -> str:
    """The code-built line right before the user's message (P142 language switch, beside the time — P105 6b): reply to
    THIS message in `code`. nb/en/de have their own text (written in that language); another GUI language uses its
    «always reply in …» sentence; None = the installation's language."""
    code = code or get_speech_lang()
    if code in ("nb", "en", "de"):
        return t("gen_reply_language_now", code)
    return _KARE_LANGUAGE_MAP.get(code, f"Reply in {code}.")


def _personality_core_for(user_id: str = "", reply_lang: str | None = None) -> str:
    """Core personality in this turn's language when known, else the user's own language if set — same mode as the
    installation. A custom (egendefinert) core exists in one language only and is used as is."""
    override = reply_lang or get_user_lang_override(user_id)
    if not override or _PERSONALITY_MODE == "egendefinert":
        return _PERSONALITY_CORE
    return _get_personality_core(override, _PERSONALITY_MODE)


try:
    _settings = yaml.safe_load(Path(_SETTINGS_PATH).read_text(encoding="utf-8"))
    _lok = _settings.get("location") or _settings.get("lokasjon", {})
    if _lok:
        _city = _lok.get("city") or _lok.get("sted", "")
        _postal = _lok.get("postal_code") or _lok.get("postnummer", "")
        _country = _lok.get("country") or _lok.get("land", "")
        _LOKASJON_BLOKK = {
            _l: t("llm_location_block", _l, city=_city, postal=_postal, country=_country)
            for _l in ("nb", "en", "de")
        }
    _aname = _settings.get("assistant_name", "").strip()
    if _aname:
        _ASSISTANT_NAME_BLOKK = {
            _l: t("llm_assistant_name_block", _l, name=_aname) for _l in ("nb", "en", "de")
        }
    _lang = _settings.get("kare_language") or _settings.get("language", "nb")
    _LANGUAGE_BLOKK = _kare_lang_instruction(_lang)
    _PERSONALITY_MODE = _settings.get("personality_mode", "standard")
    if _PERSONALITY_MODE == "egendefinert":
        _PERSONALITY_CORE = _load_text(
            f"{ktsb_root()}/configs/personality_core_custom.md"
        ) or _get_personality_core(_lang, "standard")
    else:
        _PERSONALITY_CORE = _get_personality_core(_lang, _PERSONALITY_MODE)
    _KARE_REMINDERS_MAX_CHARS = int(
        _settings.get("kare_reminders", {}).get("injection_max_chars", 2000)
    )
except Exception:
    pass


_WEEKDAYS: dict[str, list[str]] = {
    "nb": ["mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag"],
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "de": ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"],
}
_MONTHS: dict[str, list[str]] = {
    "nb": [
        "januar",
        "februar",
        "mars",
        "april",
        "mai",
        "juni",
        "juli",
        "august",
        "september",
        "oktober",
        "november",
        "desember",
    ],
    "en": [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ],
    "de": [
        "Januar",
        "Februar",
        "März",
        "April",
        "Mai",
        "Juni",
        "Juli",
        "August",
        "September",
        "Oktober",
        "November",
        "Dezember",
    ],
}


def _time_block(lang: str = "nb") -> str:
    """Returns current date and time using the timezone from settings.yaml."""
    return time_block(lang)


def time_block(lang: str = "nb") -> str:
    """Current date and time block (public: the chat path places it right before the new
    message instead of in the system prompt — P105 Phase 6b)."""
    now = datetime.now(
        tz=_get_local_tz()
    )  # live, not the reload-time copy: a GUI change applies at once (N16)
    days = _WEEKDAYS.get(lang, _WEEKDAYS["nb"])
    months = _MONTHS.get(lang, _MONTHS["nb"])
    day_name = days[now.weekday()]
    date_str = f"{now.day}. {months[now.month - 1]} {now.year}"
    time_str = now.strftime("%H:%M")
    return (
        t("llm_time_header", lang)
        + "\n"
        + t("llm_time_now", lang, day=day_name, date=date_str, time=time_str)
    )


def _load_kare_reminders(lang: str = "nb") -> str:
    """Kåre's own memory drawers for the prompt (P133 C3): lessons and resolved topics as prose
    (D3/D7), the kare list as a title index (D2), plus one line with how many dev-meeting agenda
    items are waiting (P118 T2-D18: agenda items themselves are never injected). Empty string
    when all are empty."""
    parts = []
    for build in (
        lambda: _memory_prompt.lessons_prompt(lang),
        lambda: _memory_prompt.resolved_prompt(lang),
        lambda: _memory_prompt.kare_index(_KARE_REMINDERS_MAX_CHARS, lang),
    ):
        try:
            parts.append(build())
        except Exception:
            pass
    try:
        parts.append(_agenda_prompt_line(lang))
    except Exception:
        pass
    return "\n\n".join(p for p in parts if p)


def _build_household_block() -> str:
    """Build the household members block from all users' household_visible sections.
    Loaded at startup and on reload. Returns empty string if no data."""
    try:
        all_visible = get_all_household_visible()
        return format_household_block(all_visible)
    except Exception:
        return ""


_HOUSEHOLD_BLOCK = _build_household_block()

_PERSONALITY_SELF_LIMIT = 20  # rows — matches the old ~3000-char/~20-observation cap


def _load_personality_self_block() -> str:
    """Ranked top-N self-observations from knowledge_store (P105 Fase 3 Step 3) —
    replaces the old module-level cache of personality_self.md capped to its last
    3000 chars. Queried fresh on every call instead of cached at import/reload
    time: this incidentally fixes a real staleness bug the old cache had (a
    self_image update via the tool never triggered reload_config(), so Kåre's own
    context kept showing the pre-update text until an unrelated reload happened —
    see P105 plan Phase log). SQLite reads here are sub-millisecond at this scale
    (see P105 Research), so no caching is needed."""
    rows = _ks.get_top_facts("personality", limit=_PERSONALITY_SELF_LIMIT)
    if not rows:
        return ""
    return "\n".join(f"- {r['content']}" for r in rows)


_WORLD_CTX_LIMIT = 40  # rows — bounded on purpose, unlike the old raw[:2000] byte
# slice that cut world.md mid-content regardless of what
# was actually important; ranking replaces truncation


def _render_world_ctx() -> str:
    """Ranked top-N world facts from knowledge_store (P105 Fase 3 Step 3) —
    replaces the old `raw[:2000]` byte-offset slice of world.md, which only ever
    showed the first ~17% of the file (2 of 16 sections) regardless of content.
    Variable rows ('var::' section prefix) are excluded — they were never part
    of this passive block even in the old world.md/world_vars.json split, only
    reachable via the world tool's read_var/list_vars actions on demand."""
    rows = _ks.get_top_facts("world", limit=_WORLD_CTX_LIMIT, exclude_section_prefixes=["var::"])
    if not rows:
        return ""
    lines = []
    last_cat = None
    for row in rows:
        section = row["section"] or "Notes"
        cat = section.split("::", 1)[0]
        if cat != last_cat:
            lines.append(f"\n## {cat}")
            last_cat = cat
        if "::" in section:
            field = section.split("::", 1)[1]
            lines.append(f"- {field}: {row['content']}")
        else:
            lines.append(row["content"])
    return "\n".join(lines).strip()


def _load_user_obs(user_id: str, lang: str = "nb") -> str:
    """
    Laster topp-seksjonen av brukerens observations.md til system-prompten.
    Alt over første '---'-linje = alltid inn. Ingen '---' = siste 14 dager.
    Myk grense: 1500 tegn — resten tilgjengelig via les_brukerprofil-tool.
    """

    if not user_id or user_id == "global":
        return ""
    path = Path(f"{ktsb_root()}/state/users/{user_id}/observations.md")
    if not path.exists():
        return ""
    try:
        content = path.read_text(encoding="utf-8").strip()
        if not content:
            return ""
        if "\n---\n" in content:
            top = content.split("\n---\n", 1)[0].strip()
        else:
            top = get_recent_observations(user_id, days=14)
        if not top:
            return ""
        if len(top) > 1500:
            top = top[:1500] + "\n[… mer tilgjengelig via les_brukerprofil]"
        return t("llm_obs_header", lang, user_id=user_id) + "\n" + top
    except Exception:
        return ""


def _load_user_profile_top(user_id: str) -> str:
    """Load prompt_top from user profile.yaml for system prompt injection."""
    if not user_id or user_id == "global":
        return ""
    try:
        return get_profile_prompt_top(user_id)
    except Exception:
        return ""


def _current_user_block(user_id: str, lang: str = "nb") -> str:
    """Return an unambiguous 'Du snakker nå med X' block for the active user."""
    if not user_id or user_id == "global":
        return ""
    try:
        name = get_display_name(user_id)
    except Exception:
        name = user_id
    return t("llm_current_user_header", lang) + "\n" + t("llm_current_user_line", lang, name=name)


def _build_role_age_block(role: str, lang: str = "nb") -> str:
    """Return a calibration block for child/teen users; empty for adult/admin."""
    if role == "child":
        return t("llm_role_age_child", lang)
    if role == "teen":
        return t("llm_role_age_teen", lang)
    return ""


def _load_user_knowledge(user_id: str, lang: str = "nb") -> str:
    """Inject settled butler knowledge about the user (written nightly by reflection meeting)."""
    if not user_id or user_id == "global":
        return ""
    try:
        content = _user_knowledge.read(user_id)  # J26: encrypted; session key only (interactive path)
        if not content:
            return ""
        if len(content) > 2000:
            content = content[:2000] + "\n[…]"
        return t("llm_user_knowledge_header", lang) + "\n" + content
    except Exception:
        return ""


def is_stranger(user_id: str) -> bool:
    """True for the untrusted system identity (unknown_user, or any user with role «stranger»).
    Made-up ids never reach here as themselves — /api/generate maps them to unknown_user
    (store.resolve_request_user) — while Kåre's own ids («kare», «global») stay trusted (P120)."""
    if user_id == "unknown_user":
        return True
    if not user_id or user_id in ("global", "kare"):
        return False
    try:
        rec = _store.get_user(user_id)
        return bool(rec and rec.get("role") == "stranger")
    except Exception:
        return False


def _tools_for_role(role: str, user_id: str) -> list:
    """The tools this user's role is offered (the same list the chat turn uses)."""
    # config imports tools.definitions — read per call
    from kaare_core.config import get_tools_for_role  # noqa: PLC0415

    return get_tools_for_role(role, user_id)


def _search_offer_block(user_id: str, lang: str = "nb") -> str:
    """P142 honesty (d): the owner's ask — answer from training honestly AND offer, in the same answer, to verify it with a
    search. Only for a role that has `web_search` (the child has only the local wiki; the library's «online» asks a cloud
    model, no source — neither is a search). The text depends only on the language: byte-stable per role and language, so
    the prefix cache holds between turns."""
    try:
        names = {str((tl.get("function") or {}).get("name") or "") for tl in _tools_for_role(_get_user_role(user_id), user_id)}
    except Exception:
        return ""
    return t("llm_search_offer", lang) if "web_search" in names else ""


def _get_user_role(user_id: str) -> str:
    """Fetch role from users.db for system prompt injection. Returns 'adult' on any error."""
    if not user_id or user_id == "global":
        return "adult"
    try:
        rec = _store.get_user(user_id)
        return (rec or {}).get("role", "adult")
    except Exception:
        return "adult"


def _build_not_connected_block(lang: str = "nb") -> str:
    """Names the integrations with no address entered (Home Assistant, Frigate), so the model does
    not claim to know rooms, sensors or cameras it has no source for (DT04 2.5, thread 9). '' when
    both are connected. Reads the in-memory services config only — no IO per prompt."""
    missing = [
        label
        for section, label in (("home_assistant", "Home Assistant"), ("frigate", "Frigate"))
        if not get_service(section, "url")
    ]
    if not missing:
        return ""
    return (
        t("llm_not_connected_header", lang)
        + "\n"
        + t("llm_not_connected", lang, names=" + ".join(missing))
    )


def _build_disabled_modules_block(lang: str = "nb") -> str:
    """Return a prompt block listing disabled agents/domains and Mechanic tool limits, or '' if everything is active."""
    disabled: list[str] = []

    _agent_labels = {
        "mechanic": "Mechanic",
        "library": "Miss Library",
        "image_edit": "bilderedigering",
    }
    for role, label in _agent_labels.items():
        if not CFG.get(role, {}).get("enabled", True):
            disabled.append(label)

    _domain_labels = {
        "home_assistant": "hjemmeautomatisering (Home Assistant)",
        "frigate": "kamera / Frigate",
        "weather": "vær",
    }
    domains = _get_capability_map().get("domains", {})
    for key, label in _domain_labels.items():
        if not domains.get(key, {}).get("enabled", True):
            disabled.append(label)

    parts: list[str] = []
    if disabled:
        names = ", ".join(disabled)
        parts.append(
            t("llm_disabled_modules_header", lang)
            + "\n"
            + t("llm_disabled_modules", lang, names=names)
        )

    # Mechanic tool-level awareness (only when Mechanic itself is enabled)
    if CFG.get("mechanic", {}).get("enabled", True):
        ps_perms = _get_tool_permissions().get("agent_tools", {}).get("mechanic", {})
        _tool_labels = {
            "utforsk": "utforsk (lese filer/kode)",
            "inspiser": "inspiser (logger/tjenester/ressurser)",
            "nettsøk": "nettsøk",
            "søk_argus": "søk_argus (systemlogg)",
            "shell": "shell (kjøre kommandoer)",
            "hukommelse": "hukommelse",
        }
        disabled_tools = [
            label for key, label in _tool_labels.items() if ps_perms.get(key) is False
        ]
        if disabled_tools:
            parts.append(
                t("llm_mechanic_disabled", lang)
                + "\n"
                + t("llm_mechanic_cannot_use", lang, tools=", ".join(disabled_tools))
            )

    return "\n\n".join(parts)


def _resolve_lang_dict(value: str | dict, lang: str) -> str:
    """Select the active-language variant from a {nb, en, de} dict, falling back to nb.
    Accepts a plain string too (legacy llm.yaml configs pre-dating per-language system prompts)."""
    if isinstance(value, dict):
        return value.get(lang) or value.get("nb", "")
    return value or ""


def _build_system(
    base: str | dict,
    personality: str = "standard",
    user_id: str = "",
    include_time: bool = True,
    relevant: str = "",
    reply_lang: str | None = None,
) -> str:
    """
    Kombiner kjerne, adferds-variant, lokasjon, nåværende tid og operasjonell
    system prompt fra llm.yaml.
    Nivåer (styres av _PERSONALITY_MODE):
      minimal/letvekt  → kun kjerne, ingen behavior, ingen personality_self
      standard         → kjerne + personality_self
      full             → kjerne + behavior + personality_self
      komplett         → kjerne + behavior + personality_self + world (topp-rangert, knowledge_store)
      egendefinert     → egendefinert kjerne + behavior + personality_self
    _time_block() sist — endres hvert minutt og ville ugyldiggjort KV-cache.
    include_time=False: the caller places the time itself (chat path, P105 Phase 6b —
    directly before the new message, after the replayed turns).
    reply_lang: this turn's language as code read it (P142 language switch) — core, behaviour and language block follow
    it; None = as before (the user's own language, else the installation's).
    """
    reply_lang = reply_lang if reply_lang in ("nb", "en", "de") else None
    lang = reply_lang or get_lang(user_id)
    base = _resolve_lang_dict(base, lang)
    # Knowledge boundary (P120): an untrusted stranger learns nothing about the house or its
    # people — no self-image (it mentions people), Kåre's notes, household members, away
    # status, live situation (presence, cameras, sensors), world facts or any profile.
    _stranger = is_stranger(user_id)

    _include_behavior = _PERSONALITY_MODE in ("full", "komplett", "egendefinert")
    _include_self = _PERSONALITY_MODE not in ("minimal", "letvekt")
    _include_world = _PERSONALITY_MODE == "komplett"

    behavior = (
        (_get_personality_variant(personality, lang) or _get_personality_variant("standard", lang))
        if _include_behavior
        else ""
    )
    personality_self = _load_personality_self_block() if _include_self else ""
    if personality_self:
        _self_note = t("llm_personality_self_note", lang)
        if _self_note:
            personality_self = _self_note + "\n\n" + personality_self
    # P133 C3: top-ranked world facts as prose, the rest as a title index (D2/D3).
    world_ctx = _memory_prompt.world_prompt(lang) if _include_world else ""

    profile_top = _load_user_profile_top(user_id)
    user_obs = _load_user_obs(user_id, lang)
    user_knowledge = _load_user_knowledge(user_id, lang)
    kare_reminders = _load_kare_reminders(lang)
    current_user = _current_user_block(user_id, lang)
    role_age = _build_role_age_block(_get_user_role(user_id), lang)
    search_offer = _search_offer_block(user_id, lang)

    _household_mode = _household_mode_block()
    _situational = _build_situational_context(user_id, lang)
    household_block = _HOUSEHOLD_BLOCK
    if _stranger:
        personality_self = kare_reminders = household_block = _household_mode = ""
        _situational = profile_top = user_obs = user_knowledge = world_ctx = current_user = ""
        relevant = ""
    parts = [
        p
        for p in [
            _ASSISTANT_NAME_BLOKK.get(lang) or _ASSISTANT_NAME_BLOKK.get("nb", ""),
            _personality_core_for(user_id, reply_lang),
            current_user,
            role_age,
            search_offer,  # P142 honesty (d): offer to verify a training answer with a search
            behavior,
            _LOKASJON_BLOKK.get(lang) or _LOKASJON_BLOKK.get("nb", ""),
            _language_block_for(user_id, reply_lang),
            (base or "").strip(),
            personality_self,
            kare_reminders,
            household_block,
            _household_mode,
            _situational,
            profile_top,
            user_obs,
            user_knowledge,
            world_ctx,
            relevant,  # P133 C3: «Relevant nå» — full text of the 2–3 entries this message needs
            _build_disabled_modules_block(lang),
            "" if _stranger else _build_not_connected_block(lang),
            _time_block(lang) if include_time else "",
        ]
        if p
    ]
    return "\n\n---\n\n".join(parts)


def _build_system_fallback(user_id: str = "", include_time: bool = True) -> str:
    """
    Stripped system prompt for 9B fallback mode.
    Only core personality + fallback notice + current time.
    Omits behavior variants, self-image, user observations — the 9B
    model handles a short prompt better, and those layers are not
    needed for basic functional responses.
    """
    lang = get_lang(user_id) if user_id else get_lang()
    fallback_note = t("llm_fallback_note", lang)
    parts = [
        p
        for p in [
            _personality_core_for(user_id),
            fallback_note,
            _time_block(lang) if include_time else "",
        ]
        if p
    ]
    return "\n\n---\n\n".join(parts)


def list_personalities() -> list[dict]:
    """Return available personality variants (key only — label is resolved client-side via i18n)."""
    lang_suffixes = ("_en", "_de", "_nb")
    base_keys = [k for k in sorted(_PERSONALITIES) if not any(k.endswith(s) for s in lang_suffixes)]
    return [{"key": k, "label": k} for k in base_keys]


def _build_prompt_meta(system_prompt: str, user_id: str, is_fallback: bool = False) -> dict:
    """
    Build prompt_meta for llm_calls.log. Used for P17 self-monitoring and P24 cache analysis.
    static_prefix_chars = estimated chars from static parts that land at the top of _build_system().
    This boundary must stay in sync with _build_system() — update both if order changes (P24 Phase 1).
    """
    _meta_lang = get_lang(user_id) if user_id else get_lang()
    static_parts = [
        _ASSISTANT_NAME_BLOKK.get(_meta_lang) or _ASSISTANT_NAME_BLOKK.get("nb", ""),
        _personality_core_for(user_id),
        _PERSONALITIES.get("standard", ""),
        _LOKASJON_BLOKK.get(_meta_lang) or _LOKASJON_BLOKK.get("nb", ""),
        _language_block_for(user_id),
        _HOUSEHOLD_BLOCK,
    ]
    static_prefix_chars = sum(len(p) for p in static_parts if p)
    system_chars = len(system_prompt)
    has_user_obs = bool(_load_user_obs(user_id).strip()) if user_id else False
    return {
        "mode": _PERSONALITY_MODE,
        "system_chars": system_chars,
        "static_prefix_chars": static_prefix_chars,
        "dynamic_chars": max(0, system_chars - static_prefix_chars),
        "has_personality_self": bool(_load_personality_self_block()),
        "has_world": _PERSONALITY_MODE == "komplett",
        "has_user_obs": has_user_obs,
        "is_fallback_prompt": is_fallback,
    }


# -------------------------------------------------
# Helpers
# -------------------------------------------------


def _extract_text(data: dict[str, Any]) -> str:
    """
    Normaliserer alle kjente Ollama / VLM / OpenAI-lignende svar til ren tekst.
    """
    if not isinstance(data, dict):
        return ""

    # Ollama /api/generate (LLM)
    if isinstance(data.get("response"), str):
        return data["response"]

    # Enkle wrappers
    if isinstance(data.get("text"), str):
        return data["text"]

    # message.content som string
    msg = data.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("content"), str):
        return msg["content"]

    # OpenAI / VLM-format: choices[].message.content[]
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        choice0 = choices[0]
        msg = choice0.get("message") if isinstance(choice0, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None

        if isinstance(content, list):
            texts = [
                c.get("text")
                for c in content
                if isinstance(c, dict)
                and c.get("type") == "text"
                and isinstance(c.get("text"), str)
            ]
            return "\n".join(texts)

        if isinstance(content, str):
            return content

    return ""


_TOOL_CALL_RE = re.compile(
    r"<tool_call>\s*<function=(\w+)>(.*?)</function>\s*</tool_call>",
    re.DOTALL,
)
_PARAM_RE = re.compile(r"<parameter=(\w+)>\s*(.*?)\s*</parameter>", re.DOTALL)


def _parse_ollama_tool_calls(content: str, id_prefix: str = "call"):
    """
    Parse Ollama-style tool call XML from model output when vLLM's hermes
    parser doesn't catch them (model outputs <function=name> format instead
    of JSON-inside-<tool_call> format).

    Returns (tool_calls_list_or_None, cleaned_content).
    Each tool call gets a stable ID so the router can build OpenAI-compatible history.
    """
    matches = list(_TOOL_CALL_RE.finditer(content))
    if not matches:
        return None, content

    tool_calls = []
    for i, m in enumerate(matches):
        func_name = m.group(1)
        arguments = {pm.group(1): pm.group(2).strip() for pm in _PARAM_RE.finditer(m.group(2))}
        tool_calls.append(
            {
                "id": f"{id_prefix}_{i}",
                "function": {"name": func_name, "arguments": arguments},
            }
        )

    cleaned = _TOOL_CALL_RE.sub("", content).strip()
    return tool_calls, cleaned


_VLLM_VISUAL_TOKENS_PER_PIXEL = 1.0 / 966  # ~966 px per visual token (measured on Qwen3VL 27B)
_VLLM_MAX_VISUAL_TOKENS = 2000  # stays safely below model's 2304 limit


def _resize_image_for_vllm(data_uri: str, max_pixels: int) -> str:
    """
    Resize an image (given as a data URI) so it contains at most max_pixels pixels.
    Returns a data URI (JPEG) at the reduced size. No-ops if image is already small enough.
    """

    if data_uri.startswith("data:"):
        _header, _b64 = data_uri.split(",", 1)
    else:
        _b64 = data_uri

    raw = base64.b64decode(_b64)
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    w, h = img.size
    if w * h <= max_pixels:
        return data_uri  # already small enough, no change

    scale = (max_pixels / (w * h)) ** 0.5
    new_w = max(1, int(w * scale))
    new_h = max(1, int(h * scale))
    img = img.resize((new_w, new_h), Image.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    b64_new = base64.b64encode(buf.getvalue()).decode()
    return f"data:image/jpeg;base64,{b64_new}"


def _ollama_images_to_openai_content(text: str, images: list[str]) -> list[dict[str, Any]]:
    """
    Convert Ollama-style images list + text content to OpenAI multimodal content array.
    vLLM/OpenAI expects: [{"type":"text","text":"..."}, {"type":"image_url","image_url":{"url":"data:image/jpeg;base64,..."}}]
    Images are resized so that the total visual token budget stays within the model limit.
    """
    n = len(images)
    max_pixels_per_image = int(_VLLM_MAX_VISUAL_TOKENS / max(n, 1) / _VLLM_VISUAL_TOKENS_PER_PIXEL)

    parts: list[dict[str, Any]] = [{"type": "text", "text": text or ""}]
    for img in images:
        url = img if img.startswith("data:") else f"data:image/jpeg;base64,{img}"
        url = _resize_image_for_vllm(url, max_pixels_per_image)
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts


def _normalise_messages_for_vllm(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Convert Kåre's Ollama-style message history to OpenAI/vLLM format.

    Ollama user/system msg with images:
        {"role": "user", "content": "...", "images": ["base64..."]}
    OpenAI multimodal:
        {"role": "user", "content": [{"type":"text","text":"..."},
                                     {"type":"image_url","image_url":{"url":"data:image/jpeg;base64,..."}}]}

    Ollama assistant msg:  {"content": "...", "tool_calls": [{"function": {...}}]}
    OpenAI assistant msg:  {"role": "assistant", "content": null,
                            "tool_calls": [{"id": "call_0", "type": "function",
                                            "function": {"name": ..., "arguments": JSON_STR}}]}

    Ollama tool msg:       {"role": "tool", "content": "..."}
    OpenAI tool msg:       {"role": "tool", "tool_call_id": "call_0", "content": "..."}
    """
    normalised = []
    # Stack of IDs from the last assistant tool-call block, consumed by tool msgs.
    pending_ids: list[str] = []

    for msg in messages:
        role = msg.get("role")
        tcs = msg.get("tool_calls")
        imgs = msg.get("images")

        # User/system message with embedded Ollama-style images → OpenAI multimodal
        if imgs and role in ("user", "system", None) and tcs is None:
            normalised.append(
                {
                    "role": role or "user",
                    "content": _ollama_images_to_openai_content(msg.get("content", ""), imgs),
                }
            )

        # Assistant message (with or without explicit role)
        elif tcs is not None and role in (None, "assistant"):
            fixed_tcs = []
            pending_ids = []
            for i, tc in enumerate(tcs):
                tc_id = tc.get("id") or f"call_{len(normalised)}_{i}"
                fn = tc.get("function", {})
                args = fn.get("arguments", {})
                if isinstance(args, dict):
                    args = json.dumps(args, ensure_ascii=False)
                fixed_tcs.append(
                    {
                        "id": tc_id,
                        "type": "function",
                        "function": {"name": fn.get("name", ""), "arguments": args},
                    }
                )
                pending_ids.append(tc_id)
            normalised.append(
                {
                    "role": "assistant",
                    "content": msg.get("content") or None,
                    "tool_calls": fixed_tcs,
                }
            )

        # Tool result message — attach matching tool_call_id
        elif role == "tool":
            tc_id = msg.get("tool_call_id")
            if not tc_id and pending_ids:
                tc_id = pending_ids.pop(0)
            normalised.append(
                {
                    "role": "tool",
                    "tool_call_id": tc_id or "call_0",
                    "content": msg.get("content", ""),
                }
            )

        else:
            normalised.append(msg)

    return normalised


def _denormalise_messages_for_ollama(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Convert OpenAI/vLLM-style tool-call messages back to Ollama format.

    Inverse of _normalise_messages_for_vllm(). _call_vllm_chat() returns an
    OpenAI-shaped assistant message (tool_calls[].id/.type, arguments as a
    JSON string) that gets appended directly to Kåre's shared conversation
    history. If the 9B fallback later replays that same history, Ollama's
    /api/chat rejects tool_calls[].function.arguments as a string — it
    expects an object — so the whole fallback attempt fails with a 400.
    """
    denormalised = []
    for msg in messages:
        tcs = msg.get("tool_calls")
        if tcs and msg.get("role") == "assistant":
            fixed_tcs = []
            for tc in tcs:
                fn = tc.get("function", {})
                args = fn.get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                fixed_tcs.append({"function": {"name": fn.get("name", ""), "arguments": args}})
            denormalised.append(
                {
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    "tool_calls": fixed_tcs,
                }
            )
        else:
            denormalised.append(msg)
    return denormalised


_model_size_cache: dict[str, float] = {}


async def get_model_size_b(model: str, base_url: str, provider: str = "ollama") -> float:
    """
    Return the model size in billions of parameters.

    For vLLM and cloud providers, returns 999.0 (no tool filtering).
    For Ollama, queries /api/show and parses details.parameter_size.
    Result is cached per (base_url, model) for the process lifetime.
    Falls back to 7.0 on any error (tier-3 tools available, tier-9 blocked).
    """
    if provider not in ("ollama", "openvino"):
        return 999.0
    cache_key = f"{base_url}|{model}"
    if cache_key in _model_size_cache:
        return _model_size_cache[cache_key]
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.post(f"{base_url}/api/show", json={"name": model})
            r.raise_for_status()
            data = r.json()
        size_str = data.get("details", {}).get("parameter_size", "")
        m_b = re.search(r"([\d.]+)\s*[Bb]", size_str)
        m_m = re.search(r"([\d.]+)\s*[Mm]", size_str)
        if m_b:
            size_b = float(m_b.group(1))
        elif m_m:
            size_b = float(m_m.group(1)) / 1000.0  # 873.44M → 0.87B
        else:
            size_b = 7.0
    except Exception as exc:
        logger.warning(
            "get_model_size_b: could not detect size for %s (%s) — defaulting to 7.0B", model, exc
        )
        size_b = 7.0
    _model_size_cache[cache_key] = size_b
    logger.info("get_model_size_b: %s = %.1fB", model, size_b)
    return size_b


def _clean_ollama_options(options: dict) -> dict:
    """Remove num_ctx if 0 or absent — lets Ollama use the model's native context window."""
    if not options:
        return options
    opts = dict(options)
    if not opts.get("num_ctx"):
        opts.pop("num_ctx", None)
    return opts


def _build_vllm_options(options: dict) -> dict:
    """Convert Ollama-style options to OpenAI API top-level parameters."""
    mapping = {
        "max_tokens": "max_tokens",
        "num_predict": "max_tokens",
        "temperature": "temperature",
        "top_p": "top_p",
        "presence_penalty": "presence_penalty",
        "frequency_penalty": "frequency_penalty",
        "top_k": "top_k",
        "min_p": "min_p",
    }
    result = {}
    for src, dst in mapping.items():
        if src in options and dst not in result:
            result[dst] = options[src]
    return result


async def _call_vllm_chat(
    *,
    role: str,
    base_url: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    options: dict[str, Any] | None = None,
    timeout: float | None = None,
    disable_thinking: bool = False,
    api_key: str = "",
) -> dict[str, Any]:
    """
    OpenAI-compatible /v1/chat/completions call for vLLM.

    Returns a dict normalised to match what the rest of the code expects from
    ask_llm_with_tools():
      ok, text, tool_calls (arguments as dict, not JSON string), think_content, message
    """
    # Normalise message history: Ollama format → OpenAI/vLLM format (adds IDs etc.)
    messages = _normalise_messages_for_vllm(messages)

    payload: dict = {
        "model": model,
        "messages": messages,
        "stream": False,
    }
    if options:
        payload.update(_build_vllm_options(options))
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    if disable_thinking:
        payload["chat_template_kwargs"] = {"enable_thinking": False}

    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(
            _vllm_url(base_url, "/v1/chat/completions"),
            json=payload,
            headers={"x-kaare-source": "kaare", **({"Authorization": f"Bearer {api_key}"} if api_key else {})},
        )
        if r.status_code >= 400:
            logger.warning("_call_vllm_chat %s: vLLM body: %s", r.status_code, r.text[:500])
        r.raise_for_status()
        data = r.json()

    usage = data.get("usage") or {}
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message", {})
    content = (msg.get("content") or "").strip()
    # vLLM with --reasoning-parser puts think tokens in "reasoning" field
    think_content = (msg.get("reasoning") or msg.get("reasoning_content") or "").strip()

    # Defensive check: vLLM's own --reasoning-parser is trusted to split content
    # from reasoning cleanly, but if it ever trips on a truncated block, a
    # literal <think> tag could still land in `content`. Catch it here too,
    # regardless of provider (P88 Decisions) — single fix point for every
    # caller of this function.
    think_closed = True
    if "<think>" in content.lower():
        content, _extra_think, think_closed = strip_think_block(content)
        think_content = (
            (think_content + "\n\n" + _extra_think).strip() if think_content else _extra_think
        )

    # Normalise tool_calls: OpenAI has arguments as a JSON string, we want dict
    raw_tool_calls = msg.get("tool_calls")
    tool_calls = None
    if raw_tool_calls:
        tool_calls = []
        for tc in raw_tool_calls:
            fn = tc.get("function", {})
            args = fn.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            tool_calls.append({"function": {"name": fn.get("name", ""), "arguments": args}})

    # Fallback: model outputs Ollama-style <function=name> XML which vLLM's
    # hermes parser doesn't handle — parse them ourselves from content.
    if not tool_calls and "<tool_call>" in content:
        parsed, content = _parse_ollama_tool_calls(content)
        if parsed:
            tool_calls = parsed

    # Build an OpenAI-compatible assistant message the router can append
    # directly to message history for the next round.
    assistant_msg: dict[str, Any] = {"role": "assistant", "content": content or None}
    if tool_calls:
        assistant_msg["tool_calls"] = [
            {
                "id": tc.get("id", f"call_{i}"),
                "type": "function",
                "function": {
                    "name": tc["function"]["name"],
                    "arguments": json.dumps(tc["function"]["arguments"], ensure_ascii=False)
                    if isinstance(tc["function"]["arguments"], dict)
                    else tc["function"]["arguments"],
                },
            }
            for i, tc in enumerate(tool_calls)
        ]

    return {
        "ok": bool(content or tool_calls),
        "text": content,
        "tool_calls": tool_calls,
        "think_content": think_content,
        "think_closed": think_closed,
        "message": assistant_msg,
        "usage": usage,
        "meta": {"role": role, "model": model, "base_url": base_url},
    }


async def _call_ollama(
    *,
    role: str,
    base_url: str,
    model: str,
    prompt: str,
    images: list[str] | None = None,
    stream: bool = False,
    think: bool | None = None,
    options: dict[str, Any] | None = None,
    system: str | None = None,
    keep_warm: bool = False,
    rid: str = "",
) -> dict[str, Any]:
    """
    Lavnivå Ollama-kall. Antar at model allerede er resolvet.
    """
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": stream,
    }

    if keep_warm:
        payload["keep_alive"] = -1

    if system:
        payload["system"] = system

    if think is not None:
        payload["think"] = think

    if options:
        payload["options"] = _clean_ollama_options(options)

    if images:
        payload["images"] = images

    async with httpx.AsyncClient(timeout=None) as client:
        r = await client.post(
            f"{base_url}/api/generate",
            json=payload,
            headers={"x-kaare-source": "kaare"},
        )

        if r.status_code == 404:
            return {
                "ok": False,
                "error": "model_not_available",
                "meta": {"role": role, "model": model},
            }

        r.raise_for_status()
        data = r.json()

    text = _extract_text(data)
    content, think_content, think_closed = strip_think_block(text)
    think_truncated = bool(think_content) and not think_closed and not content

    if think_content:
        try:
            log_think(
                think_text=think_content,
                response=content,
                role=role,
                model=model,
                recovered=False,
                rid=rid,
            )
        except Exception:
            pass

    return {
        "ok": bool(content),
        "text": content,
        "meta": {
            "role": role,
            "model": model,
            "base_url": base_url,
            "has_images": bool(images),
            "think_truncated": think_truncated,
        },
    }


# -------------------------------------------------
# Public adapter API
# -------------------------------------------------


def _fallback_base_url(cfg_fb: dict) -> str:
    """Where the 9B fallback runs: llm.yaml `fallback.base_url`, else its model role's address in services.yaml (ollama.<role>)."""
    return cfg_fb.get("base_url") or get_service("ollama", cfg_fb.get("model_role", "miss_kare")) or ""


async def ask_llm(
    prompt: str,
    raw_prompt: str | None = None,
    allow_cloud: bool = False,
    images: list[str] | None = None,
    rid: str = "",
) -> dict[str, Any]:
    """
    Waterfall: kare (27B) → 9B fallback → cloud (if allow_cloud=True).

    prompt      = full prompt incl. STM context (sent to kare)
    raw_prompt  = user text only, no STM (sent to cloud — avoids essays)
    allow_cloud = True only for real chat calls, never for intent/split/repair
    rid         = optional request id, for correlation in llm_calls.log / think_cache.jsonl
    """
    cfg = CFG["default"]
    kare_busy = _kare_is_busy()
    in_fallback = is_fallback_active()
    skip_main = in_fallback and not should_retry_main()

    backends: list[tuple] = []
    if not kare_busy and not skip_main:
        backends.append(("kare", cfg["base_url"]))
    if allow_cloud and CFG.get("cloud", {}).get("enabled", True):
        backends.append(("cloud", None))

    _newly_activated = False

    for instance, base_url in backends:
        if instance == "kare":
            await _get_kare_lock().acquire()

        try:
            if instance == "cloud":
                result = await _call_cloud_brief(raw_prompt or prompt)
            elif cfg.get("provider") == "vllm":
                _t0_simple = time.perf_counter()
                system_text = _build_system(cfg.get("system", ""))
                vllm_messages: list[dict[str, Any]] = []
                if system_text:
                    vllm_messages.append({"role": "system", "content": system_text})
                # Include images in OpenAI multimodal format if provided
                if images:
                    user_content: Any = _ollama_images_to_openai_content(prompt, images)
                else:
                    user_content = prompt
                vllm_messages.append({"role": "user", "content": user_content})
                result = await _call_vllm_chat(
                    role="llm",
                    base_url=base_url,
                    model=_get_model(cfg["model_role"]),
                    messages=vllm_messages,
                    options=cfg.get("options"),
                )
                result["meta"]["has_images"] = bool(images)
                _think = result.get("think_content", "")
                if _think:
                    try:
                        log_think(
                            think_text=_think,
                            response=result.get("text", ""),
                            role="kare",
                            model=_get_model(cfg["model_role"]),
                            prompt_preview=prompt[:200],
                            latency_ms=int((time.perf_counter() - _t0_simple) * 1000),
                            recovered=bool(_think and not result.get("text")),
                            rid=rid,
                        )
                    except Exception:
                        pass
            else:
                result = await _call_ollama(
                    role="llm",
                    base_url=base_url,
                    model=_get_model(cfg["model_role"]),
                    prompt=prompt,
                    images=images,
                    stream=cfg.get("stream", False),
                    think=cfg.get("think"),
                    options=cfg.get("options"),
                    system=_build_system(cfg.get("system", "")),
                    keep_warm=bool(cfg.get("keep_warm", False)),
                    rid=rid,
                )

            if result.get("ok"):
                result.setdefault("meta", {})["instance"] = instance
                if instance == "cloud":
                    logger.warning("llm_router: kare nede → svarte via cloud")
                elif in_fallback:
                    info = deactivate_fallback()
                    result["meta"]["fallback_deactivated"] = True
                    result["meta"]["fallback_info"] = info
                return result

            logger.warning("llm_router: %s svarte ikke ok, prøver neste", instance)

        except Exception as e:
            logger.warning("llm_router: %s feilet (%s), prøver neste", instance, e)
            if instance == "kare":
                if in_fallback:
                    update_last_failure()
                else:
                    activate_fallback()
                    _newly_activated = True
                    in_fallback = True

        finally:
            if instance == "kare":
                _get_kare_lock().release()

    # ── 9B fallback (generate endpoint) ──────────────────────────────────────
    if in_fallback and CFG.get("fallback", {}).get("enabled", True):
        cfg_fb = CFG.get("fallback", {})
        fb_base_url = _fallback_base_url(cfg_fb)
        try:
            if not fb_base_url:  # no address anywhere = no fallback; same path and answer as a fallback that is down
                raise LookupError("no fallback address (llm.yaml fallback.base_url / services.yaml ollama.<model_role>)")
            async with lock_agent_pool(pool_order(fb_base_url), "kare_fallback") as fb_inst_url:
                result = await _call_ollama(
                    role="llm_fallback",
                    base_url=fb_inst_url,
                    model=_get_model(cfg_fb.get("model_role", "miss_kare")),
                    prompt=prompt,
                    images=images,
                    stream=cfg_fb.get("stream", False),
                    think=cfg_fb.get("think"),
                    options=cfg_fb.get("options"),
                    system=_build_system_fallback(),
                    keep_warm=bool(cfg_fb.get("keep_warm", False)),
                    rid=rid,
                )
            if result.get("ok"):
                increment_turn()
                result.setdefault("meta", {}).update(
                    {
                        "instance": "fallback_9b",
                        "fallback_activated": _newly_activated,
                    }
                )
                return result
        except Exception as e:
            logger.warning("llm_router: 9B fallback feilet (%s) rid=%s", e, rid)

    return {
        "ok": False,
        "text": "Jeg får ikke kontakt med noen av systemene akkurat nå.",
        "meta": {"instance": "none"},
    }


def _last_user_text(messages: list[dict[str, Any]]) -> str:
    """Text of the newest user message (multimodal content: its text parts)."""
    for m in reversed(messages or []):
        if m.get("role") != "user":
            continue
        content = m.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return " ".join(
                str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text"
            )
    return ""


async def ask_llm_with_tools(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    rid: str = "",
    personality: str = "standard",
    user_id: str = "",
    source: str = "user",
    time_in_messages: bool = False,
    disable_thinking: bool = False,
    relevance_query: str | None = None,
    reply_lang: str | None = None,
) -> dict[str, Any]:
    """
    Tool-calling via Ollama /api/chat.

    relevance_query: what «Relevant nå» searches for (P133 C3). None → the last user message;
    the reflection loop passes Jang's thoughts instead of its whole instruction prompt.

    disable_thinking=True: no reasoning block for this call (vLLM chat_template_kwargs /
    Ollama think=False) — for structured background steps where thinking only burns the
    output budget (P118 dev slot S1/S2).

    time_in_messages=True: the caller already put the current time into `messages`
    (chat path, P105 Phase 6b), so it is left out of the system prompt.

    Returns:
      tool_calls=None  → final answer, read 'text'
      tool_calls=[...] → Kåre wants to call tools, execute them and call again

    Waterfall: kare (27B) → 9B fallback.
    No cloud fallback — tool-calling requires a local model.

    meta flags on return:
      instance             "kare" | "fallback_9b" | "none"
      fallback_activated   True only on the first call where fallback was triggered
      fallback_deactivated True only on the first successful recovery call
      fallback_info        session dict from deactivate_fallback() when deactivated
    """
    cfg = CFG["default"]
    kare_busy = _kare_is_busy()
    in_fallback = is_fallback_active()
    skip_main = in_fallback and not should_retry_main()

    backends: list[tuple] = []
    if not kare_busy and not skip_main:
        backends.append(("kare", cfg["base_url"]))

    relevant = ""
    if not is_stranger(user_id):
        try:
            relevant = await _memory_prompt.relevant_block(
                relevance_query if relevance_query is not None else _last_user_text(messages),
                get_lang(user_id or "global"),
                include_world=_PERSONALITY_MODE == "komplett",
            )
        except Exception as e:
            logging.getLogger(__name__).warning("relevant block failed: %s", e)
    system = _build_system(
        cfg.get("system", ""),
        personality=personality,
        user_id=user_id,
        include_time=not time_in_messages,
        relevant=relevant,
        reply_lang=reply_lang,  # P142 language switch: this turn's language, as the chat turn read it
    )
    full_messages = ([{"role": "system", "content": system}, *messages]) if system else messages

    _newly_activated = False
    _newly_deactivated = False
    _fallback_info: dict | None = None

    for instance, base_url in backends:
        if instance == "kare":
            if source == "jang":
                # Low-priority background caller: fail fast instead of queueing behind
                # a live user request on _kare_lock. Caller (reflection_loop.py) treats
                # meta.busy as "defer this cycle to the next tick," not a real failure.
                # It also waits for the camera's background work on the main model (last in the queue).
                if main_model_background_busy() or not await _try_acquire_kare_lock_nowait():
                    return {
                        "ok": False,
                        "text": "",
                        "tool_calls": None,
                        "message": {},
                        "meta": {
                            "instance": "none",
                            "busy": True,
                            "fallback_activated": False,
                            "fallback_deactivated": False,
                            "fallback_info": None,
                        },
                    }
            else:
                await _get_kare_lock().acquire()

        _t0 = time.perf_counter()
        try:
            if cfg.get("provider") == "vllm":
                vllm_result = await _call_vllm_chat(
                    role="llm",
                    base_url=base_url,
                    model=_get_model(cfg["model_role"]),
                    messages=full_messages,
                    tools=tools,
                    options=cfg.get("options"),
                    disable_thinking=disable_thinking,
                )
                content = vllm_result["text"]
                tool_calls = vllm_result["tool_calls"]
                think_content = vllm_result["think_content"]
                think_closed = vllm_result["think_closed"]
                msg = vllm_result["message"]
                usage = vllm_result.get("usage") or {}
            else:
                # Ollama /api/chat
                usage = {}
                think_val = False if disable_thinking else cfg.get("think", False)
                payload: dict = {
                    "model": _get_model(cfg["model_role"]),
                    "messages": full_messages,
                    "tools": tools,
                    "stream": False,
                    "options": _clean_ollama_options(cfg.get("options", {})),
                    "think": think_val,
                }
                if cfg.get("keep_warm"):
                    payload["keep_alive"] = -1

                async with httpx.AsyncClient(timeout=None) as client:
                    data = await post_chat(
                        client,
                        f"{base_url}/api/chat",
                        payload,
                        headers={"x-kaare-source": "kaare"},
                        rid=rid,
                        source="kaare",
                    )

                msg = data.get("message", {})
                tool_calls = msg.get("tool_calls")
                raw_content = (msg.get("content") or "").strip()
                content, think_content, think_closed = strip_think_block(raw_content)

            elapsed_ms = int((time.perf_counter() - _t0) * 1000)

            recovered = False
            think_truncated = False
            if think_content:
                if not content and not tool_calls:
                    if think_closed:
                        # Model finished reasoning, deliberately gave no answer —
                        # legitimate recovery candidate.
                        recovered = True
                    else:
                        # Truncated mid-thought — this fragment is not a
                        # conclusion. Never fabricate an answer from it; the
                        # model_enforcement retry loop asks for a real one.
                        think_truncated = True
                try:
                    log_think(
                        think_text=think_content,
                        response=content,
                        role="kare",
                        model=_get_model(cfg["model_role"]),
                        prompt_preview=(
                            full_messages[-1].get("content", "") if full_messages else ""
                        )[:200],
                        latency_ms=elapsed_ms,
                        recovered=recovered,
                        rid=rid,
                    )
                    if recovered:
                        content = extract_conclusion(think_content)
                except Exception:
                    if recovered:
                        content = think_content[:400]

            # Keep the message-history entry consistent with the final `content`
            # (post-recovery too) — otherwise the next round's history shows an
            # empty assistant turn while the user actually saw a recovered
            # answer (P88 Phase 5). Applies to both providers: vLLM's `msg` is
            # already the clean assistant_msg from _call_vllm_chat(), Ollama's
            # `msg` is the raw dict — both just need `content` written back.
            if msg.get("content") != content:
                msg["content"] = content or None

            # Main model responded — deactivate fallback if we were in it
            if in_fallback:
                _fallback_info = deactivate_fallback()
                _newly_deactivated = True

            try:
                _has_images = any(
                    bool(m.get("images"))
                    or (
                        isinstance(m.get("content"), list)
                        and any(
                            isinstance(c, dict) and c.get("type") == "image_url"
                            for c in m["content"]
                        )
                    )
                    for m in messages
                )
                _sys = ""
                if full_messages and full_messages[0].get("role") == "system":
                    _sys = full_messages[0].get("content", "")
                log_buffer.write(
                    _LLM_CALLS_LOG,
                    {
                        "ts": datetime.now(UTC).isoformat(),
                        "rid": rid,
                        "source": source,
                        "instance": instance,
                        "model": _get_model(cfg["model_role"]),
                        "latency_ms": elapsed_ms,
                        "has_tools": bool(tool_calls),
                        "has_think": bool(think_content),
                        "has_images": _has_images,
                        "recovered": recovered,
                        "status": "ok",
                        "prompt_tokens": usage.get("prompt_tokens"),
                        "cached_tokens": (usage.get("prompt_tokens_details") or {}).get(
                            "cached_tokens"
                        ),
                        # J23: the same preview as the background calls — the meetings write no generate_in line
                        "prompt_preview": call_log_extra(full_messages, "", None)["prompt_preview"],
                        "prompt_meta": _build_prompt_meta(_sys, user_id, is_fallback=in_fallback),
                    },
                )
            except Exception:
                pass

            return {
                "ok": True,
                "text": content,
                "tool_calls": tool_calls,
                "message": msg,
                "meta": {
                    "instance": instance,
                    "fallback_activated": False,
                    "fallback_deactivated": _newly_deactivated,
                    "fallback_info": _fallback_info,
                    "think_truncated": think_truncated,
                    # Real prompt size of this round (vLLM usage) — the router's token
                    # guard builds the next round's estimate on it (P105 Phase 7).
                    "prompt_tokens": usage.get("prompt_tokens"),
                },
            }

        except Exception as e:
            logger.warning("ask_llm_with_tools: %s feilet (%s)", instance, e)
            if instance == "kare":
                if in_fallback:
                    update_last_failure()
                else:
                    activate_fallback()
                    _newly_activated = True
                    in_fallback = True

        finally:
            if instance == "kare":
                _get_kare_lock().release()

    # ── 9B fallback (chat endpoint) ───────────────────────────────────────────
    if in_fallback:
        cfg_fb = CFG.get("fallback", {})
        fb_url = _fallback_base_url(cfg_fb)
        fb_model = _get_model(cfg_fb.get("model_role", "miss_kare"))
        fb_options = cfg_fb.get("options", {})
        fb_timeout = float(cfg_fb.get("timeout", 60.0))
        fb_system = _build_system_fallback(user_id=user_id, include_time=not time_in_messages)
        # Use the original conversation history with the stripped fallback system prompt
        fb_messages = (
            ([{"role": "system", "content": fb_system}, *messages]) if fb_system else messages
        )
        # Any assistant tool-call message produced by a prior vLLM round is still in
        # OpenAI format (JSON-string arguments, id/type fields) — Ollama rejects that.
        fb_messages = _denormalise_messages_for_ollama(fb_messages)

        # Fallback tool budget: kept at tier 0 by config (max_tool_tier). Originally
        # driven by num_ctx: 8192 not fitting all 29 tools (10,011 tokens) — num_ctx is
        # now 32768 (2026-09-02, matches kaare_agents2), so that constraint is gone;
        # the tier-0 restriction is now a deliberate choice, not a context-size limit.
        # Fail-closed: missing/invalid config -> most restrictive ceiling (tier 0 only).
        try:
            fb_tool_ceiling = float(cfg_fb.get("max_tool_tier"))
        except (TypeError, ValueError):
            logger.warning(
                "ask_llm_with_tools: fallback max_tool_tier missing/invalid — defaulting to 0.0 (fail-closed)"
            )
            fb_tool_ceiling = 0.0
        tools_fb = _filter_tools_by_tier_ceiling(tools, fb_tool_ceiling)

        try:
            if not fb_url:  # no address anywhere = no fallback; same path and answer as a fallback that is down
                raise LookupError("no fallback address (llm.yaml fallback.base_url / services.yaml ollama.<model_role>)")
            async with lock_agent_pool(pool_order(fb_url), "kare_fallback") as fb_inst_url:
                payload_fb: dict = {
                    "model": fb_model,
                    "messages": fb_messages,
                    "tools": tools_fb,
                    "stream": cfg_fb.get("stream", False),
                    "options": _clean_ollama_options(fb_options),
                    "think": cfg_fb.get("think", False),
                }
                async with httpx.AsyncClient(timeout=fb_timeout) as client:
                    data = await post_chat(
                        client,
                        f"{fb_inst_url}/api/chat",
                        payload_fb,
                        rid=rid,
                        source="kare_fallback",
                    )

            msg = data.get("message", {})
            tool_calls = msg.get("tool_calls")
            content = (msg.get("content") or "").strip()
            increment_turn()

            return {
                "ok": True,
                "text": content,
                "tool_calls": tool_calls,
                "message": msg,
                "meta": {
                    "instance": "fallback_9b",
                    "fallback_activated": _newly_activated,
                    "fallback_deactivated": False,
                    "fallback_info": None,
                },
            }

        except Exception as e:
            logger.warning("ask_llm_with_tools: 9B fallback feilet (%s) rid=%s", e, rid)

    return {
        "ok": False,
        "text": "Jeg får ikke kontakt med noen av systemene akkurat nå.",
        "tool_calls": None,
        "message": {},
        "meta": {
            "instance": "none",
            "fallback_activated": False,
            "fallback_deactivated": False,
            "fallback_info": None,
        },
    }


def _empty_reply_error(data: dict[str, Any], where: str) -> str:
    """Error text for an OpenAI-compatible reply with no content. A reasoning model can spend
    the whole max_tokens on reasoning and return HTTP 200 with empty content — without this
    the callers only saw ok=False and logged «None» (P119 B6)."""
    finish, reasoning = "?", None
    try:
        choice = (data.get("choices") or [{}])[0]
        finish = choice.get("finish_reason") or "?"
        details = (data.get("usage") or {}).get("completion_tokens_details") or {}
        reasoning = details.get("reasoning_tokens")
    except Exception:
        pass
    err = f"empty_content (finish_reason={finish}"
    err += f", reasoning_tokens={reasoning})" if reasoning is not None else ")"
    logger.warning("%s: %s", where, err)
    return err


async def _call_cloud_brief(prompt: str) -> dict[str, Any]:
    """
    Cloud-fallback with Kåre's system prompt and a hard token limit.
    Used only as last resort when the local kare model is down.
    Never receives STM context — raw user text only.
    """
    env = _load_env_file(f"{ktsb_root()}/configs/nvidia.env")
    api_key = env.get("CLOUD_API_KEY") or env.get("NVIDIA_API_KEY", "")
    if not api_key:
        return {"ok": False, "error": "no_api_key", "text": ""}

    cfg_default = CFG["default"]
    cfg_cloud = CFG.get("cloud", {})

    system = _build_system(cfg_default.get("system", ""))

    messages: list[dict[str, Any]] = []
    if system:
        messages.append({"role": "system", "content": system.strip()})
    messages.append({"role": "user", "content": prompt})

    payload = {
        "model": _get_model(cfg_cloud.get("model_role", "cloud")),
        "messages": messages,
        "temperature": 0.3,
        "max_tokens": 300,  # hard limit — no essays in fallback mode
        "stream": False,
    }

    base_url = cfg_cloud.get("base_url", "")
    if not base_url:
        return {"ok": False, "error": "no_base_url", "text": ""}

    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(
            f"{base_url}/chat/completions",
            json=payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        if r.status_code >= 400:
            return {"ok": False, "error": f"http_{r.status_code}", "text": ""}
        data = r.json()

    text = _extract_text(data)
    result = {
        "ok": bool(text),
        "text": text.strip(),
        "meta": {"role": "cloud_llm", "model": payload["model"]},
    }
    if not text.strip():
        result["error"] = _empty_reply_error(data, "_call_cloud_brief")
    return result


async def _call_huggingface_chat(
    *,
    role: str,
    base_url: str,
    model: str,
    messages: list[dict[str, Any]],
    api_key_env: str = "CLOUD_API_KEY",
    options: dict[str, Any] | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    """
    OpenAI-compatible /chat/completions call for the HuggingFace router (cloud role).

    Text-only — no tool-calling support, matching current cloud usage (external
    commentary, never a tool-using participant). Returns the same shape as
    _call_vllm_chat so callers can treat all providers uniformly.
    """
    env = _load_env_file(f"{ktsb_root()}/configs/nvidia.env")
    api_key = env.get(api_key_env) or env.get("CLOUD_API_KEY") or env.get("NVIDIA_API_KEY", "")
    if not api_key:
        return {"ok": False, "error": "no_api_key", "text": "", "tool_calls": None}

    payload: dict = {
        "model": model,
        "messages": messages,
        "stream": False,
    }
    if options:
        for key in ("temperature", "max_tokens", "top_p"):
            if key in options:
                payload[key] = options[key]

    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(
            f"{base_url}/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        )
        if r.status_code >= 400:
            logger.warning("_call_huggingface_chat %s: %s", r.status_code, r.text[:500])
        r.raise_for_status()
        data = r.json()

    text = _extract_text(data).strip()
    result = {
        "ok": bool(text),
        "text": text,
        "tool_calls": None,
        "message": {"role": "assistant", "content": text},
        "meta": {"role": role, "model": model, "base_url": base_url},
    }
    if not text:
        result["error"] = _empty_reply_error(data, f"_call_huggingface_chat({role})")
    return result


_LLM_KEYS_FILE = f"{ktsb_root()}/configs/llm_keys.env"  # API keys the GUI writes for model roles (Settings → LLM/Models)


def _role_api_key(role: str, cfg: dict) -> str:
    """J27: the API key a model role sends as Bearer (a model server elsewhere in the house), "" for none. The GUI writes
    it to llm_keys.env under `api_key_env` (default <ROLE>_API_KEY). Never logged."""
    env_name = cfg.get("api_key_env") or f"{role.upper()}_API_KEY"
    return _load_env_file(_LLM_KEYS_FILE).get(env_name, "")


def _load_env_file(path: str) -> dict[str, str]:
    """Leser en enkel KEY=VALUE .env-fil."""
    result: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, _, val = line.partition("=")
                    result[key.strip()] = val.strip()
    except Exception:
        pass
    return result


async def ask_llm_cloud(prompt: str) -> dict[str, Any]:
    """
    Query the configured cloud LLM (OpenAI-compatible API).
    Provider and URL come from configs/llm.yaml [cloud].
    API key is read from configs/nvidia.env (CLOUD_API_KEY).
    """
    env = _load_env_file(f"{ktsb_root()}/configs/nvidia.env")
    api_key = env.get("CLOUD_API_KEY") or env.get("NVIDIA_API_KEY", "")
    if not api_key:
        return {"ok": False, "error": "no_api_key", "text": ""}

    cfg = CFG.get("cloud", {})
    base_url = cfg.get("base_url", "")
    if not base_url:
        return {"ok": False, "error": "no_base_url", "text": ""}
    model = _get_model(cfg.get("model_role", "cloud"))
    system = cfg.get("system")

    messages: list[dict[str, Any]] = []
    if system:
        messages.append({"role": "system", "content": system.strip()})
    messages.append({"role": "user", "content": prompt})

    payload = {
        "model": model,
        "messages": messages,
        "temperature": cfg.get("temperature", 0.2),
        "max_tokens": cfg.get("max_tokens", 2048),
        "stream": False,
    }

    async with httpx.AsyncClient(timeout=None) as client:
        r = await client.post(
            f"{base_url}/chat/completions",
            json=payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        if r.status_code >= 400:
            logger.warning("ask_llm_cloud: %s — %s", r.status_code, r.text[:300])
            return {"ok": False, "error": f"http_{r.status_code}", "text": ""}
        data = r.json()

    text = _extract_text(data)
    result = {
        "ok": bool(text),
        "text": text.strip(),
        "meta": {"role": "cloud_llm", "model": model},
    }
    if not text.strip():
        result["error"] = _empty_reply_error(data, "ask_llm_cloud")
    return result


_PREVIEW_CHARS = 120


def call_log_extra(messages: list[dict[str, Any]], base_url: str, asked_role: str | None) -> dict[str, Any]:
    """What a background call's llm_calls.log line adds so a trace can be read (run-queue J7): the role that was asked
    (a camera call borrows e.g. Miss Kåre's model but is not Miss Kåre), the endpoint it ran on, whether images went
    with it, and the last user message's length + first characters. Never the images themselves."""
    has_images, text = False, ""
    for m in messages:
        content = m.get("content")
        if m.get("images"):
            has_images = True
        if isinstance(content, list):
            parts = [p for p in content if isinstance(p, dict)]
            if any(p.get("type") == "image_url" for p in parts):
                has_images = True
            if m.get("role") == "user":
                text = " ".join(str(p.get("text") or "") for p in parts if p.get("type") == "text")
        elif m.get("role") == "user" and isinstance(content, str):
            text = content
    out: dict[str, Any] = {"endpoint": base_url or "", "has_images": has_images,
                           "prompt_preview": f"[{len(text)} chars] {text[:_PREVIEW_CHARS]}".rstrip()}
    if asked_role:
        out["role"] = asked_role
    return out


def _log_llm_call_bg(
    rid: str,
    source: str,
    role: str,
    model: str,
    latency_ms: int,
    has_tools: bool,
    has_think: bool,
    has_images: bool,
    recovered: bool,
    ok: bool,
    usage: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Log background-job LLM calls to llm_calls.log. Fire-and-forget. `extra` = `call_log_extra()` (J7)."""
    try:
        usage = usage or {}
        log_buffer.write(
            _LLM_CALLS_LOG,
            {
                "ts": datetime.now(UTC).isoformat(),
                "rid": rid,
                "source": source,
                "instance": role,
                "model": model,
                "latency_ms": latency_ms,
                "has_tools": has_tools,
                "has_think": has_think,
                "has_images": has_images,
                "recovered": recovered,
                "status": "ok" if ok else "error",
                "prompt_tokens": usage.get("prompt_tokens"),
                "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                **{key: v for key, v in (extra or {}).items() if key != "has_images"},
                **({"has_images": True} if (extra or {}).get("has_images") else {}),
            },
        )
    except Exception:
        pass


async def call_llm_chat(
    role: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    options: dict[str, Any] | None = None,
    timeout: float | None = None,
    disable_thinking: bool = False,
    rid: str = "",
    source: str = "",
    base_url: str | None = None,
    response_format: dict[str, Any] | None = None,
    asked_role: str | None = None,
) -> dict[str, Any]:
    """
    Provider-agnostic multi-turn chat call for background jobs and agents.

    Unlike ask_llm(), does NOT inject a system prompt — caller controls messages
    entirely. Provider (vLLM / Ollama) is read from llm.yaml for the given role.

    base_url overrides the role's configured URL — for agent-pool callers that have
    already acquired an instance via lock_agent_pool() and must hit that exact one.

    response_format (Ollama only): a JSON schema passed as `format` — grammar-constrained
    output. Guarantees the shape, not the truth of the values.

    Returns {"ok": bool, "text": str, "tool_calls": ..., "message": ..., "meta": {...}}.
    """
    cfg = CFG.get(role)
    if not cfg:
        return {"ok": False, "error": f"unknown_role:{role}", "text": "", "tool_calls": None}

    effective_rid = rid or _current_rid.get()
    effective_source = source or _current_source.get() or "user"
    _t0 = time.perf_counter()

    base_url = base_url or cfg["base_url"]
    _extra = call_log_extra(messages, base_url, asked_role)  # J7: role asked, endpoint, preview, images
    # A role saved from the GUI without model_role keeps its model under its own name (router PUT)
    model = _get_model(cfg.get("model_role", role))
    _opts = pool_call_options(cfg, options)
    _timeout = timeout if timeout is not None else cfg.get("timeout")
    provider = cfg.get("provider", "ollama")

    if provider == "vllm":
        try:
            result = await _call_vllm_chat(
                role=role,
                base_url=base_url,
                model=model,
                messages=messages,
                tools=tools,
                options=_opts,
                timeout=_timeout,
                disable_thinking=disable_thinking,
                api_key=_role_api_key(role, cfg),  # J27: a model server elsewhere in the house
            )
            elapsed_ms = int((time.perf_counter() - _t0) * 1000)
            _log_llm_call_bg(
                rid=effective_rid,
                source=effective_source,
                role=role,
                model=model,
                latency_ms=elapsed_ms,
                has_tools=bool(result.get("tool_calls")),
                has_think=bool(result.get("think_content")),
                has_images=False,
                recovered=False,
                extra=_extra,
                ok=result.get("ok", False),
                usage=result.get("usage"),
            )
            return result
        except Exception as exc:
            logger.warning("call_llm_chat(%s) vLLM feilet: %s", role, exc)
            return {"ok": False, "error": str(exc), "text": "", "tool_calls": None,
                    "unreachable": _unreachable(exc)}

    if provider == "huggingface":
        try:
            result = await _call_huggingface_chat(
                role=role,
                base_url=base_url,
                model=model,
                messages=messages,
                api_key_env=cfg.get("api_key_env", "CLOUD_API_KEY"),
                options=_opts,
                timeout=_timeout,
            )
            elapsed_ms = int((time.perf_counter() - _t0) * 1000)
            _log_llm_call_bg(
                rid=effective_rid,
                source=effective_source,
                role=role,
                model=model,
                latency_ms=elapsed_ms,
                has_tools=False,
                has_think=False,
                has_images=False,
                recovered=False,
                extra=_extra,
                ok=result.get("ok", False),
            )
            return result
        except Exception as exc:
            logger.warning("call_llm_chat(%s) huggingface feilet: %s", role, exc)
            return {"ok": False, "error": str(exc), "text": "", "tool_calls": None}

    # Ollama /api/chat
    payload: dict = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": _opts or {},
        "think": False if disable_thinking else cfg.get("think", False),
    }
    if cfg.get("keep_warm"):
        payload["keep_alive"] = -1
    if tools:
        payload["tools"] = tools
    if response_format:
        payload["format"] = response_format
    try:
        async with httpx.AsyncClient(timeout=_timeout) as client:
            r = await client.post(
                f"{base_url}/api/chat",
                json=payload,
                headers={"x-kaare-source": "kaare"},
            )
            r.raise_for_status()
            data = r.json()
        msg = data.get("message", {})
        raw_content = (msg.get("content") or "").strip()
        content, think_content, think_closed = strip_think_block(raw_content)
        think_truncated = bool(think_content) and not think_closed and not content
        msg["content"] = content  # keep message-history entry consistent with `text`

        if think_content:
            try:
                log_think(
                    think_text=think_content,
                    response=content,
                    role=role,
                    model=model,
                    rid=effective_rid,
                )
            except Exception:
                pass

        tool_calls = msg.get("tool_calls")
        elapsed_ms = int((time.perf_counter() - _t0) * 1000)
        _log_llm_call_bg(
            rid=effective_rid,
            source=effective_source,
            role=role,
            model=model,
            latency_ms=elapsed_ms,
            has_tools=bool(tool_calls),
            has_think=bool(think_content or msg.get("thinking")),
            has_images=False,
            recovered=False,
            extra=_extra,
            ok=bool(content or tool_calls),
            usage={"prompt_tokens": data.get("prompt_eval_count")},
        )
        return {
            "ok": bool(content or tool_calls),
            "text": content,
            "tool_calls": tool_calls,
            "message": msg,
            "meta": {
                "role": role,
                "model": model,
                "base_url": base_url,
                "think_truncated": think_truncated,
                "done_reason": data.get("done_reason"),
            },
        }
    except Exception as exc:
        logger.warning("call_llm_chat(%s) feilet: %s", role, exc)
        return {"ok": False, "error": str(exc), "text": "", "tool_calls": None,
                "unreachable": _unreachable(exc)}


# A role call without a configured timeout must not hang forever on a remote model.
_ROLE_CALL_TIMEOUT_S = 120


def _unreachable(exc: BaseException) -> bool:
    """The instance could not be reached at all (refused / no route / connect timeout) — as opposed to a model that
    answered badly. P144-s24: only this kind of failure moves a Frigate call to another agent-pool instance."""
    return isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))


def _instance_num_ctx(role: str, base_url: str) -> int | None:
    """num_ctx another Ollama role already uses on this instance — a different value makes Ollama
    reload the model (CLAUDE.md GPU policy), so a role joining an instance must use the same one."""
    url = (base_url or "").rstrip("/")
    for name, cfg in CFG.items():
        if name == role or not isinstance(cfg, dict) or cfg.get("share_with"):
            continue
        if cfg.get("provider", "ollama") != "ollama" or (cfg.get("base_url") or "").rstrip("/") != url:
            continue
        num_ctx = (cfg.get("options") or {}).get("num_ctx")
        if num_ctx:
            return int(num_ctx)
    return None


async def ask_llm_role(
    role: str, prompt: str, images: list[str] | None = None, rid: str = ""
) -> dict[str, Any]:
    """
    One prompt (+ images) to a model role the user picks in the GUI (`frigate`, `frigate_conclude` — P144).

    Lean call (P144-s06c): thinking off, no Kåre system prompt, no Kåre lock — also when the role shares
    Kåre's model. A role that shares another role (`share_with: default`, the shipped default) or is missing
    from llm.yaml is called directly at that role's URL/model/options; a role with its own model at its own.
    ask_llm() — Kåre's chat path — is not used, so a long camera call never makes a user wait for the lock.
    The caller's prompt carries the instructions; an optional `system:` on the role itself is honoured.
    No 9B fallback chain: the callers store a failed call and retry later (s06b `max_attempts`).
    P144-s24: an Ollama role whose instance cannot be *reached* tries the other agent-pool instances (pool_order);
    every one unreachable → `unreachable: True` in the result (the caller keeps the episode waiting, never concludes it).
    """
    own = CFG.get(role) or {}
    target, cfg = _resolve_shared_role(role)
    if not cfg:
        return {"ok": False, "error": f"unknown_role:{role}", "text": "", "tool_calls": None}

    provider = cfg.get("provider", "ollama")
    msg: dict[str, Any] = {"role": "user", "content": prompt}
    if images:
        if provider in ("ollama", "vllm"):
            msg["images"] = images  # vLLM path converts these via _normalise_messages_for_vllm
        else:
            msg["content"] = _ollama_images_to_openai_content(prompt, images)
    messages: list[dict[str, Any]] = []
    system = own.get("system")
    if system:
        messages.append({"role": "system", "content": _resolve_lang_dict(system, get_lang())})
    messages.append(msg)

    options = None  # a shared role keeps the shared role's options, num_ctx included (one value per instance)
    if provider == "ollama" and target == role:
        num_ctx = _instance_num_ctx(role, cfg.get("base_url", ""))
        if num_ctx:
            options = {**(cfg.get("options") or {}), "num_ctx": num_ctx}
    timeout = (
        own.get("timeout")
        or cfg.get("timeout")
        or CFG.get("default", {}).get("timeout")
        or _ROLE_CALL_TIMEOUT_S
    )
    with main_model_background_work() if _runs_on_main_model(cfg) else contextlib.nullcontext():
        result = await call_llm_chat(
            target,
            messages,
            options=options,
            timeout=timeout,
            disable_thinking=True,
            rid=rid,
            source="frigate",
            asked_role=role,
        )
    if not result.get("unreachable") or provider != "ollama":
        return result
    # P144-s24 item 1: the own instance cannot be reached → the next agent-pool instance from config (pool_order: same
    # model, same num_ctx by the GPU policy), still lean and lock-free. One instance = nothing to fail over to.
    own_url = (cfg.get("base_url") or "").rstrip("/")
    for url in pool_order(own_url)[1:]:
        logger.info("ask_llm_role(%s) %s unreachable, trying %s (rid=%s)", role, own_url, url, rid)
        result = await call_llm_chat(
            target,
            messages,
            options=options,
            timeout=timeout,
            disable_thinking=True,
            rid=rid,
            source="frigate",
            base_url=url,
            asked_role=role,
        )
        if not result.get("unreachable"):
            result.setdefault("meta", {})["failover_from"] = own_url
            return result
    return result


def _resolve_shared_role(role: str) -> tuple[str, dict | None]:
    """Follow `share_with` to the role whose endpoint/model is used; a missing role means `default`."""
    target, cfg = role, CFG.get(role)
    for _ in range(len(CFG) + 1):  # bounded: a share_with cycle in a hand-edited llm.yaml must not hang
        if not cfg:
            return "default", CFG.get("default")
        if not cfg.get("share_with"):
            return target, cfg
        target, cfg = cfg["share_with"], CFG.get(cfg["share_with"])
    return "default", CFG.get("default")


def reload_config() -> list[str]:
    """Hot-reload all file-based config caches without restarting the service."""
    global \
        CFG, \
        _LOKASJON_BLOKK, \
        _ASSISTANT_NAME_BLOKK, \
        _LANGUAGE_BLOKK, \
        _PERSONALITY_CORE, \
        _PERSONALITY_MODE, \
        _PERSONALITIES, \
        _HOUSEHOLD_BLOCK, \
        _PERSONALITY_CORES, \
        _PERSONALITY_CORES_LETVEKT, \
        _PERSONALITY_CORES_MINIMAL
    reloaded = []

    try:
        CFG = apply_agent_pool(yaml.safe_load(Path(CFG_PATH).read_text(encoding="utf-8")))
        reloaded.append("llm.yaml")
    except Exception:
        pass

    try:
        _s = yaml.safe_load(Path(_SETTINGS_PATH).read_text(encoding="utf-8")) or {}
        _lok = _s.get("location") or _s.get("lokasjon", {})
        if _lok:
            _city = _lok.get("city") or _lok.get("sted", "")
            _postal = _lok.get("postal_code") or _lok.get("postnummer", "")
            _country = _lok.get("country") or _lok.get("land", "")
            _LOKASJON_BLOKK = {
                _l: t("llm_location_block", _l, city=_city, postal=_postal, country=_country)
                for _l in ("nb", "en", "de")
            }
        else:
            _LOKASJON_BLOKK = {"nb": "", "en": "", "de": ""}
        _aname = _s.get("assistant_name", "").strip()
        _ASSISTANT_NAME_BLOKK = (
            {_l: t("llm_assistant_name_block", _l, name=_aname) for _l in ("nb", "en", "de")}
            if _aname
            else {"nb": "", "en": "", "de": ""}
        )
        _lang = _s.get("kare_language") or _s.get("language", "nb")
        _LANGUAGE_BLOKK = _kare_lang_instruction(_lang)
        reloaded.append("settings.yaml")
    except Exception:
        pass

    try:
        _s2 = yaml.safe_load(Path(_SETTINGS_PATH).read_text(encoding="utf-8")) or {}
        _PERSONALITY_MODE = _s2.get("personality_mode", "standard")
        _rl_lang = _s2.get("kare_language") or _s2.get("language", "nb")
        _PERSONALITY_CORES["nb"] = _load_text(f"{ktsb_root()}/configs/personality_core.md")
        _PERSONALITY_CORES["en"] = _load_text(f"{ktsb_root()}/configs/personality_core_en.md")
        _PERSONALITY_CORES["de"] = _load_text(f"{ktsb_root()}/configs/personality_core_de.md")
        _PERSONALITY_CORES_LETVEKT["nb"] = _load_text(f"{ktsb_root()}/configs/personality_core_letvekt.md")
        _PERSONALITY_CORES_LETVEKT["en"] = _load_text(
            f"{ktsb_root()}/configs/personality_core_letvekt_en.md"
        )
        _PERSONALITY_CORES_LETVEKT["de"] = _load_text(
            f"{ktsb_root()}/configs/personality_core_letvekt_de.md"
        )
        _PERSONALITY_CORES_MINIMAL["nb"] = _load_text(f"{ktsb_root()}/configs/personality_core_minimal.md")
        _PERSONALITY_CORES_MINIMAL["en"] = _load_text(
            f"{ktsb_root()}/configs/personality_core_minimal_en.md"
        )
        _PERSONALITY_CORES_MINIMAL["de"] = _load_text(
            f"{ktsb_root()}/configs/personality_core_minimal_de.md"
        )
        if _PERSONALITY_MODE == "egendefinert":
            _PERSONALITY_CORE = _load_text(
                f"{ktsb_root()}/configs/personality_core_custom.md"
            ) or _get_personality_core(_rl_lang, "standard")
        else:
            _PERSONALITY_CORE = _get_personality_core(_rl_lang, _PERSONALITY_MODE)
        reloaded.append(f"personality_core ({_PERSONALITY_MODE}/{_rl_lang})")
    except Exception:
        pass

    try:
        new_p: dict[str, str] = {}
        for _pp in _glob.glob(f"{ktsb_root()}/configs/personalities/*.md"):
            _key = os.path.splitext(os.path.basename(_pp))[0]
            _text = _load_text(_pp)
            if _text:
                new_p[_key] = _text
        _PERSONALITIES = new_p
        reloaded.append(f"personalities/ ({len(_PERSONALITIES)})")
    except Exception:
        pass

    # personality_self and world context are read live from knowledge_store on
    # every _build_system() call (P105 Fase 3 Step 3) — nothing to reload here
    # anymore, which also removes the staleness class of bug the old cache had.

    try:
        _HOUSEHOLD_BLOCK = _build_household_block()
        reloaded.append("household_visible")
    except Exception:
        pass

    return reloaded
