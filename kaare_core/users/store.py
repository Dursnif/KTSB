"""
Kåre brukerdatabase — SQLite.

Lagrer brukere lokalt. Ingen sky, ingen tredjepart.
Fil: /kaare/state/users/users.db

Roller: child | teen | young_adult | adult | admin
System roles (P120): household (user global_user) | stranger (user unknown_user)
"""

import base64
import contextlib
import itertools
import json
import logging
import os
import secrets
import sqlite3
import time
from datetime import UTC, datetime, timedelta

from kaare_core.config import get_settings as _get_settings
from kaare_core.paths import ktsb_root
from kaare_core.storage import sqlite_files

logger = logging.getLogger(__name__)

DB_PATH = ktsb_root() / "state/users/users.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    username         TEXT    NOT NULL UNIQUE,
    display_name     TEXT    NOT NULL,
    role             TEXT    NOT NULL DEFAULT 'adult',
    pin_hash         TEXT    NOT NULL,
    avatar           TEXT    NOT NULL DEFAULT '',
    is_active        INTEGER NOT NULL DEFAULT 1,
    must_change_pin  INTEGER NOT NULL DEFAULT 0,
    pin_expires_at   TEXT,
    personality      TEXT    NOT NULL DEFAULT 'standard',
    created_at       TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_users_username ON users(username);
