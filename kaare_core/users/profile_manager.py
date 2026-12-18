"""
Brukerprofil-manager for Kåre.
Per-bruker YAML-profil + rullerende observasjonslogg (maks 90 dager).
Lagres i /kaare/state/users/{user_id}/

Privacy model:
  household_visible: — small set of hardcoded fields, always accessible to Kåre
  private/private_encrypted: — everything else, encrypted with user's PIN key

Vault system:
  When a user is offline (no active session key), agents write SealedBox-encrypted
  vault files (vault_*.bin) to the user's directory. On next login, process_vault_files()
  decrypts and applies them, then deletes the .bin files.
"""

import base64
import hashlib
import json
import logging
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import bcrypt
import yaml

from kaare_core import session_keys
from kaare_core.config import now_local
from kaare_core.crypto import decrypt_dict, decrypt_text, encrypt_dict, encrypt_text, seal, unseal
from kaare_core.paths import ktsb_root
from kaare_core.storage import limits, rotation
from kaare_core.tools.household_state import read_household_state
from kaare_core.tools.i18n import get_lang, t
from kaare_core.users.store import (
    SERVICE_ACCOUNTS,
    SYSTEM_IDENTITIES,
    get_public_key_b64,
    list_users,
)

# Keys kept in plaintext after migration (needed for household context without a session).
# "unlock" must be plaintext so detection works before the user is authenticated.
_PLAINTEXT_KEYS = frozenset(
    {"household_visible", "updated", "meta", "change_log", "flags", "unlock"}
)

logger = logging.getLogger(__name__)

USERS_DIR = ktsb_root() / "state/users"

# Accounts that are system-only — never appear in household block
SYSTEM_ACCOUNTS: set[str] = (
    {"admin"} | SERVICE_ACCOUNTS | set(SYSTEM_IDENTITIES)
)  # no keypair → profiles stay plain

# Hardcoded schema for what is globally visible about each household member.
# Only these fields can ever end up in the household block.
HOUSEHOLD_VISIBLE_FIELDS: dict[str, Any] = {
    "preferred_name": None,  # what to call them
    "role": None,  # family | admin | guest
    "age": None,  # integer or null
    "key_facts": [],  # ["nøttallergi", "vegetarianer"]
    "current_context": [],  # list of {text, set, expires, trigger} — or legacy string
    "recent_updates": [],  # ["Farget håret rosa 2026-05-10"]
    "notify_channel": "sound_node",  # sound_node | push | chat | silent
}


def _user_dir(user_id: str) -> Path:
    d = USERS_DIR / user_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _get_session_key(user_id: str, allow_system_key: bool = False) -> "bytes | None":
    """Return the user's private key: live session first, then system key if allow_system_key (P87).

    Confirmed background callers only — see session_keys.py::resolve_key_sync() for
    the interactive/GUI-facing restriction.
    """
    try:
        return session_keys.resolve_key_sync(user_id, allow_system_key=allow_system_key)
    except Exception:
        return None


def _read_obs_text(user_id: str, allow_system_key: bool = False) -> str:
    """Read observations content — from .enc (decrypted) or .md (plaintext)."""
    user_dir = _user_dir(user_id)
    enc_path = user_dir / "observations.enc"
    plain_path = user_dir / "observations.md"
    if enc_path.exists():
        private_key = _get_session_key(user_id, allow_system_key=allow_system_key)
        if not private_key:
            return ""
        try:
            return decrypt_text(enc_path.read_text(encoding="utf-8"), private_key)
        except Exception as e:
            logger.warning(f"[OBS] decrypt failed for {user_id}: {e}")
            return ""
    if plain_path.exists():
        try:
            return plain_path.read_text(encoding="utf-8")
        except Exception:
            return ""
    return ""


def _write_obs_text(user_id: str, content: str, allow_system_key: bool = False) -> None:
    """Write observations — encrypted (.enc) if a key is available, else plaintext (.md).

    allow_system_key=True (P87): closes the plaintext-fallback landmine for any future
    unattended caller that writes directly instead of going through the vault mechanism
    (see _vault_or_write_observation in kaare_reflection.py, which is preferred and
    needs no session/system key at all since SealedBox only needs the public key).
    """
    user_dir = _user_dir(user_id)
    enc_path = user_dir / "observations.enc"
    plain_path = user_dir / "observations.md"
    private_key = _get_session_key(user_id, allow_system_key=allow_system_key)
    if private_key and user_id not in SYSTEM_ACCOUNTS:
        try:
            enc_path.write_text(encrypt_text(content, private_key), encoding="utf-8")
            if plain_path.exists():
                plain_path.unlink()
            return
        except Exception as e:
            logger.warning(f"[OBS] write encryption failed for {user_id}: {e}")
    plain_path.write_text(content, encoding="utf-8")