"""

TEMP_PIN_TTL_HOURS = 1
ADMIN_TEMP_PIN_TTL_MINUTES = 10

# Roles a person can be given.
PERSON_ROLES = {"child", "teen", "young_adult", "adult", "admin"}
# System identities (P120): users that represent an unidentified speaker, not a person. They
# exist so their tools/knowledge/learning-influence can be set in the GUI like any user, but
# they can never log in, be deleted, renamed, get a PIN, or change role.
#   global_user  — unrecognised person inside the house, most likely a household member
#   unknown_user — untrusted person (outdoor/door node, or any unidentified caller)
SYSTEM_IDENTITIES: dict[str, dict] = {
    "global_user": {
        "role": "household",
        "display_name": "Household (unrecognised voice)",
        "avatar": "🏠",
    },
    "unknown_user": {"role": "stranger", "display_name": "Unknown person", "avatar": "❔"},
}
SYSTEM_ROLES = {v["role"] for v in SYSTEM_IDENTITIES.values()}
# Service accounts (P144): Kåre's own processes and the Frigate system user. Unlike the system
# identities they have no row here at all — no PIN, JWT or keypair, never listed as a person —
# but their names are reserved so no person can be created with them.
SERVICE_ACCOUNTS = {"kare", "frigate"}
VALID_ROLES = PERSON_ROLES | SYSTEM_ROLES


def is_system_identity(username: str) -> bool:
    return username in SYSTEM_IDENTITIES


# Ids that mean «nobody identified» — a voice unlock (fP59) may replace them with the person.
ANONYMOUS_IDS = {"global", *SYSTEM_IDENTITIES}


def resolve_request_user(user_id: str | None) -> str:
    """Who a /api/generate request acts as (P120 Phase 1).

    - a registered person or a system identity → itself
    - no id / the shared scope id «global» → global_user (an unidentified speaker inside;
      the voice paths send no id today — Phase 2 makes callers explicit)
    - anything else (made-up or deleted user) → unknown_user — never admin (fail closed)"""
    uid = (user_id or "").strip()
    if not uid or uid == "global":
        return "global_user"
    if is_system_identity(uid) or get_user(uid):
        return uid
    logger.warning("[USERS] request for unknown user_id %r → unknown_user", uid)
    return "unknown_user"


VALID_VPN_ACCESS = {"local_only", "ai_only", "full_access"}


def _get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite_files.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    conn = _get_conn()
    try:
        conn.executescript(_SCHEMA)
        _migrate(conn)
        conn.commit()
        _ensure_admin(conn)
        _heal_locked_out_first_admin(conn)
        _replace_untouched_public_pin(conn)
        _ensure_system_identities(conn)
    finally:
        conn.close()


def _ensure_system_identities(conn: sqlite3.Connection) -> None:
    """Create the P120 system identities if missing (idempotent, runs at every start).

    The PIN hash is of 32 random bytes that are thrown away — and login() refuses these
    usernames explicitly — so they can never be logged into. An existing row with the same
    username that is not a system role is left alone and logged (never overwritten)."""
    for username, spec in SYSTEM_IDENTITIES.items():
        row = conn.execute("SELECT role FROM users WHERE username=?", (username,)).fetchone()
        if row:
            if row["role"] != spec["role"]:
                logger.warning(
                    "[USERS] %s exists with role %s — expected system role %s; left as is",
                    username,
                    row["role"],
                    spec["role"],
                )
            continue
        ts = datetime.now(UTC).isoformat(timespec="seconds")
        conn.execute(
            """INSERT INTO users (username, display_name, role, pin_hash, avatar,
                                  must_change_pin, pin_expires_at, created_at)
               VALUES (?, ?, ?, ?, ?, 0, NULL, ?)""",
            (
                username,
                spec["display_name"],
                spec["role"],
                hash_pin(secrets.token_hex(32)),
                spec["avatar"],
                ts,
            ),
        )
        conn.commit()
        logger.info("[USERS] created system identity %s (role %s)", username, spec["role"])


def _migrate(conn: sqlite3.Connection) -> None:
    """Legg til nye kolonner i eksisterende database uten å miste data."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "must_change_pin" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN must_change_pin INTEGER NOT NULL DEFAULT 0")
    if "pin_expires_at" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN pin_expires_at TEXT")
    if "personality" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN personality TEXT NOT NULL DEFAULT 'standard'")
    if "vpn_access" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN vpn_access TEXT NOT NULL DEFAULT 'full_access'")
    # Crypto columns (per-user encryption)
    if "public_key" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN public_key TEXT")
    if "encrypted_private_key" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN encrypted_private_key TEXT")
    if "argon2_salt" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN argon2_salt TEXT")
    if "system_encrypted_private_key" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN system_encrypted_private_key TEXT")
    # Parent system (P64)
    if "is_parent" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN is_parent INTEGER NOT NULL DEFAULT 0")
    if "pin_required" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN pin_required INTEGER NOT NULL DEFAULT 0")
    if "managed_children" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN managed_children TEXT DEFAULT NULL")
    # P140: the Plex account this person watches on (server account id; NULL = not linked)
    if "plex_account_id" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN plex_account_id INTEGER DEFAULT NULL")
    # P144-s02: «Frigate may track me» (1 = yes, the default for everyone) + the Frigate face
    # names that are this person (JSON list; NULL = not linked)
    if "frigate_tracking" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN frigate_tracking INTEGER NOT NULL DEFAULT 1")
    if "frigate_faces" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN frigate_faces TEXT DEFAULT NULL")
    # P144-s27b: «Uttrykk og gester» — on by default (2026-11-06), same who-decides rule as frigate_tracking
    if "frigate_expressions" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN frigate_expressions INTEGER NOT NULL DEFAULT 1")


# P120-u01 E7: a fresh install's first admin login uses a one-time code — not the public 1234. setup.sh / setup.ps1 may
# write it before the first start; otherwise the store makes it here. It stays in this file (mode 600, next to users.db)
# until the first PIN change, and is logged once at first start — the two places the user is told to look.
FIRST_LOGIN_CODE_NAME = "first_login_code"


def _first_login_code_path():
    return DB_PATH.parent / FIRST_LOGIN_CODE_NAME


def _simple_pin(pin: str) -> bool:
    """All-same or a plain ascending/descending run (the patterns validate_pin_strength refuses)."""
    d = [int(c) for c in pin]
    return (len(set(d)) == 1 or all(b - a == 1 for a, b in itertools.pairwise(d))
            or all(a - b == 1 for a, b in itertools.pairwise(d)))