_TEMPLATE_PATH = ktsb_root() / "configs/profile_template.yaml"


def _empty_profile(user_id: str) -> dict:
    try:
        profile = yaml.safe_load(_TEMPLATE_PATH.read_text(encoding="utf-8")) or {}
    except Exception:
        profile = {}
    profile["meta"] = {
        "user_id": user_id,
        "display_name": user_id,
        "role": None,
        "created": now_local().strftime("%Y-%m-%d"),
        "last_updated": now_local().strftime("%Y-%m-%d"),
        "kare_summary": None,
    }
    return profile


_PROMPT_TOP_LABELS = {
    "preferred_name": "Foretrukket navn",
    "language": "Språk",
    "personality_summary": "Hvem er denne personen",
    "communication_style": "Kommunikasjonsstil",
    "response_length_preference": "Svar-lengde",
    "formality_with_kare": "Tone med Kåre",
    "proactivity_preference": "Proaktivitet",
    "key_values": "Kjerneverdier",
    "topics_to_avoid": "Ikke snakk om",
    "topics_to_flag": "Alltid ta opp",
    "current_context": "Nåværende kontekst",
    "curiosity": "Kåre lurer fortsatt på",
}


def _is_new_user(user_id: str, prompt_top: dict) -> bool:
    """True if Kåre has no meaningful knowledge about this user yet."""
    skip = {"language", "preferred_name"}
    filled = [
        k for k, v in prompt_top.items() if k not in skip and v is not None and v != [] and v != ""
    ]
    if filled:
        return False
    user_dir = _user_dir(user_id)
    enc_path = user_dir / "observations.enc"
    plain_path = user_dir / "observations.md"
    if enc_path.exists():
        return enc_path.stat().st_size < 100
    return not plain_path.exists() or plain_path.stat().st_size < 100


def get_profile_prompt_top(user_id: str) -> str:
    """Format prompt_top section of profile.yaml for injection into system prompt."""
    lang = get_lang(user_id)
    profile = load_profile(user_id)
    top = profile.get("prompt_top")
    if not isinstance(top, dict):
        top = {}

    new_user = _is_new_user(user_id, top)

    lines = []
    for key, label in _PROMPT_TOP_LABELS.items():
        val = top.get(key)
        if val is None or val == [] or val == "":
            continue
        if isinstance(val, list):
            lines.append(f"- **{label}:** {', '.join(str(v) for v in val)}")
        else:
            lines.append(f"- **{label}:** {val}")

    name = top.get("preferred_name") or user_id

    if not lines:
        if new_user:
            return f"# Bruker: {name}\n" + t("prof_unknown_user", lang)
        return ""

    return f"# Brukerprofil: {name}\n" + "\n".join(lines)


def init_profile(user_id: str, display_name: str) -> None:
    """Create profile.yaml on user creation with the admin-set display_name locked in meta."""
    path = _user_dir(user_id) / "profile.yaml"
    profile = load_profile(user_id) if path.exists() else _empty_profile(user_id)
    profile["meta"]["display_name"] = display_name
    save_profile(user_id, profile)


def get_display_name(user_id: str) -> str:
    """Return preferred_name (if set by user) or admin-set display_name, else user_id."""
    profile = load_profile(user_id)
    preferred = (profile.get("prompt_top") or {}).get("preferred_name")
    if preferred:
        return preferred
    return (profile.get("meta") or {}).get("display_name") or user_id


def get_section_fields(section: str) -> list[str]:
    """Return the template-defined field names for a section, or [] if the section
    itself isn't a valid dict-shaped template section. Used to stop LLM-driven writes
    from inventing new field names outside the schema (schema drift)."""
    template = _empty_profile("_schema_probe")
    sec = template.get(section)
    return list(sec.keys()) if isinstance(sec, dict) else []


def get_writable_sections() -> list[str]:
    """Return the section names Kåre/Miss Kåre can target with set_field — every
    dict-shaped template section except household_visible and meta, which have their
    own dedicated write paths. Derived live from profile_template.yaml, not hardcoded,
    so it can never drift out of sync with the schema."""
    template = _empty_profile("_schema_probe")
    return [
        k
        for k, v in template.items()
        if isinstance(v, dict) and k not in ("household_visible", "meta")
    ]


def _fill_missing_sections(profile: dict, user_id: str) -> dict:
    """Ensure every template-defined section is present (as its empty skeleton) so a
    single action='read' reveals the full schema, even for sections this user has
    never had written to. Only fills missing top-level section keys — never touches
    a section that already has content."""
    template = _empty_profile(user_id)
    for key, val in template.items():
        if key not in profile and isinstance(val, dict):
            profile[key] = val
    return profile


def load_profile(user_id: str, allow_system_key: bool = False) -> dict:
    path = _user_dir(user_id) / "profile.yaml"
    if not path.exists():
        return _empty_profile(user_id)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _empty_profile(user_id)
        if "private_encrypted" in data:
            private_key = _get_session_key(user_id, allow_system_key=allow_system_key)
            if private_key:
                try:
                    private_data = decrypt_dict(data["private_encrypted"], private_key)
                    merged = {k: v for k, v in data.items() if k != "private_encrypted"}
                    merged.update(private_data)
                    return _fill_missing_sections(merged, user_id)
                except Exception as e:
                    logger.warning(f"[PROFILE] decrypt failed for {user_id}: {e}")
            # No session or decrypt failed — return without private data
            return {k: v for k, v in data.items() if k != "private_encrypted"}
        return _fill_missing_sections(data, user_id)
    except Exception:
        return _empty_profile(user_id)


def _private_on_disk(path: Path):
    """The encrypted private part already in the file, or None. A save without the person's key keeps it as it is."""
    try:
        if path.exists():
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("private_encrypted"):
                return data["private_encrypted"]
    except Exception as e:
        logger.warning(f"[PROFILE] could not read the private part before saving: {e}")
    return None


def save_profile(user_id: str, profile: dict, allow_system_key: bool = False) -> None:
    profile["updated"] = now_local().strftime("%Y-%m-%d")
    path = _user_dir(user_id) / "profile.yaml"
    private_key = None
    if user_id not in SYSTEM_ACCOUNTS:
        private_key = _get_session_key(user_id, allow_system_key=allow_system_key)
    if private_key:
        plaintext: dict = {}
        private_data: dict = {}
        for k, v in profile.items():
            if k in _PLAINTEXT_KEYS:
                plaintext[k] = v
            else:
                private_data[k] = v
        if private_data:
            try:
                plaintext["private_encrypted"] = encrypt_dict(private_data, private_key)
            except Exception as e:
                logger.warning(f"[PROFILE] save encryption failed for {user_id}: {e}")
                plaintext.update(private_data)
        to_write = plaintext
    else:
        to_write = profile
        if "private_encrypted" not in profile:  # loaded without the person's key: never drop their private part
            kept = _private_on_disk(path)
            if kept is not None:
                to_write = {**profile, "private_encrypted": kept}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        yaml.dump(to_write, allow_unicode=True, default_flow_style=False, sort_keys=False),
        encoding="utf-8",
    )
    tmp.replace(path)


def get_profile_flag(user_id: str, flag_name: str) -> bool:
    """Read a boolean flag from profile['flags'] section. Returns False if not set."""
    profile = load_profile(user_id)
    return bool(profile.get("flags", {}).get(flag_name, False))


def set_profile_flag(user_id: str, flag_name: str, value: bool) -> None:
    """Set a boolean flag in profile['flags'] section."""
    profile = load_profile(user_id)
    profile.setdefault("flags", {})[flag_name] = value
    save_profile(user_id, profile)


def update_profile_field(user_id: str, field: str, value: Any, reason: str) -> None:
    """Oppdater ett felt i profilen og logg endringen."""
    profile = load_profile(user_id)
    profile[field] = value
    profile.setdefault("change_log", []).append(
        {
            "date": now_local().strftime("%Y-%m-%d"),
            "field": field,
            "reason": reason,
        }
    )
    profile["change_log"] = profile["change_log"][-50:]
    save_profile(user_id, profile)


# One id per saved observation (BUG-log 2026-12-07: a receipt points at ONE save). It is written in the observation's
# own text — so it is encrypted with it, never in clear — and the receipt ref names it. Lines from before carry none:
# they are read as before, and a change to one is named by a hash of that line (`line-…`), never by the search text.
_OBS_ID_RE = re.compile(r"obs-[0-9a-f]{10}")