def _valid_code(code: str) -> bool:
    return len(code) == 6 and code.isdigit() and not _simple_pin(code)


def _first_login_code() -> str:
    """The code setup left, or a new random one written to the file (mode 600). Never raises."""
    path = _first_login_code_path()
    try:
        given = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
    except OSError:
        given = ""
    if _valid_code(given):
        return given
    while True:
        code = f"{secrets.randbelow(1_000_000):06d}"
        if _valid_code(code):
            break
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # O_EXCL: two processes starting at once must end with ONE code in the file and the database — the one that
        # loses the race reads the winner's code instead of writing its own over it.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(code + "\n")
        os.chmod(path, 0o600)
    except FileExistsError:
        for _ in range(50):  # the winner may not have written its line yet
            with contextlib.suppress(OSError):
                given = path.read_text(encoding="utf-8").strip()
                if _valid_code(given):
                    return given
            time.sleep(0.01)
        logger.warning("[USERS] the first-login code file %s exists but holds no valid code", path)
    except OSError as e:
        logger.warning("[USERS] could not write the first-login code file %s: %s", path, e)
    return code


def forget_first_login_code() -> None:
    """The first PIN change made the one-time code useless — remove its file. Never raises."""
    with contextlib.suppress(OSError):
        _first_login_code_path().unlink()


def _ensure_admin(conn: sqlite3.Connection) -> None:
    """Oppretter standard admin-bruker hvis ingen brukere finnes."""
    count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if count == 0:
        code = _first_login_code()
        _create_user_conn(
            conn,
            username="admin",
            display_name="Administrator",
            role="admin",
            pin=code,
            avatar="🛡️",
            must_change_pin=True,
            # DT04-S05u: the first-start PIN never expires — an expired one locked a new install out for good (no
            # other admin). It must be changed at the first login.
            pin_expires=False,
        )

        logging.getLogger(__name__).warning(
            "First login: user admin, one-time code %s (also in %s) — you choose your own PIN right after.",
            code, _first_login_code_path(),
        )


# ── Hashing ────────────────────────────────────────────────────────────────────


# bcrypt and kaare_core.crypto (nacl, argon2, mnemonic) are imported where they are used (R-KODE-32): the voice bridge
# reads roles from this store in an environment that has neither (P120-u01) — reading a user is plain SQLite.
def hash_pin(pin: str) -> str:
    import bcrypt  # noqa: PLC0415 — lazy, see above

    return bcrypt.hashpw(pin.encode(), bcrypt.gensalt()).decode()


def verify_pin(pin: str, pin_hash: str) -> bool:
    import bcrypt  # noqa: PLC0415 — lazy, see above; outside the try: a missing package is never a silent «wrong PIN»

    try:
        return bcrypt.checkpw(pin.encode(), pin_hash.encode())
    except Exception:
        return False


# ── CRUD ───────────────────────────────────────────────────────────────────────


# Never leave the server in a user dict: PIN hash and the key material that would let anyone
# brute-force a PIN offline (encrypted private key + Argon2 salt). Key handling reads them through
# get_keypair_data() / get_system_encrypted_key(), never from a user dict.
_PRIVATE_USER_FIELDS = (
    "pin_hash",
    "pin_expires_at",
    "encrypted_private_key",
    "argon2_salt",
    "system_encrypted_private_key",
)


def _row_to_dict(row) -> dict:
    d = dict(row)
    for field in _PRIVATE_USER_FIELDS:
        d.pop(field, None)
    d["is_active"] = bool(d["is_active"])
    d["must_change_pin"] = bool(d.get("must_change_pin", 0))
    d.setdefault("personality", "standard")
    d.setdefault("vpn_access", "full_access")
    d["is_parent"] = bool(d.get("is_parent", 0))
    d["pin_required"] = bool(d.get("pin_required", 0))
    d.setdefault("managed_children", None)
    d["frigate_tracking"] = bool(d.get("frigate_tracking", 1))
    d["frigate_expressions"] = bool(d.get("frigate_expressions", 1))
    d["frigate_faces"] = _parse_faces(d.get("frigate_faces"))
    return d