def _new_obs_id(user_id: str, text: str) -> str:
    seed = f"{now_local().isoformat(timespec='microseconds')}|{user_id}|{text}"
    return "obs-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:10]


def _line_id(line: str, section_id: str | None) -> str:
    """The id a changed line is named by: its own id, else its dated section's id, else a hash of the line itself."""
    m = _OBS_ID_RE.search(line)
    if m:
        return m.group(0)
    if section_id:
        return section_id
    return "line-" + hashlib.sha1(line.strip().encode("utf-8")).hexdigest()[:10]


def add_observation(user_id: str, text: str, allow_system_key: bool = False) -> str:
    """Legg til en dagsbasert observasjon, trim etterpå. Kryptert hvis sesjonsnøkkel tilgjengelig.
    Returns the observation's id (written on its dated header line, `## YYYY-MM-DD [obs-…]`)."""
    date_str = now_local().strftime("%Y-%m-%d")
    obs_id = _new_obs_id(user_id, text.strip())
    entry = f"\n## {date_str} [{obs_id}]\n{text.strip()}\n"
    content = _read_obs_text(user_id, allow_system_key=allow_system_key) + entry
    _write_obs_text(user_id, content, allow_system_key=allow_system_key)
    _trim_observations(user_id, allow_system_key=allow_system_key)
    return obs_id


def update_nested_profile_field(user_id: str, section: str, field: str, value: str) -> str:
    """
    Write a specific section.field in profile.yaml.
    If the current field is a list, appends value as a new item.
    If the current field is null/string, replaces it.

    Existing users' stored profiles only contain the sections that have actually been
    written to before (e.g. just prompt_top) — the other 18 template sections
    (identity, relationships_and_family, interests_and_hobbies, ...) are defined in
    profile_template.yaml but were never materialized for them. A section that is valid
    per the template but missing from this user's profile is auto-vivified as an empty
    dict rather than rejected — otherwise the schema is visible but unwritable.
    """
    profile = load_profile(user_id)
    sec = profile.get(section)
    if not isinstance(sec, dict):
        template = _empty_profile(user_id)
        if not isinstance(template.get(section), dict):
            return f"Unknown section: '{section}'"
        sec = {}
    current = sec.get(field)
    if isinstance(current, list):
        if value.strip():
            sec[field] = [*current, value.strip()]
    else:
        sec[field] = value.strip() if value.strip() else None
    profile[section] = sec
    if isinstance(profile.get("meta"), dict):
        profile["meta"]["last_updated"] = now_local().strftime("%Y-%m-%d")
    save_profile(user_id, profile)
    return "OK"


def vault_or_update_nested_field(user_id: str, section: str, field: str, value: str, source: str = "user") -> str:
    """
    Write a nested profile field (see update_nested_profile_field), but vault it
    (SealedBox-encrypted with the user's public key, no session needed) instead of
    writing directly when the user has no active session right now.

    Matters because save_profile() falls back to writing the ENTIRE profile as
    plaintext when no session key is available — correct for interactive use (a session
    always exists then) but wrong for unattended callers like the nightly reflection
    meeting, which never has one. Mirrors the existing flat-field pattern
    (kaare_reflection.py::_vault_or_update_profile) for the nested case.
    """
    if _get_session_key(user_id) is not None:
        return update_nested_profile_field(user_id, section, field, value)
    payload = {"type": "profile_field_nested", "section": section, "field": field, "value": value, "source": source}
    if write_vault_entry(user_id, payload):
        return "Vaulted (encrypted, applied on next login)"
    # No public key yet (user never migrated to encryption) — same fallback
    # _vault_or_update_profile uses for the flat case.
    return update_nested_profile_field(user_id, section, field, value)


def read_profile_yaml_as_text(user_id: str) -> str:
    """Return profile.yaml content as readable text, skipping null/empty fields."""
    profile = load_profile(user_id)
    lines = []
    for section, content in profile.items():
        if section in ("change_log",):
            continue
        if isinstance(content, dict):
            filled = {k: v for k, v in content.items() if v is not None and v != [] and v != ""}
            if filled:
                lines.append(f"\n[{section}]")
                for k, v in filled.items():
                    lines.append(f"  {k}: {v}")
        elif content is not None and content != "":
            lines.append(f"{section}: {content}")
    return "\n".join(lines) if lines else t("prof_no_data", get_lang(user_id))


def get_recent_observations(user_id: str, days: int = 14, allow_system_key: bool = False) -> str:
    """Returner observasjoner fra siste N dager (kryptert eller klartekst)."""
    content = _read_obs_text(user_id, allow_system_key=allow_system_key)
    if not content:
        return t("prof_no_observations", get_lang(user_id))
    cutoff = (now_local() - timedelta(days=days)).strftime("%Y-%m-%d")
    lines = content.splitlines()
    result, include = [], False
    for line in lines:
        if line.startswith("## "):
            include = line[3:].strip()[:10] >= cutoff
        if include:
            result.append(line)
    return "\n".join(result).strip() if result else t("prof_no_observations", get_lang(user_id))


def _obs_limit_bytes() -> int:
    return limits.get_bytes("observations_mb")


def _trim_observations(user_id: str, allow_system_key: bool = False) -> None:
    """Over the size limit the oldest dated sections go first (P150: size, not 90 days; 0 = off). The preamble above the
    first «## YYYY-MM-DD» (the always-in-prompt top part) stays. Settings → Logs/Storage (storage_limits.observations_mb).

    allow_system_key must match whatever add_observation() was just called with —
    otherwise this would read back "" (no key to decrypt the .enc file it just wrote)
    and overwrite the fresh observation with a blank one (P87 — caught during Phase 5).
    """
    content = _read_obs_text(user_id, allow_system_key=allow_system_key)
    if not content:
        return
    trimmed = rotation.trim_dated_sections(content, _obs_limit_bytes())
    if trimmed != content:
        _write_obs_text(user_id, trimmed, allow_system_key=allow_system_key)


def _section_ids(lines: list[str]) -> list[str | None]:
    """For each line: the id on the dated header of the section it stands in (None before the first / an old header)."""
    out: list[str | None] = []
    current: str | None = None
    for ln in lines:
        if ln.startswith("## "):
            m = _OBS_ID_RE.search(ln)
            current = m.group(0) if m else None
        out.append(current)
    return out


def delete_observation_lines(user_id: str, fragment: str) -> list[str]:
    """Delete the lines that contain the fragment. Returns the ids of the lines removed ([] = nothing found)."""
    content = _read_obs_text(user_id)
    if not content:
        return []
    lines = content.splitlines(keepends=True)
    owners = _section_ids(lines)
    removed, remaining = [], []
    for ln, sid in zip(lines, owners, strict=True):
        if fragment.lower() in ln.lower():
            removed.append(_line_id(ln, sid))
        else:
            remaining.append(ln)
    if not removed:
        return []
    _write_obs_text(user_id, "".join(remaining))
    return list(dict.fromkeys(removed))


def edit_observation_lines(user_id: str, fragment: str, new_text: str) -> list[str]:
    """Replace the lines that contain the fragment with new_text. Each changed line gets its own new id in its date
    marker (`[YYYY-MM-DD obs-…] text`). Returns those ids ([] = nothing found)."""
    content = _read_obs_text(user_id)
    if not content:
        return []
    lines = content.splitlines(keepends=True)
    result, ids = [], []
    date = now_local().strftime("%Y-%m-%d")
    for line in lines:
        if fragment.lower() in line.lower():
            obs_id = _new_obs_id(user_id, f"{len(ids)}|{new_text.strip()}")
            result.append(f"[{date} {obs_id}] {new_text.strip()}\n")
            ids.append(obs_id)
        else:
            result.append(line)
    if not ids:
        return []
    _write_obs_text(user_id, "".join(result))
    return ids


def delete_observation_fragment(user_id: str, fragment: str) -> tuple[bool, int]:
    """Delete lines from observations that contain the fragment. Returns (found_and_deleted, count_deleted)."""
    removed = delete_observation_lines(user_id, fragment)
    return bool(removed), len(removed)


def edit_observation_fragment(user_id: str, fragment: str, new_text: str) -> tuple[bool, int]:
    """Replace lines containing fragment with new_text. Returns (found_and_changed, count_changed)."""
    ids = edit_observation_lines(user_id, fragment, new_text)
    return bool(ids), len(ids)


# ── Voice unlock config ────────────────────────────────────────────────────────