def _parse_faces(raw) -> list[str]:
    try:
        faces = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    return [str(f) for f in faces if isinstance(f, str) and f.strip()] if isinstance(faces, list) else []


def validate_pin_strength(pin: str) -> tuple[bool, str]:
    """Return (True, "") if PIN meets strength requirements, else (False, error_message).

    Minimum length from settings.yaml rate_limit section (default 6).
    Blocks trivial patterns: all-same digits, ascending/descending sequences.
    Existing users with shorter PINs are not affected until they change their PIN.
    """
    min_len = int(_get_settings().get("min_pin_length", 6))
    if len(pin) < min_len:
        return False, f"PIN must be at least {min_len} digits."
    if not pin.isdigit():
        return False, "PIN must contain only digits."
    # All same digits: 0000, 1111, ...
    if len(set(pin)) == 1:
        return False, "PIN must not be all the same digit."
    # Ascending sequential (e.g. 1234, 01234)
    if all(int(pin[i + 1]) - int(pin[i]) == 1 for i in range(len(pin) - 1)):
        return False, "PIN must not be a simple ascending sequence."
    # Descending sequential (e.g. 9876, 43210)
    if all(int(pin[i]) - int(pin[i + 1]) == 1 for i in range(len(pin) - 1)):
        return False, "PIN must not be a simple descending sequence."
    return True, ""