_SPOKEN_DIGITS: dict[str, str] = {
    "en": "1",
    "ett": "1",
    "én": "1",
    "one": "1",
    "eins": "1",
    "to": "2",
    "two": "2",
    "zwei": "2",
    "tre": "3",
    "three": "3",
    "drei": "3",
    "fire": "4",
    "four": "4",
    "vier": "4",
    "fem": "5",
    "five": "5",
    "fünf": "5",
    "seks": "6",
    "six": "6",
    "sechs": "6",
    "sju": "7",
    "syv": "7",
    "seven": "7",
    "sieben": "7",
    "åtte": "8",
    "eight": "8",
    "acht": "8",
    "ni": "9",
    "nine": "9",
    "neun": "9",
    "null": "0",
    "zero": "0",
    "nul": "0",
}


def _normalize_spoken_pin(text: str) -> str:
    """Convert spoken PIN to digit string. '1 2 3 4' or 'en to tre fire' → '1234'."""
    text = text.strip()
    digits_only = re.sub(r"[^0-9]", "", text)
    if digits_only:
        return digits_only
    words = [w.strip(".,!?") for w in text.lower().split()]
    result = [_SPOKEN_DIGITS[w] for w in words if w in _SPOKEN_DIGITS]
    return "".join(result) if len(result) == len(words) and result else ""


def get_unlock_config(user_id: str) -> dict:
    """Return unlock config for a user — never includes the PIN hash."""
    profile = load_profile(user_id)
    unlock = profile.get("unlock") or {}
    return {
        "method": unlock.get("method", "none"),
        "phrase": unlock.get("phrase", ""),
        "global_lists": bool(unlock.get("global_lists", False)),
    }


def set_unlock_config(
    user_id: str,
    method: str,
    phrase: str = "",
    pin: str = "",
    global_lists: bool = False,
) -> None:
    """Save unlock config. Hashes PIN with bcrypt. Clears irrelevant fields."""
    if method not in ("phrase", "pin", "both", "none"):
        method = "none"
    profile = load_profile(user_id)
    existing_hash = (profile.get("unlock") or {}).get("pin_hash", "")

    unlock: dict[str, Any] = {"method": method, "global_lists": bool(global_lists)}
    unlock["phrase"] = phrase.strip() if method in ("phrase", "both") else ""

    if method in ("pin", "both"):
        if pin:
            unlock["pin_hash"] = bcrypt.hashpw(pin.encode(), bcrypt.gensalt()).decode()
        else:
            unlock["pin_hash"] = existing_hash  # keep existing if no new PIN supplied
    else:
        unlock["pin_hash"] = ""

    profile["unlock"] = unlock
    save_profile(user_id, profile)


def check_unlock_phrase(user_id: str, text: str) -> tuple[bool, str]:
    """Check if text starts with the user's phrase. Returns (matched, remainder)."""
    profile = load_profile(user_id)
    unlock = profile.get("unlock") or {}
    if unlock.get("method") not in ("phrase", "both"):
        return False, text
    phrase = unlock.get("phrase", "").strip().lower()
    if not phrase:
        return False, text
    t_lower = text.strip().lower()
    if t_lower.startswith(phrase):
        remainder = text.strip()[len(phrase) :].lstrip(" ,.")
        return True, remainder
    return False, text


def check_unlock_pin(user_id: str, text: str) -> bool:
    """Return True if text (after digit normalization) matches the user's PIN."""
    profile = load_profile(user_id)
    unlock = profile.get("unlock") or {}
    if unlock.get("method") not in ("pin", "both"):
        return False
    pin_hash = unlock.get("pin_hash", "")
    if not pin_hash:
        return False
    normalized = _normalize_spoken_pin(text.strip())
    if not normalized:
        return False
    try:
        return bcrypt.checkpw(normalized.encode(), pin_hash.encode())
    except Exception:
        return False


# ── Vault system (agent-writes when user is offline) ─────────────────────────────


def write_vault_entry(user_id: str, payload: dict) -> bool:
    """
    Encrypt and write a vault entry for a user who is currently offline.
    Uses the user's public key (SealedBox) — no session key needed.
    Returns True if written, False if the user has no public key (not yet migrated).
    """
    try:
        pub_key_b64 = get_public_key_b64(user_id)
        if not pub_key_b64:
            return False
        pub_key_bytes = base64.b64decode(pub_key_b64)
        json_text = json.dumps(payload, ensure_ascii=False)
        encrypted = seal(json_text, pub_key_bytes)
        ts = now_local().strftime("%Y%m%d-%H%M%S-%f")
        vault_path = _user_dir(user_id) / f"vault_{ts}.bin"
        vault_path.write_text(encrypted, encoding="utf-8")
        logger.info(f"[VAULT] wrote vault entry for {user_id}: type={payload.get('type')}")
        return True
    except Exception as e:
        logger.error(f"[VAULT] failed to write vault entry for {user_id}: {e}")
        return False


def _apply_vault_payload(user_id: str, payload: dict) -> None:
    """Apply a decrypted vault payload to the user's profile."""
    ptype = payload.get("type")
    if ptype == "observation":
        add_observation(user_id, payload["text"])
    elif ptype == "profile_field":
        update_profile_field(
            user_id,
            payload["field"],
            payload["value"],
            payload.get("reason", "Fra vault"),
        )
    elif ptype == "profile_field_nested" and payload.get("source") == "user":
        update_nested_profile_field(
            user_id,
            payload["section"],
            payload["field"],
            payload["value"],
        )
    elif ptype in ("profile_field_nested", "ktsb_guess"):
        # J26: the profile holds only what the person said; anything else (the night meeting, and old entries that carry
        # no source) becomes a labelled guess in KTSB's own file — nothing lost, nothing written into the profile.
        # PLC0415: ktsb_file imports this module (vault + profile) — a real import cycle
        from kaare_core.users import ktsb_file  # noqa: PLC0415

        entry = payload.get("entry") or ktsb_file._entry(payload["section"], payload["field"], payload["value"],
                                                        payload.get("source") or "unknown_vault", "", None,
                                                        "vault entry without a source (J26)")
        if not ktsb_file.store_entry(user_id, entry):
            raise RuntimeError("KTSB file not writable now")  # the vault file stays for the next login
    else:
        logger.warning(f"[VAULT] unknown payload type '{ptype}' for {user_id}")


def process_vault_files(user_id: str, private_key_bytes: bytes) -> int:
    """
    Decrypt and apply all pending vault files for a user on login.
    Returns the number of vault entries successfully processed.
    Failed files are left in place for retry on next login.
    """

    user_dir = _user_dir(user_id)
    vault_files = sorted(user_dir.glob("vault_*.bin"))
    if not vault_files:
        return 0
    processed = 0
    for vf in vault_files:
        try:
            encrypted = vf.read_text(encoding="utf-8")
            json_text = unseal(encrypted, private_key_bytes)
            payload = json.loads(json_text)
            _apply_vault_payload(user_id, payload)
            vf.unlink()
            processed += 1
            logger.info(f"[VAULT] applied {vf.name} for {user_id}")
        except Exception as e:
            logger.error(f"[VAULT] failed to process {vf.name} for {user_id}: {e}")
    if processed:
        logger.info(f"[VAULT] processed {processed} vault entries for {user_id}")
    return processed


# ── Household visible (global, no PIN needed) ─────────────────────────────────


def get_household_visible(user_id: str) -> dict:
    """Return household_visible section for a user (no PIN needed).
    Auto-initializes from existing profile data on first call."""
    profile = load_profile(user_id)
    hv = profile.get("household_visible")
    if isinstance(hv, dict):
        result = {}
        for field, default in HOUSEHOLD_VISIBLE_FIELDS.items():
            result[field] = hv.get(field, default)
        if not result["preferred_name"]:
            result["preferred_name"] = user_id
        return result

    # Auto-initialize from existing flat profile
    hv_new: dict[str, Any] = dict(HOUSEHOLD_VISIBLE_FIELDS)

    # Seed preferred_name from identity.known_name or user_id
    identity = profile.get("identity", {})
    if isinstance(identity, dict):
        hv_new["preferred_name"] = identity.get("known_name") or user_id
    else:
        hv_new["preferred_name"] = user_id

    # Seed role from meta if present
    meta = profile.get("meta", {})
    if isinstance(meta, dict) and meta.get("role"):
        hv_new["role"] = meta["role"]

    # Save the initialized section (best effort — may fail in test/read-only contexts)
    try:
        profile["household_visible"] = hv_new
        save_profile(user_id, profile)
    except Exception:
        pass
    return hv_new


_LIST_KEEP = 10


def _as_entries(raw) -> list:
    """A list field as a list, whatever shape is on disk: None → [], a legacy string or one dict → [it]."""
    if raw is None:
        return []
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, str):
        return [raw] if raw.strip() else []
    if isinstance(raw, dict):
        return [raw]
    return []