def _create_user_conn(
    conn, *, username, display_name, role, pin, avatar="", must_change_pin=False, pin_expires=True
) -> dict:
    if role not in PERSON_ROLES:
        raise ValueError(f"Ugyldig rolle: {role}")
    if is_system_identity(username) or username.casefold() in SERVICE_ACCOUNTS:
        raise ValueError(f"{username} is a reserved system identity.")
    if len(pin) < 4:
        raise ValueError("PIN must be at least 4 digits.")
    ts = datetime.now(UTC).isoformat(timespec="seconds")
    pin_hash = hash_pin(pin)
    expires = None
    if must_change_pin and pin_expires:
        expires = (datetime.now(UTC) + timedelta(hours=TEMP_PIN_TTL_HOURS)).isoformat(
            timespec="seconds"
        )
    cur = conn.execute(
        """INSERT INTO users
           (username, display_name, role, pin_hash, avatar, must_change_pin, pin_expires_at, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (username, display_name, role, pin_hash, avatar, 1 if must_change_pin else 0, expires, ts),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone()
    return _row_to_dict(row)


def create_user(
    *,
    username: str,
    display_name: str,
    role: str,
    pin: str,
    avatar: str = "",
    must_change_pin: bool = True,
) -> dict:
    ok, msg = validate_pin_strength(pin)
    if not ok:
        raise ValueError(msg)
    conn = _get_conn()
    try:
        return _create_user_conn(
            conn,
            username=username,
            display_name=display_name,
            role=role,
            pin=pin,
            avatar=avatar,
            must_change_pin=must_change_pin,
        )
    finally:
        conn.close()


def get_user(username: str) -> dict | None:
    conn = _get_conn()
    try:
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        return _row_to_dict(row) if row else None
    finally:
        conn.close()


def get_username_for_plex_account(account_id: int) -> str:
    """P140: the KTSB user linked to a Plex server account, "" if none."""
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT username FROM users WHERE plex_account_id=? LIMIT 1", (int(account_id),)
        ).fetchone()
        return row["username"] if row else ""
    finally:
        conn.close()


def get_username_for_frigate_face(face: str) -> str:
    """P144-s02: the KTSB user a Frigate face name is linked to (case-insensitive), "" if none."""
    wanted = face.strip().casefold()
    for user in list_users():
        if wanted in {f.casefold() for f in user["frigate_faces"]}:
            return user["username"]
    return ""


def list_untracked_frigate_faces() -> set[str]:
    """P144-s02: casefolded Frigate face names of every person who said «Frigate may not track me»."""
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT frigate_faces FROM users WHERE frigate_tracking=0 AND frigate_faces IS NOT NULL"
        ).fetchall()
    finally:
        conn.close()
    return {f.casefold() for r in rows for f in _parse_faces(r["frigate_faces"])}


def any_frigate_tracking_off() -> bool:
    """DT04 R0.6d: has at least one person «Frigate may track me» off? A yes/no only — never who or how many."""
    conn = _get_conn()
    try:
        return conn.execute("SELECT 1 FROM users WHERE frigate_tracking=0 LIMIT 1").fetchone() is not None
    finally:
        conn.close()


def set_frigate_tracking(username: str, allowed: bool) -> dict | None:
    """P144-s02: store «Frigate may track me». Who may call this is decided by the router."""
    if is_system_identity(username):
        raise ValueError(f"{username} is a system identity — it has no Frigate setting.")
    conn = _get_conn()
    try:
        conn.execute(
            "UPDATE users SET frigate_tracking=? WHERE username=?", (1 if allowed else 0, username)
        )
        conn.commit()
    finally:
        conn.close()
    return get_user(username)


def set_frigate_expressions(username: str, allowed: bool) -> dict | None:
    """P144-s27b: store «Uttrykk og gester». Who may call this is decided by the router (the s02 rule)."""
    if is_system_identity(username):
        raise ValueError(f"{username} is a system identity — it has no Frigate setting.")
    conn = _get_conn()
    try:
        conn.execute("UPDATE users SET frigate_expressions=? WHERE username=?", (1 if allowed else 0, username))
        conn.commit()
    finally:
        conn.close()
    return get_user(username)


def list_expressions_off() -> set[str]:
    """Usernames who said no to «Uttrykk og gester» (P144-s27b)."""
    conn = _get_conn()
    try:
        rows = conn.execute("SELECT username FROM users WHERE frigate_expressions=0").fetchall()
    finally:
        conn.close()
    return {r["username"] for r in rows}


def get_user_with_hash(username: str) -> dict | None:
    """Kun for intern auth-bruk — inkluderer pin_hash."""
    conn = _get_conn()
    try:
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_users(include_system: bool = False) -> list[dict]:
    """People only by default. The system identities (global_user, unknown_user) are left out so
    per-person jobs (reflection, portraits, presence, onboarding) never treat them as a person;
    the admin Users page and the learning-influence pickers ask for them (P120)."""
    conn = _get_conn()
    try:
        rows = conn.execute("SELECT * FROM users ORDER BY role, display_name").fetchall()
        users = [_row_to_dict(r) for r in rows]
        return (
            users if include_system else [u for u in users if not is_system_identity(u["username"])]
        )
    finally:
        conn.close()


def update_user(
    username: str,
    *,
    display_name: str | None = None,
    role: str | None = None,
    avatar: str | None = None,
    is_active: bool | None = None,
    personality: str | None = None,
    vpn_access: str | None = None,
    is_parent: bool | None = None,
    pin_required: bool | None = None,
    managed_children: str | None = None,
    plex_account_id: int | None = None,
    frigate_faces: list[str] | None = None,
) -> dict | None:
    if is_system_identity(username):
        # Only the avatar may change; role, name, PIN, activity and access are fixed.
        if any(
            v is not None
            for v in (
                display_name,
                is_active,
                personality,
                vpn_access,
                is_parent,
                pin_required,
                managed_children,
                plex_account_id,
                frigate_faces,
            )
        ) or (role is not None and role != SYSTEM_IDENTITIES[username]["role"]):
            raise ValueError(
                f"{username} is a system identity — only its tools and settings can be changed."
            )
    elif role and role not in PERSON_ROLES:
        raise ValueError(f"Ugyldig rolle: {role}")
    if vpn_access and vpn_access not in VALID_VPN_ACCESS:
        raise ValueError(f"Invalid vpn_access value: {vpn_access}")
    fields, params = [], []
    if display_name is not None:
        fields.append("display_name=?")
        params.append(display_name)
    if role is not None:
        fields.append("role=?")
        params.append(role)
    if avatar is not None:
        fields.append("avatar=?")
        params.append(avatar)
    if is_active is not None:
        fields.append("is_active=?")
        params.append(1 if is_active else 0)
    if personality is not None:
        fields.append("personality=?")
        params.append(personality)
    if vpn_access is not None:
        fields.append("vpn_access=?")
        params.append(vpn_access)
    if is_parent is not None:
        fields.append("is_parent=?")
        params.append(1 if is_parent else 0)
    if pin_required is not None:
        fields.append("pin_required=?")
        params.append(1 if pin_required else 0)
    if managed_children is not None:
        fields.append("managed_children=?")
        params.append(managed_children)
    if plex_account_id is not None:
        # P140: one Plex account belongs to at most one person; < 0 = unlink
        if plex_account_id >= 0:
            other = get_username_for_plex_account(plex_account_id)
            if other and other != username:
                raise ValueError(f"Plex account {plex_account_id} is already linked to {other}")
        fields.append("plex_account_id=?")
        params.append(plex_account_id if plex_account_id >= 0 else None)
    if frigate_faces is not None:
        # P144-s02: one Frigate face name belongs to at most one person; [] = unlink
        faces = list(dict.fromkeys(f.strip() for f in frigate_faces if f and f.strip()))
        for face in faces:
            other = get_username_for_frigate_face(face)
            if other and other != username:
                raise ValueError(f"Frigate face {face!r} is already linked to {other}")
        fields.append("frigate_faces=?")
        params.append(json.dumps(faces, ensure_ascii=False) if faces else None)
    if not fields:
        return get_user(username)
    params.append(username)
    conn = _get_conn()
    try:
        conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE username=?", params)
        conn.commit()
        return get_user(username)
    finally:
        conn.close()


def generate_temp_pin(username: str) -> str:
    """Generate a 6-digit temp PIN for admin-assisted recovery. Requires allow_admin_pin_reset.

    Returns the plaintext PIN (shown once to admin). Stores only the bcrypt hash.
    Sets must_change_pin=1 and pin_expires_at = now + ADMIN_TEMP_PIN_TTL_MINUTES.
    """
    if is_system_identity(username):
        raise ValueError(f"{username} is a system identity and has no PIN.")
    pin = str(secrets.randbelow(900000) + 100000)  # 100000–999999
    pin_hash = hash_pin(pin)
    expires = (datetime.now(UTC) + timedelta(minutes=ADMIN_TEMP_PIN_TTL_MINUTES)).isoformat(
        timespec="seconds"
    )
    conn = _get_conn()
    try:
        conn.execute(
            "UPDATE users SET pin_hash=?, must_change_pin=1, pin_expires_at=? WHERE username=?",
            (pin_hash, expires, username),
        )
        conn.commit()
    finally:
        conn.close()
    return pin


def update_pin(username: str, new_pin: str) -> bool:
    if is_system_identity(username):
        raise ValueError(f"{username} is a system identity and has no PIN.")
    ok, msg = validate_pin_strength(new_pin)
    if not ok:
        raise ValueError(msg)
    conn = _get_conn()
    try:
        conn.execute(
            "UPDATE users SET pin_hash=?, must_change_pin=0, pin_expires_at=NULL WHERE username=?",
            (hash_pin(new_pin), username),
        )
        conn.commit()
        changed = conn.execute("SELECT changes()").fetchone()[0] > 0
    finally:
        conn.close()
    if changed and username == "admin":
        forget_first_login_code()  # E7: the one-time code is used up once the first admin has its own PIN
    return changed


def has_public_first_start_pin(username: str) -> bool:
    """The first-start admin of an install from before E7: must change, no expiry, and still the public 1234."""
    if not is_first_start_pin(username):
        return False
    conn = _get_conn()
    try:
        row = conn.execute("SELECT pin_hash FROM users WHERE username=?", (username,)).fetchone()
    finally:
        conn.close()
    return bool(row) and verify_pin("1234", row["pin_hash"])


def is_first_start_pin(username: str) -> bool:
    """True for the first-start admin's default PIN: must be changed, and no expiry. Every temporary PIN an admin gives
    (create_user, generate_temp_pin) carries an expiry, so «must change + no expiry» is only ever this one."""
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT must_change_pin, pin_expires_at FROM users WHERE username=?", (username,)
        ).fetchone()
        return bool(row and row["must_change_pin"] and not row["pin_expires_at"])
    finally:
        conn.close()


def _replace_untouched_public_pin(conn: sqlite3.Connection) -> None:
    """P120-u01 E7: an install from before E7 whose built-in admin still has the untouched public first-start PIN 1234
    (must change, no expiry — never used: the first login forces a new PIN) gets the one-time code too, logged once; 1234
    stops working. Nobody is locked out (the code is in state/users/first_login_code and the start log). An admin who
    chose a PIN, or a temporary PIN with an expiry, is left alone."""
    row = conn.execute(
        "SELECT pin_hash, must_change_pin, pin_expires_at FROM users WHERE username='admin' AND role='admin'"
    ).fetchone()
    if not row or not row["must_change_pin"] or row["pin_expires_at"] or not verify_pin("1234", row["pin_hash"]):
        return
    code = _first_login_code()
    conn.execute("UPDATE users SET pin_hash=? WHERE username='admin'", (hash_pin(code),))
    conn.commit()
    logger.warning(
        "First login: user admin, one-time code %s (also in %s) — the public PIN 1234 no longer works; you choose your "
        "own PIN right after.", code, _first_login_code_path(),
    )


def _heal_locked_out_first_admin(conn: sqlite3.Connection) -> None:
    """DT04-S05u: an install made before this fix whose default admin passed its 1-hour expiry is locked out for good.
    Heal it once at start — only when it is exactly that case: the built-in `admin` still has the public PIN 1234, has
    never changed it, and no other admin exists. Nothing is widened: the PIN is public anyway, and from now on it works
    only from the local network until it is changed."""
    row = conn.execute(
        "SELECT pin_hash, must_change_pin, pin_expires_at FROM users WHERE username='admin' AND role='admin'"
    ).fetchone()
    if not row or not row["must_change_pin"] or not row["pin_expires_at"]:
        return
    try:
        if datetime.now(UTC) <= datetime.fromisoformat(row["pin_expires_at"]):
            return
    except ValueError:
        return
    others = conn.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND username != 'admin'").fetchone()[0]
    if others or not verify_pin("1234", row["pin_hash"]):
        return
    conn.execute("UPDATE users SET pin_expires_at=NULL WHERE username='admin'")
    conn.commit()
    logger.warning("[USERS] default admin was locked out by an expired first-start PIN — expiry removed (DT04-S05u); "
                   "the PIN 1234 works only from the local network until it is changed")


def check_pin_expired(username: str) -> bool:
    """Returner True hvis midlertidig PIN har utløpt."""
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT must_change_pin, pin_expires_at FROM users WHERE username=?", (username,)
        ).fetchone()
        if not row or not row["must_change_pin"]:
            return False
        if not row["pin_expires_at"]:
            return False
        expires = datetime.fromisoformat(row["pin_expires_at"])
        return datetime.now(UTC) > expires
    finally:
        conn.close()


# ── Keypair (per-user encryption) ─────────────────────────────────────────────


def store_keypair(
    username: str, public_key_b64: str, encrypted_private_key: str, argon2_salt_b64: str
) -> bool:
    """Store or overwrite the user's crypto keypair fields."""
    conn = _get_conn()
    try:
        conn.execute(
            """UPDATE users SET public_key=?, encrypted_private_key=?, argon2_salt=?
               WHERE username=?""",
            (public_key_b64, encrypted_private_key, argon2_salt_b64, username),
        )
        conn.commit()
        return conn.execute("SELECT changes()").fetchone()[0] > 0
    finally:
        conn.close()


def reencrypt_private_key(username: str, new_pin: str, current_private_key: bytes) -> bool:
    """Re-encrypt the stored private key blob with a new PIN-derived key.
    Called immediately after update_pin() when a user changes their own PIN.
    The public key and in-RAM session key are unchanged — only the encrypted-at-rest blob rotates."""
    kp = get_keypair_data(username)
    if not kp:
        return False
    try:
        from kaare_core.crypto import (  # noqa: PLC0415 — lazy
            derive_key_from_pin,
            encrypt_private_key,
            generate_salt,
        )

        new_salt = generate_salt()
        new_derived = derive_key_from_pin(new_pin, new_salt)
        new_encrypted = encrypt_private_key(current_private_key, new_derived)
        return store_keypair(
            username, kp["public_key"], new_encrypted, base64.b64encode(new_salt).decode()
        )
    except Exception as e:
        logger.error(f"[STORE] reencrypt_private_key failed for {username}: {e}")
        return False


def get_keypair_data(username: str) -> dict | None:
    """Return crypto fields for a user: {public_key, encrypted_private_key, argon2_salt}.
    Returns None if user has no keypair (system accounts)."""
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT public_key, encrypted_private_key, argon2_salt FROM users WHERE username=?",
            (username,),
        ).fetchone()
        if not row or not row["public_key"]:
            return None
        return {
            "public_key": row["public_key"],
            "encrypted_private_key": row["encrypted_private_key"],
            "argon2_salt": row["argon2_salt"],
        }
    finally:
        conn.close()