def _with_entry(raw, entry: dict) -> list:
    """Add a structured entry to the person's list and leave their other entries alone. An entry with a `trigger`
    (e.g. `household_home`) is ONE per person: a newer one replaces the older one with the same trigger."""
    items = _as_entries(raw)
    trigger = entry.get("trigger")
    if trigger:
        items = [e for e in items if not (isinstance(e, dict) and e.get("trigger") == trigger)]
    else:
        items = [e for e in items if e != entry]
    items.append(entry)
    return items[-_LIST_KEEP:]


def update_household_visible(user_id: str, field: str, value: Any) -> str:
    """Write a single field to household_visible. Field must be in HOUSEHOLD_VISIBLE_FIELDS."""
    if field not in HOUSEHOLD_VISIBLE_FIELDS:
        valid = list(HOUSEHOLD_VISIBLE_FIELDS.keys())
        return f"Unknown field: '{field}'. Valid: {valid}"
    profile = load_profile(user_id)
    if "household_visible" not in profile:
        profile["household_visible"] = dict(HOUSEHOLD_VISIBLE_FIELDS.items())
    hv = profile["household_visible"]
    default = HOUSEHOLD_VISIBLE_FIELDS[field]
    if isinstance(default, list):
        if isinstance(value, list):
            hv[field] = value
        elif isinstance(value, dict):  # a structured entry ({text, set, expires, trigger}) — was silently dropped
            hv[field] = _with_entry(hv.get(field), value)
        elif value and isinstance(value, str):
            existing = _as_entries(hv.get(field))
            if value not in existing:
                existing.append(value)
            hv[field] = existing[-_LIST_KEEP:]  # keep at most 10 recent entries
    else:
        hv[field] = value
    profile["household_visible"] = hv
    save_profile(user_id, profile)
    return f"Hus-profil oppdatert: {field} = {value}"


def get_all_household_visible() -> dict[str, dict]:
    """Read household_visible for ALL personal users. Used for system prompt injection.

    Only registered people (users.db) count — a leftover profile folder (test users, a deleted
    user) must never appear in Kåre's picture of the household (P120 Phase 5; it iterated the
    folders, so «testfix» and «testbruker_ny2» were injected into every chat)."""
    result: dict[str, dict] = {}
    try:
        registered = {u["username"] for u in list_users()}
        for entry in sorted(USERS_DIR.iterdir()):
            if not entry.is_dir():
                continue
            user_id = entry.name
            if user_id in SYSTEM_ACCOUNTS or user_id not in registered:
                continue
            if not (entry / "profile.yaml").exists():
                continue
            result[user_id] = get_household_visible(user_id)
    except Exception:
        pass
    return result


def _resolve_current_context(raw) -> list[str]:
    """Return active context texts from current_context field.

    Handles two formats:
    - Legacy string: returned as-is if non-empty.
    - New list of {text, set, expires, trigger}: expired and trigger-cleared entries are filtered.
    """
    if not raw:
        return []
    if isinstance(raw, str):
        return [raw] if raw.strip() else []
    if not isinstance(raw, list):
        return []
    today_str = now_local().strftime("%Y-%m-%d")
    household_mode = "home"
    try:
        household_mode = read_household_state().get("mode", "home")
    except Exception:
        pass
    result = []
    for entry in raw:
        if not isinstance(entry, dict):
            if isinstance(entry, str) and entry.strip():
                result.append(entry)
            continue
        expires = entry.get("expires")
        if expires and str(expires) < today_str:
            continue
        trigger = entry.get("trigger")
        if trigger == "household_home" and household_mode == "home":
            continue
        text = entry.get("text", "").strip()
        if text:
            result.append(text)
    return result


def format_household_block(all_visible: dict[str, dict]) -> str:
    """Format all household_visible data as a compact system prompt block."""
    if not all_visible:
        return ""
    lines = ["### Husstanden"]
    for user_id, hv in all_visible.items():
        name = hv.get("preferred_name") or user_id
        role = hv.get("role")
        age = hv.get("age")
        key_facts = hv.get("key_facts") or []
        context_texts = _resolve_current_context(hv.get("current_context"))
        recent_updates = hv.get("recent_updates") or []

        parts = []
        if role:
            parts.append(role)
        if age:
            parts.append(str(age))
        header = f"**{name}**"
        if parts:
            header += f" ({', '.join(parts)})"
        header += ":"

        details = []
        if key_facts:
            details.append(", ".join(key_facts))
        details.extend(context_texts)
        details.extend(recent_updates[-3:])

        line = header + (" " + ". ".join(details) + "." if details else "")
        lines.append(f"- {line}")
    return "\n".join(lines)