def get_public_key_b64(username: str) -> str | None:
    """Return only the base64-encoded public key (for vault sealing, no PIN needed)."""
    conn = _get_conn()
    try:
        row = conn.execute("SELECT public_key FROM users WHERE username=?", (username,)).fetchone()
        return row["public_key"] if row else None
    finally:
        conn.close()


def has_keypair(username: str) -> bool:
    """True if the user has a crypto keypair stored."""
    return get_keypair_data(username) is not None


def store_system_encrypted_key(username: str, encrypted_blob: str) -> bool:
    """Store the user's private key encrypted with the system master key (P87)."""
    conn = _get_conn()
    try:
        conn.execute(
            "UPDATE users SET system_encrypted_private_key=? WHERE username=?",
            (encrypted_blob, username),
        )
        conn.commit()
        return conn.execute("SELECT changes()").fetchone()[0] > 0
    finally:
        conn.close()


def get_system_encrypted_key(username: str) -> str | None:
    """Return the system-encrypted private key blob for a user, or None if not yet backfilled."""
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT system_encrypted_private_key FROM users WHERE username=?",
            (username,),
        ).fetchone()
        return row["system_encrypted_private_key"] if row else None
    finally:
        conn.close()


def delete_user(username: str) -> bool:
    """Sletter bruker. Admin-brukeren kan ikke slettes hvis det er siste admin."""
    conn = _get_conn()
    try:
        user = conn.execute("SELECT role FROM users WHERE username=?", (username,)).fetchone()
        if not user:
            return False
        if is_system_identity(username) or username == "admin":
            # the built-in admin is a default user on every install (P120)
            raise ValueError(f"{username} is a built-in account and cannot be deleted.")
        if user["role"] == "admin":
            admin_count = conn.execute(
                "SELECT COUNT(*) FROM users WHERE role='admin' AND is_active=1"
            ).fetchone()[0]
            if admin_count <= 1:
                raise ValueError("Kan ikke slette siste admin-bruker.")
        conn.execute("DELETE FROM users WHERE username=?", (username,))
        conn.commit()
        return True
    finally:
        conn.close()
